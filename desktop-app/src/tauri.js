// Thin wrapper over the Tauri v2 global bridge (window.__TAURI__), enabled via
// `app.withGlobalTauri: true` in tauri.conf.json. Falls back to no-ops with
// clear console warnings when running outside a real Tauri webview (e.g. a
// plain browser preview), so the rest of the app doesn't need to guard every call.

const bridge = window.__TAURI__;

export const hasTauri = Boolean(bridge);

export async function invoke(cmd, args) {
  if (!bridge) {
    console.warn(`[tauri stub] invoke("${cmd}") called outside Tauri`, args);
    return null;
  }
  return bridge.core.invoke(cmd, args);
}

export function listen(event, callback) {
  if (!bridge) {
    console.warn(`[tauri stub] listen("${event}") called outside Tauri`);
    return () => {};
  }
  return bridge.event.listen(event, callback);
}

export async function pickFolder() {
  return invoke("pick_folder");
}

export async function getBackendStatus() {
  return invoke("get_backend_status");
}

export async function getBackendLogs() {
  return invoke("get_backend_logs");
}

export async function retryBackend() {
  return invoke("retry_backend");
}

export async function showMainWindow() {
  return invoke("show_main_window");
}

export async function openFile(path) {
  return invoke("open_path", { path });
}
