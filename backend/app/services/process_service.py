"""Bounded command execution with process-tree cleanup on Windows and POSIX."""

import asyncio
import csv
import io
import os
import signal
import shutil
import uuid
from pathlib import Path
from app.core.config import settings

_SAFE_ENV_KEYS = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMDATA",
    "LANG",
    "LC_ALL",
    "TERM",
    "DOCKER_HOST",
    "DOCKER_CONFIG",
    "DOCKER_CONTEXT",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
}


def _sanitized_env() -> dict[str, str]:
    """Return a minimal OS environment stripped of LLM API keys and server tokens."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _format_docker_mount(source: Path, target: str, readonly: bool = False) -> str:
    """Format a Docker --mount argument safely, CSV-quoting paths containing commas or quotes."""
    src_str = str(source)
    if any(ch in src_str or ch in target for ch in ("\x00", "\r", "\n")):
        raise ValueError("Mount path contains prohibited control characters")
    fields = ["type=bind", f"source={src_str}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    if any("," in f or '"' in f for f in fields):
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="")
        writer.writerow(fields)
        return buf.getvalue()
    return ",".join(fields)


async def _collect(process, timeout):
    output = bytearray()

    async def drain():
        while chunk := await process.stdout.read(8192):
            output.extend(chunk[: max(0, settings.COMMAND_OUTPUT_BYTES - len(output))])
        await process.wait()

    timed_out = False
    try:
        await asyncio.wait_for(drain(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
            except OSError:
                pass
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        timed_out = True
    return {
        "output": output.decode("utf-8", errors="replace"),
        "exit_code": process.returncode,
        "timed_out": timed_out,
    }


async def _run_host_command(command: str, cwd, timeout: int, baseline: dict | None = None):
    """Local host process helper used ONLY by test suites monkeypatching run_command."""
    process = await asyncio.create_subprocess_shell(
        command,
        cwd=cwd,
        env=_sanitized_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=os.name != "nt",
    )
    return await _collect(process, timeout)


async def _force_remove_container(name: str) -> None:
    try:
        cleanup = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(cleanup.wait(), 10)
        except asyncio.TimeoutError:
            cleanup.kill()
            await cleanup.wait()
    except OSError:
        pass


async def cleanup_managed_containers() -> None:
    """Remove any orphaned omnidev.managed=true containers from a previous crash."""
    if not shutil.which("docker"):
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-aq",
            "--filter",
            "label=omnidev.managed=true",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), 5)
        ids = [line.strip() for line in stdout.decode("utf-8", errors="ignore").splitlines() if line.strip()]
        if ids:
            rm_proc = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                *ids,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(rm_proc.wait(), 10)
    except (OSError, asyncio.TimeoutError):
        pass


async def run_command(command: str, cwd, timeout: int, baseline: dict | None = None):
    """Execute with only the workspace mounted, no host environment or network."""
    root = Path(cwd).resolve(strict=True)
    if not shutil.which("docker"):
        raise RuntimeError("Shell execution requires Docker and the configured execution image")
    bounded_timeout = min(120, max(1, int(timeout)))
    name = "omnidev-" + uuid.uuid4().hex
    if os.name != "nt":
        uid = os.getuid() or 1000
        gid = os.getgid() or 1000
        user_spec = f"{uid}:{gid}"
    else:
        user_spec = "1000:1000"

    argv = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--pull=never",
        "--label",
        "omnidev.managed=true",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=512m",
        "--cpus=1",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=64m",
        "--user",
        user_spec,
        "--mount",
        _format_docker_mount(root, "/workspace", readonly=False),
        "--workdir=/workspace",
        "--env=HOME=/tmp",
        "--env=PYTHONDONTWRITEBYTECODE=1",
    ]
    if baseline is None:
        from app.services.verification_guard import snapshot

        baseline = snapshot(root)

    # Collect test directories (including nested test directories) from baseline.
    test_dir_names = {"tests", "test", "__tests__"}
    directories: set[str] = set()
    for p in baseline:
        rel_parts = Path(p).parts
        for idx, part in enumerate(rel_parts[:-1]):
            if part.lower() in test_dir_names:
                candidate_rel = Path(*rel_parts[: idx + 1]).as_posix()
                if (root / candidate_rel).is_dir():
                    directories.add(candidate_rel)
                break

    if (root / ".git").exists():
        argv += ["--mount", _format_docker_mount(root / ".git", "/workspace/.git", readonly=True)]
    for directory in sorted(directories):
        argv += [
            "--mount",
            _format_docker_mount(root / directory, f"/workspace/{directory}", readonly=True),
        ]
    for path in sorted(baseline):
        rel_posix = Path(path).as_posix()
        if not any(rel_posix == d or rel_posix.startswith(d + "/") for d in directories):
            if (root / path).exists():
                argv += [
                    "--mount",
                    _format_docker_mount(root / path, f"/workspace/{rel_posix}", readonly=True),
                ]
    argv += [settings.EXECUTION_IMAGE, "sh", "-c", command]
    try:
        return await run_exec(argv, root, bounded_timeout)
    finally:
        cleanup_task = asyncio.create_task(_force_remove_container(name))
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            await cleanup_task
            raise


async def run_exec(argv: list[str], cwd, timeout: int):
    executable = shutil.which(argv[0]) or argv[0]
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        # cmd.exe expands metacharacters even in some quoted arguments. Native
        # executables and node/python entrypoints accept arbitrary prompts safely.
        if any(any(c in arg for c in '&|<>^%!\r\n"') for arg in argv[1:]):
            raise OSError(
                "Use the native executable or node/python entrypoint for this prompt"
            )
    process = await asyncio.create_subprocess_exec(
        executable,
        *argv[1:],
        cwd=cwd,
        env=_sanitized_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=os.name != "nt",
    )
    return await _collect(process, timeout)
