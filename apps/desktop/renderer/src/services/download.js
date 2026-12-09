import { invoke } from "@tauri-apps/api/core";

function sanitizeFilename(name, fallback = "omnidev.txt") {
  return String(name || "").split(/[\\/]/).pop().replace(/[<>:"|?*\x00-\x1f]/g, "_") || fallback;
}

export async function downloadText(name, content, type = "text/plain;charset=utf-8") {
  const filename = sanitizeFilename(name, "omnidev.txt");
  if (window.__TAURI_INTERNALS__) {
    return invoke("export_text", { name: filename, content });
  }
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

export async function downloadBase64(name, contentBase64, mediaType = "application/octet-stream") {
  const filename = sanitizeFilename(name, "workspace-file");
  if (window.__TAURI_INTERNALS__) {
    return invoke("export_bytes", { name: filename, contentBase64 });
  }
  const binary = atob(contentBase64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  const url = URL.createObjectURL(new Blob([bytes], { type: mediaType || "application/octet-stream" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
