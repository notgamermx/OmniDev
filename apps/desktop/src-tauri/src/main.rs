#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use std::path::PathBuf;
use std::sync::Mutex;
use tauri::Manager;
use tauri_plugin_dialog::DialogExt;

#[cfg(all(windows, not(debug_assertions)))]
mod job_object {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(attributes: *mut c_void, name: *const u16) -> *mut c_void;
        fn SetInformationJobObject(
            job: *mut c_void,
            info_class: u32,
            info: *const c_void,
            info_len: u32,
        ) -> i32;
        fn AssignProcessToJobObject(job: *mut c_void, process: *mut c_void) -> i32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }

    pub struct JobHandle(*mut c_void);

    // SAFETY: Windows kernel HANDLEs may be held across threads and closed once on Drop.
    unsafe impl Send for JobHandle {}
    unsafe impl Sync for JobHandle {}

    impl Drop for JobHandle {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
                self.0 = std::ptr::null_mut();
            }
        }
    }

    pub fn attach_kill_on_close(child: &std::process::Child) -> Option<JobHandle> {
        unsafe {
            let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
            if job.is_null() {
                return None;
            }
            let mut info = JobObjectExtendedLimitInformation::default();
            info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok_set = SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                (&info as *const JobObjectExtendedLimitInformation).cast::<c_void>(),
                std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
            );
            if ok_set == 0 {
                CloseHandle(job);
                return None;
            }
            let ok_assign = AssignProcessToJobObject(job, child.as_raw_handle().cast::<c_void>());
            if ok_assign == 0 {
                CloseHandle(job);
                return None;
            }
            Some(JobHandle(job))
        }
    }
}

#[derive(Clone, serde::Serialize)]
struct Connection {
    url: String,
    token: String,
}

struct Engine {
    child: Mutex<Option<std::process::Child>>,
    #[cfg(all(windows, not(debug_assertions)))]
    _job: Option<job_object::JobHandle>,
    connection: Option<Connection>,
    error: Option<String>,
    connection_file: Option<PathBuf>,
    log_file: Option<PathBuf>,
}

fn json_escape(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for ch in value.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

fn decode_base64(input: &str) -> Result<Vec<u8>, String> {
    let cleaned: Vec<u8> = input
        .bytes()
        .filter(|b| !b.is_ascii_whitespace())
        .collect();
    if cleaned.len() % 4 != 0 {
        return Err("Invalid base64 export payload.".to_string());
    }
    let val = |b: u8| -> Option<u8> {
        match b {
            b'A'..=b'Z' => Some(b - b'A'),
            b'a'..=b'z' => Some(b - b'a' + 26),
            b'0'..=b'9' => Some(b - b'0' + 52),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    };
    let mut output = Vec::with_capacity((cleaned.len() / 4) * 3);
    for chunk in cleaned.chunks_exact(4) {
        let a = val(chunk[0]).ok_or_else(|| "Invalid base64 character.".to_string())?;
        let b = val(chunk[1]).ok_or_else(|| "Invalid base64 character.".to_string())?;
        output.push((a << 2) | (b >> 4));
        if chunk[2] != b'=' {
            let c = val(chunk[2]).ok_or_else(|| "Invalid base64 character.".to_string())?;
            output.push((b << 4) | (c >> 2));
            if chunk[3] != b'=' {
                let d = val(chunk[3]).ok_or_else(|| "Invalid base64 character.".to_string())?;
                output.push((c << 6) | d);
            }
        } else if chunk[3] != b'=' {
            return Err("Invalid base64 padding.".to_string());
        }
    }
    Ok(output)
}

#[tauri::command]
fn desktop_connection(engine: tauri::State<Engine>) -> Result<Option<Connection>, String> {
    match &engine.error {
        Some(error) => Err(error.clone()),
        None => Ok(engine.connection.clone()),
    }
}

#[tauri::command]
fn desktop_engine_status(engine: tauri::State<Engine>) -> Result<(), String> {
    if let Some(error) = &engine.error {
        return Err(error.clone());
    }
    if let Ok(mut guard) = engine.child.lock() {
        if let Some(child) = guard.as_mut() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    let tail = engine
                        .log_file
                        .as_ref()
                        .and_then(|p| std::fs::read_to_string(p).ok())
                        .map(|text| {
                            let lines: Vec<&str> = text.lines().rev().take(6).collect();
                            lines.into_iter().rev().collect::<Vec<_>>().join(" | ")
                        })
                        .unwrap_or_default();
                    return Err(format!(
                        "The bundled engine exited early ({status}). {}",
                        if tail.is_empty() {
                            "Check %USERPROFILE%\\.omnidev\\desktop-engine.log."
                        } else {
                            &tail
                        }
                    ));
                }
                Ok(None) => {}
                Err(error) => return Err(format!("Could not inspect local engine status: {error}")),
            }
        }
    }
    Ok(())
}

// The native dialog chooses the destination; renderer input cannot supply a path.
#[tauri::command]
async fn export_text(app: tauri::AppHandle, name: String, content: String) -> Result<bool, String> {
    if content.len() > 20 * 1024 * 1024 {
        return Err("Export is larger than 20 MB".to_string());
    }
    let clean_name = name
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("omnidev.txt")
        .to_string();
    tauri::async_runtime::spawn_blocking(move || {
        let path = app.dialog().file().set_file_name(&clean_name).blocking_save_file();
        match path {
            Some(path) => {
                let path = path
                    .into_path()
                    .map_err(|_| "Choose a local file".to_string())?;
                std::fs::write(path, content)
                    .map_err(|_| "Could not save the export. Check folder permissions.".to_string())?;
                Ok(true)
            }
            None => Ok(false),
        }
    })
    .await
    .map_err(|_| "Export task failed.".to_string())?
}

#[tauri::command]
async fn export_bytes(
    app: tauri::AppHandle,
    name: String,
    content_base64: String,
) -> Result<bool, String> {
    if content_base64.len() > 28 * 1024 * 1024 {
        return Err("Export is larger than 20 MB".to_string());
    }
    let bytes = decode_base64(&content_base64)?;
    if bytes.len() > 20 * 1024 * 1024 {
        return Err("Export is larger than 20 MB".to_string());
    }
    let clean_name = name
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("workspace-file")
        .to_string();
    tauri::async_runtime::spawn_blocking(move || {
        let path = app.dialog().file().set_file_name(&clean_name).blocking_save_file();
        match path {
            Some(path) => {
                let path = path
                    .into_path()
                    .map_err(|_| "Choose a local file".to_string())?;
                std::fs::write(path, bytes)
                    .map_err(|_| "Could not save the file. Check folder permissions.".to_string())?;
                Ok(true)
            }
            None => Ok(false),
        }
    })
    .await
    .map_err(|_| "Export task failed.".to_string())?
}

#[cfg(all(windows, not(debug_assertions)))]
fn start_engine(app: &tauri::App) -> Result<Engine, Box<dyn std::error::Error>> {
    use std::os::windows::process::CommandExt;
    let home = match std::env::var("OMNIDEV_HOME") {
        Ok(path) => PathBuf::from(path),
        Err(_) => PathBuf::from(std::env::var("USERPROFILE")?).join(".omnidev"),
    };
    std::fs::create_dir_all(&home)?;
    let connection_file = home.join("desktop-connection.json");
    // Remove stale discovery info left behind by any previous crash before spawning.
    let _ = std::fs::remove_file(&connection_file);

    let log_file = home.join("desktop-engine.log");
    if let Ok(meta) = std::fs::metadata(&log_file) {
        if meta.len() > 5 * 1024 * 1024 {
            let rotated = home.join("desktop-engine.log.old");
            let _ = std::fs::rename(&log_file, &rotated);
        }
    }

    let port = std::net::TcpListener::bind("127.0.0.1:0")?.local_addr()?.port();
    let token = uuid::Uuid::new_v4().simple().to_string();
    let executable = app.path().resource_dir()?.join("engine").join("omnidev-cli.exe");
    let log = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_file)?;
    let child = std::process::Command::new(executable)
        .args(["serve", "--host", "127.0.0.1", "--port", &port.to_string()])
        .env("OMNIDEV_HOME", &home)
        .env("API_TOKEN", &token)
        .current_dir(&home)
        .stdin(std::process::Stdio::null())
        .stdout(log.try_clone()?)
        .stderr(log)
        .creation_flags(0x08000000)
        .spawn()?;
    let job = job_object::attach_kill_on_close(&child);
    Ok(Engine {
        child: Mutex::new(Some(child)),
        _job: job,
        connection: Some(Connection {
            url: format!("http://127.0.0.1:{port}"),
            token,
        }),
        error: None,
        connection_file: Some(connection_file),
        log_file: Some(log_file),
    })
}

#[tauri::command]
fn engine_ready(engine: tauri::State<Engine>) -> Result<(), String> {
    // Publish the CLI connection atomically only after the renderer observed a healthy API.
    if let (Some(path), Some(connection)) = (&engine.connection_file, &engine.connection) {
        let json = format!(
            "{{\"url\":\"{}\",\"token\":\"{}\"}}",
            json_escape(&connection.url),
            json_escape(&connection.token)
        );
        let temp_path = path.with_extension("json.tmp");
        std::fs::write(&temp_path, json)
            .map_err(|_| "Could not save the CLI connection".to_string())?;
        std::fs::rename(&temp_path, path)
            .map_err(|_| "Could not publish the CLI connection".to_string())?;
    }
    Ok(())
}

fn stop_engine(engine: &Engine) {
    if let Ok(mut guard) = engine.child.lock() {
        if let Some(mut child) = guard.take() {
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                let _ = std::process::Command::new("taskkill")
                    .args(["/PID", &child.id().to_string(), "/T", "/F"])
                    .creation_flags(0x08000000)
                    .output();
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    if let Some(path) = &engine.connection_file {
        let _ = std::fs::remove_file(path);
    }
}

#[tauri::command]
fn open_paint() -> Result<(), String> {
    #[cfg(windows)]
    {
        // Resolve absolute system path to prevent CWD binary planting.
        let system_root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".to_string());
        let sys32_paint = PathBuf::from(&system_root).join("System32").join("mspaint.exe");
        let target = if sys32_paint.is_file() {
            sys32_paint
        } else if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
            let store_paint = PathBuf::from(local_app)
                .join("Microsoft")
                .join("WindowsApps")
                .join("mspaint.exe");
            if store_paint.is_file() {
                store_paint
            } else {
                sys32_paint
            }
        } else {
            sys32_paint
        };
        std::process::Command::new(target)
            .spawn()
            .map(|_| ())
            .map_err(|error| format!("Could not open Microsoft Paint: {error}"))
    }
    #[cfg(not(windows))]
    {
        Err("Teach Mode's Paint integration is available on Windows only.".to_string())
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_focus();
            }
        }))
        .setup(|app| {
            #[cfg(all(windows, not(debug_assertions)))]
            let engine = start_engine(app).unwrap_or_else(|error| Engine {
                child: Mutex::new(None),
                _job: None,
                connection: None,
                error: Some(format!("The local engine could not start: {error}")),
                connection_file: None,
                log_file: None,
            });
            #[cfg(any(not(windows), debug_assertions))]
            let engine = Engine {
                child: Mutex::new(None),
                connection: None,
                error: None,
                connection_file: None,
                log_file: None,
            };
            app.manage(engine);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            desktop_connection,
            desktop_engine_status,
            engine_ready,
            export_text,
            export_bytes,
            open_paint
        ])
        .build(tauri::generate_context!())
        .expect("Unable to start OmniDev")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                stop_engine(&app.state::<Engine>());
            }
        });
}
