use std::collections::VecDeque;
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, WindowEvent};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

const MAX_RESTART_ATTEMPTS: u32 = 3;
const LOG_BUFFER_LINES: usize = 200;

#[derive(Default)]
pub struct BackendState {
    pub port: Mutex<Option<u16>>,
    pub status: Mutex<String>, // "starting" | "running" | "crashed" | "gave_up"
    pub log_buffer: Mutex<VecDeque<String>>,
    pub child: Mutex<Option<CommandChild>>,
    pub restart_count: Mutex<u32>,
}

#[derive(Serialize, Clone)]
struct StatusPayload {
    review_queue_count: i64,
    paused: bool,
    pipeline_running: bool,
    pipeline_error: Option<String>,
}

fn push_log(state: &BackendState, line: String) {
    let mut buf = state.log_buffer.lock().unwrap();
    buf.push_back(line);
    while buf.len() > LOG_BUFFER_LINES {
        buf.pop_front();
    }
}

/// What to do when the backend sidecar process exits, decided independently
/// of Tauri/process types so it's unit-testable without a running app.
#[derive(Debug, PartialEq, Eq)]
enum RestartDecision {
    /// The process exited without ever reporting a port -- a startup
    /// failure, not a crash. Don't retry indefinitely against a backend
    /// that can't even start.
    GiveUpNeverStarted,
    /// Was running, crashed, and hasn't exceeded the retry budget yet.
    Retry,
    /// Was running but has now crashed more than `max_attempts` times.
    GiveUp,
}

/// Pure decision function for the `CommandEvent::Terminated` handler.
/// Mutates `restart_count` in place to mirror the original inline logic
/// (only incremented on a genuine crash-after-running, never on a
/// never-started process).
fn decide_restart(was_running: bool, restart_count: &mut u32, max_attempts: u32) -> RestartDecision {
    if !was_running {
        return RestartDecision::GiveUpNeverStarted;
    }
    *restart_count += 1;
    if *restart_count > max_attempts {
        RestartDecision::GiveUp
    } else {
        RestartDecision::Retry
    }
}

/// `tauri::RunEvent` collapsed to just what `should_kill_child_on_event`
/// needs -- factored out so that decision is unit-testable without
/// constructing a real `RunEvent` (its `ExitRequested` variant carries an
/// `ExitRequestApi` whose fields are private with no public constructor
/// outside the `tauri` crate, so it can't be built from a test here).
#[derive(Debug, PartialEq, Eq)]
enum ExitEventKind {
    /// The app is about to exit (last window destroyed, or `app.exit()`/
    /// `app_handle.restart()` called from Rust).
    ExitRequested,
    /// The event loop is actually tearing down. Fires unconditionally at
    /// the end of every exit path, including the ones that never produce
    /// `ExitRequested` -- see the long comment at the `.run()` call below
    /// for why that gap matters here.
    Exit,
    Other,
}

fn classify_run_event(event: &tauri::RunEvent) -> ExitEventKind {
    match event {
        tauri::RunEvent::ExitRequested { .. } => ExitEventKind::ExitRequested,
        tauri::RunEvent::Exit => ExitEventKind::Exit,
        _ => ExitEventKind::Other,
    }
}

/// Whether this event should trigger killing the backend sidecar.
fn should_kill_child_on_event(kind: &ExitEventKind) -> bool {
    matches!(kind, ExitEventKind::ExitRequested | ExitEventKind::Exit)
}

fn spawn_backend(app: &AppHandle) {
    let state = app.state::<BackendState>();
    *state.status.lock().unwrap() = "starting".to_string();

    // Defensive: `spawn_backend` is called from three places (initial
    // setup, the automatic post-crash retry, and the `retry_backend`
    // command a user can trigger from the boot-error screen). If a
    // previously-tracked child is somehow still alive when this runs (e.g.
    // "Retry" clicked just as an automatic retry already succeeded), kill
    // it before the handle below is overwritten -- otherwise it's orphaned
    // exactly like the quit-time bug this file already guards against.
    if let Some(old_child) = state.child.lock().unwrap().take() {
        let _ = old_child.kill();
    }

    let sidecar = match app.shell().sidecar("api") {
        Ok(cmd) => cmd,
        Err(err) => {
            *state.status.lock().unwrap() = "gave_up".to_string();
            push_log(&state, format!("Failed to prepare backend sidecar: {err}"));
            return;
        }
    };

    let (mut rx, child) = match sidecar.spawn() {
        Ok(pair) => pair,
        Err(err) => {
            *state.status.lock().unwrap() = "gave_up".to_string();
            push_log(&state, format!("Failed to spawn backend process: {err}"));
            return;
        }
    };
    *state.child.lock().unwrap() = Some(child);

    let app_handle = app.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            let state = app_handle.state::<BackendState>();
            match event {
                CommandEvent::Stdout(bytes) => {
                    let line = String::from_utf8_lossy(&bytes).trim_end().to_string();
                    if let Some(port_str) = line.strip_prefix("PORT=") {
                        if let Ok(port) = port_str.parse::<u16>() {
                            *state.port.lock().unwrap() = Some(port);
                            *state.status.lock().unwrap() = "running".to_string();
                            let _ = app_handle.emit("backend-ready", port);
                        }
                    }
                    push_log(&state, line);
                }
                CommandEvent::Stderr(bytes) => {
                    push_log(&state, String::from_utf8_lossy(&bytes).trim_end().to_string());
                }
                CommandEvent::Error(err) => {
                    push_log(&state, format!("process error: {err}"));
                }
                CommandEvent::Terminated(payload) => {
                    push_log(&state, format!("backend process exited (code {:?})", payload.code));
                    *state.child.lock().unwrap() = None;

                    let was_running = *state.status.lock().unwrap() == "running";
                    let decision = {
                        let mut attempts = state.restart_count.lock().unwrap();
                        decide_restart(was_running, &mut attempts, MAX_RESTART_ATTEMPTS)
                    };

                    match decision {
                        RestartDecision::GiveUpNeverStarted | RestartDecision::GiveUp => {
                            *state.status.lock().unwrap() = "gave_up".to_string();
                            let _ = app_handle.emit("backend-crashed", ());
                            break;
                        }
                        RestartDecision::Retry => {
                            *state.status.lock().unwrap() = "crashed".to_string();
                            *state.port.lock().unwrap() = None;
                            let _ = app_handle.emit("backend-crashed", ());
                            tokio::time::sleep(Duration::from_secs(2)).await;
                            spawn_backend(&app_handle);
                            break;
                        }
                    }
                }
                _ => {}
            }
        }
    });
}

#[tauri::command]
fn get_backend_status(state: tauri::State<BackendState>) -> serde_json::Value {
    serde_json::json!({
        "status": *state.status.lock().unwrap(),
        "port": *state.port.lock().unwrap(),
    })
}

#[tauri::command]
fn get_backend_logs(state: tauri::State<BackendState>) -> Vec<String> {
    state.log_buffer.lock().unwrap().iter().cloned().collect()
}

#[tauri::command]
fn retry_backend(app: AppHandle) {
    let state = app.state::<BackendState>();
    *state.restart_count.lock().unwrap() = 0;
    spawn_backend(&app);
}

#[tauri::command]
async fn pick_folder(app: AppHandle) -> Option<String> {
    use tauri_plugin_dialog::DialogExt;
    let (tx, rx) = tokio::sync::oneshot::channel();
    app.dialog().file().pick_folder(move |path| {
        let _ = tx.send(path.map(|p| p.to_string()));
    });
    rx.await.unwrap_or(None)
}

#[tauri::command]
fn show_notification(app: AppHandle, title: String, body: String) {
    let _ = app.notification().builder().title(title).body(body).show();
}

#[tauri::command]
fn show_main_window(app: AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[tauri::command]
fn open_path(app: AppHandle, path: String) -> Result<(), String> {
    // Opens a file with the OS default handler (e.g. Preview.app for a PDF) --
    // the frontend never touches the filesystem directly, this is the one
    // native "launch this file" action the Files browser view calls.
    app.opener().open_path(path, None::<&str>).map_err(|e| e.to_string())
}

fn poll_backend_status_loop(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let client = reqwest::Client::new();
        let mut last_review_count: i64 = -1;
        loop {
            tokio::time::sleep(Duration::from_secs(4)).await;
            let state = app.state::<BackendState>();
            let port = *state.port.lock().unwrap();
            let Some(port) = port else { continue };

            let url = format!("http://127.0.0.1:{port}/status");
            let resp = match client.get(&url).timeout(Duration::from_secs(3)).send().await {
                Ok(r) => r,
                Err(_) => continue,
            };
            let Ok(json) = resp.json::<serde_json::Value>().await else { continue };

            let review_count = json.get("review_queue_count").and_then(|v| v.as_i64()).unwrap_or(0);
            let paused = json.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
            let pipeline_running = json.get("pipeline_running").and_then(|v| v.as_bool()).unwrap_or(false);
            let pipeline_error = json.get("pipeline_error").and_then(|v| v.as_str()).map(|s| s.to_string());

            if let Some(tray) = app.tray_by_id("main-tray") {
                let tooltip = if review_count > 0 {
                    format!("File Organizer - {review_count} awaiting review")
                } else {
                    "File Organizer - all caught up".to_string()
                };
                let _ = tray.set_tooltip(Some(tooltip.as_str()));
                #[cfg(target_os = "macos")]
                {
                    let title = if review_count > 0 { format!(" {review_count}") } else { String::new() };
                    let _ = tray.set_title(Some(title.as_str()));
                }
            }

            if last_review_count >= 0 && review_count > last_review_count {
                let _ = app.notification().builder()
                    .title("File Organizer")
                    .body(format!("{review_count} file(s) need your review"))
                    .show();
            }
            last_review_count = review_count;

            let _ = app.emit("backend-status", StatusPayload { review_queue_count: review_count, paused, pipeline_running, pipeline_error });
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(BackendState::default())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            get_backend_status,
            get_backend_logs,
            retry_backend,
            pick_folder,
            show_notification,
            show_main_window,
            open_path,
        ])
        .setup(|app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            let handle = app.handle().clone();
            spawn_backend(&handle);
            poll_backend_status_loop(handle.clone());

            let open_item = MenuItem::with_id(app, "open", "Open File Organizer", true, None::<&str>)?;
            let pause_item = MenuItem::with_id(app, "pause_resume", "Pause Watching", true, None::<&str>)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_item, &pause_item, &separator, &quit_item])?;

            let _tray = TrayIconBuilder::with_id("main-tray")
                .icon(app.default_window_icon().unwrap().clone())
                .menu(&menu)
                .tooltip("File Organizer")
                .on_menu_event(move |app, event| match event.id.as_ref() {
                    "open" => {
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                    "pause_resume" => {
                        let app_handle = app.clone();
                        tauri::async_runtime::spawn(async move {
                            let state = app_handle.state::<BackendState>();
                            let port = *state.port.lock().unwrap();
                            let Some(port) = port else { return };
                            let client = reqwest::Client::new();
                            // Ask current status first so we know whether to pause or resume.
                            if let Ok(resp) = client.get(format!("http://127.0.0.1:{port}/status")).send().await {
                                if let Ok(json) = resp.json::<serde_json::Value>().await {
                                    let paused = json.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
                                    let endpoint = if paused { "resume" } else { "pause" };
                                    let _ = client.post(format!("http://127.0.0.1:{port}/{endpoint}")).send().await;
                                }
                            }
                        });
                    }
                    "quit" => {
                        let state = app.state::<BackendState>();
                        let mut guard = state.child.lock().unwrap();
                        if let Some(child) = guard.take() {
                            let _ = child.kill();
                        }
                        drop(guard);
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let tauri::tray::TrayIconEvent::Click { button: tauri::tray::MouseButton::Left, .. } = event {
                        let app = tray.app_handle();
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.set_focus();
                            let _ = app.emit("tray-opened", ());
                        }
                    }
                })
                .build(app)?;

            if let Some(window) = app.get_webview_window("main") {
                let window_clone = window.clone();
                window.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        // Minimize to tray instead of quitting -- the pipeline keeps running.
                        api.prevent_close();
                        let _ = window_clone.hide();
                    }
                });
            }

            Ok(())
        })
        .on_window_event(|_window, _event| {})
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            // Must handle `Exit` as well as `ExitRequested` here -- an OS-level quit
            // (Cmd+Q, Dock "Quit", an AppleScript "quit" Apple Event, logout) never
            // produces `ExitRequested` for this app, only `Exit`, so relying on
            // `ExitRequested` alone silently orphaned the sidecar on every one of
            // those paths. See `ExitEventKind`'s docs above for the full trace
            // through tao/tauri-runtime-wry that explains why. `CommandChild::kill()`
            // is a plain synchronous OS call, so it's safe to run this late; the
            // `guard.take()` below makes this a no-op if the tray "Quit" menu item's
            // handler already killed the child, so handling both events is harmless.
            if should_kill_child_on_event(&classify_run_event(&event)) {
                let state = app_handle.state::<BackendState>();
                let mut guard = state.child.lock().unwrap();
                if let Some(child) = guard.take() {
                    let _ = child.kill();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn never_started_process_gives_up_immediately_without_counting_an_attempt() {
        let mut attempts = 0u32;
        let decision = decide_restart(false, &mut attempts, MAX_RESTART_ATTEMPTS);
        assert_eq!(decision, RestartDecision::GiveUpNeverStarted);
        // A startup failure isn't a "crash after running" -- shouldn't burn
        // any of the crash-retry budget.
        assert_eq!(attempts, 0);
    }

    #[test]
    fn crash_after_running_retries_up_to_the_configured_limit() {
        let mut attempts = 0u32;
        let max = 3;

        for expected_attempt in 1..=max {
            let decision = decide_restart(true, &mut attempts, max);
            assert_eq!(decision, RestartDecision::Retry);
            assert_eq!(attempts, expected_attempt);
        }
    }

    #[test]
    fn gives_up_once_attempts_exceed_the_limit() {
        let mut attempts = 0u32;
        let max = 3;

        for _ in 0..max {
            assert_eq!(decide_restart(true, &mut attempts, max), RestartDecision::Retry);
        }
        // One more crash after using up the whole budget: give up.
        let decision = decide_restart(true, &mut attempts, max);
        assert_eq!(decision, RestartDecision::GiveUp);
        assert_eq!(attempts, max + 1);

        // Stays given-up if it somehow gets called again without a reset.
        let decision = decide_restart(true, &mut attempts, max);
        assert_eq!(decision, RestartDecision::GiveUp);
    }

    #[test]
    fn zero_max_attempts_gives_up_on_the_first_crash() {
        let mut attempts = 0u32;
        assert_eq!(decide_restart(true, &mut attempts, 0), RestartDecision::GiveUp);
    }

    #[test]
    fn resetting_the_counter_allows_a_fresh_retry_budget() {
        // Mirrors what `retry_backend` does: zero the counter, then the
        // next crash-after-running should retry again instead of staying
        // given-up.
        let mut attempts = 0u32; // retry_backend reset this from a previously-exceeded value
        assert_eq!(decide_restart(true, &mut attempts, 3), RestartDecision::Retry);
        assert_eq!(attempts, 1);
    }

    #[test]
    fn push_log_evicts_oldest_lines_once_over_the_buffer_cap() {
        let state = BackendState::default();
        for i in 0..(LOG_BUFFER_LINES + 10) {
            push_log(&state, format!("line {i}"));
        }
        let buf = state.log_buffer.lock().unwrap();
        assert_eq!(buf.len(), LOG_BUFFER_LINES);
        // Oldest 10 lines should have been evicted; the buffer starts at line 10.
        assert_eq!(buf.front().unwrap(), "line 10");
        assert_eq!(buf.back().unwrap(), &format!("line {}", LOG_BUFFER_LINES + 9));
    }

    #[test]
    fn push_log_keeps_all_lines_under_the_cap() {
        let state = BackendState::default();
        push_log(&state, "only line".to_string());
        let buf = state.log_buffer.lock().unwrap();
        assert_eq!(buf.len(), 1);
        assert_eq!(buf.front().unwrap(), "only line");
    }

    #[test]
    fn classifies_the_real_exit_variant_correctly() {
        // `RunEvent::Exit` is a plain unit variant, so it's the one real
        // `tauri::RunEvent` this test can construct directly (`ExitRequested`
        // carries an `ExitRequestApi` whose fields are private with no public
        // constructor outside the `tauri` crate).
        assert_eq!(classify_run_event(&tauri::RunEvent::Exit), ExitEventKind::Exit);
    }

    #[test]
    fn kills_the_child_on_both_exit_requested_and_exit() {
        // The regression this guards: an OS-level quit only ever produces
        // `Exit`, never `ExitRequested`, for this app (see the long comment
        // above `ExitEventKind`) -- so both must trigger killing the sidecar,
        // not just `ExitRequested`.
        assert!(should_kill_child_on_event(&ExitEventKind::ExitRequested));
        assert!(should_kill_child_on_event(&ExitEventKind::Exit));
    }

    #[test]
    fn does_not_kill_the_child_on_unrelated_events() {
        assert!(!should_kill_child_on_event(&ExitEventKind::Other));
    }
}
