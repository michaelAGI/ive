//! Desktop lifecycle: the app owns one bundled backend and a separate user data directory.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    fs::{self, OpenOptions},
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex, mpsc, atomic::{AtomicBool, Ordering}},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_notification::{NotificationExt, PermissionState};
mod updates;
mod tray;

#[derive(Default)]
struct Backend(Mutex<Option<Child>>, AtomicBool);
impl Backend {
    fn stop(&self) {
        self.1.store(true, Ordering::SeqCst);
        let Some(mut child) = self.0.lock().unwrap().take() else { return };
        // Signal only our child. The backend performs its own bounded PTY cleanup.
        if child.try_wait().ok().flatten().is_none() {
            unsafe { libc::kill(child.id() as i32, libc::SIGTERM); }
            let deadline = Instant::now() + Duration::from_secs(12);
            while Instant::now() < deadline {
                if child.try_wait().ok().flatten().is_some() { return; }
                thread::sleep(Duration::from_millis(100));
            }
            let _ = child.kill();
        }
        let _ = child.wait();
    }
}
impl Drop for Backend { fn drop(&mut self) { self.stop(); } }

type Failure = Arc<Mutex<Option<(String, String)>>>;

fn external_url(url: &tauri::Url) {
    if matches!(url.scheme(), "http" | "https" | "mailto") {
        // Pass URL as one argument; never interpret links as shell code.
        let _ = Command::new("/usr/bin/open").arg(url.as_str())
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
    }
}

fn alert_text(text: &str, limit: usize) -> String {
    text.chars().filter(|c| !c.is_control()).take(limit).collect::<String>().trim().to_owned()
}

fn bring_to_front(window: &tauri::WebviewWindow) -> Result<(), String> {
    if window.is_minimized().unwrap_or(false) { window.unminimize().map_err(|e| e.to_string())?; }
    window.show().map_err(|e| e.to_string())?;
    window.set_focus().map_err(|e| e.to_string())
}

/// A "needs you" alert outside the window. Ok(false) when macOS will not show
/// it; never waits for the user.
#[tauri::command]
fn needs_you_notify(app: tauri::AppHandle, title: String, body: String, tag: String) -> Result<bool, String> {
    let center = app.notification();
    if !matches!(center.permission_state(), Ok(PermissionState::Granted)) { return Ok(false); }
    let (title, body, tag) = (alert_text(&title, 120), alert_text(&body, 240), alert_text(&tag, 120));
    if title.is_empty() && body.is_empty() { return Ok(false); }
    let mut notification = center.builder().title(if title.is_empty() { "IVE".to_owned() } else { title }).body(body);
    if !tag.is_empty() { notification = notification.extra("tag", tag); }
    Ok(notification.show().is_ok())
}

/// Dock badge with the number of waiting sessions; None or 0 clears it.
#[tauri::command]
fn set_badge_count(window: tauri::WebviewWindow, count: Option<u64>) -> Result<(), String> {
    let count = count.filter(|c| *c > 0).map(|c| i64::try_from(c).unwrap_or(i64::MAX));
    window.set_badge_count(count).map_err(|e| e.to_string())
}

#[tauri::command]
fn focus_main_window(window: tauri::WebviewWindow) -> Result<(), String> {
    bring_to_front(&window)
}

#[tauri::command]
fn window_is_focused(window: tauri::WebviewWindow) -> Result<bool, String> {
    window.is_focused().map_err(|e| e.to_string())
}

/// The last terminal profile's colors, so the startup screen (and the window
/// behind it) opens in them instead of a fixed dark blue.
struct StartupColors(PathBuf);
const STARTUP_KEYS: [&str; 5] = ["bg", "ink", "muted", "faint", "accent"];

fn hex_rgb(value: &str) -> Option<(u8, u8, u8)> {
    let hex = value.strip_prefix('#')?;
    if hex.len() != 6 || !hex.bytes().all(|b| b.is_ascii_hexdigit()) { return None; }
    let byte = |i: usize| u8::from_str_radix(&hex[i..i + 2], 16).ok();
    Some((byte(0)?, byte(2)?, byte(4)?))
}

/// Only plain #rrggbb colors and a known scheme pass; anything else keeps the default screen.
fn startup_palette(value: &serde_json::Value) -> Option<serde_json::Value> {
    let mut palette = serde_json::Map::new();
    for key in STARTUP_KEYS {
        let color = value.get(key)?.as_str()?.to_ascii_lowercase();
        hex_rgb(&color)?;
        palette.insert(key.into(), color.into());
    }
    let scheme = value.get("scheme")?.as_str()?;
    if !matches!(scheme, "dark" | "light") { return None; }
    palette.insert("scheme".into(), scheme.into());
    Some(palette.into())
}

fn saved_startup_colors(path: &Path) -> Option<serde_json::Value> {
    let bytes = fs::read(path).ok().filter(|b| b.len() <= 4096)?;
    startup_palette(&serde_json::from_slice(&bytes).ok()?)
}

#[tauri::command]
fn remember_startup_colors(state: tauri::State<StartupColors>, colors: serde_json::Value) -> Result<(), String> {
    let palette = startup_palette(&colors).ok_or("Unsupported startup colors")?;
    if saved_startup_colors(&state.0).as_ref() == Some(&palette) { return Ok(()); }
    let temp = state.0.with_extension("json.tmp");
    fs::write(&temp, serde_json::to_vec(&palette).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    fs::rename(&temp, &state.0).map_err(|e| e.to_string())
}

fn finder_path() -> String {
    let home = std::env::var("HOME").unwrap_or_default();
    let mut entries = Vec::<PathBuf>::new();
    // Finder does not inherit the PATH configured in a terminal. Read only the
    // PATH from a bounded login shell, then add conventional install locations.
    let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/zsh".into());
    if let Ok(mut process) = Command::new(shell).args(["-ilc", "printf '\\nIVE_DESKTOP_PATH=%s\\n' \"$PATH\""])
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn() {
        // Drain concurrently: shell startup output must not fill the pipe.
        let stdout = process.stdout.take().unwrap();
        let (sender, receiver) = mpsc::channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout.take(1_048_576)).lines().map_while(Result::ok) {
                if let Some(path) = line.strip_prefix("IVE_DESKTOP_PATH=") {
                    let _ = sender.send(path.to_owned()); break;
                }
            }
        });
        let deadline = Instant::now() + Duration::from_secs(4);
        loop {
            if process.try_wait().ok().flatten().is_some() {
                if let Ok(path) = receiver.recv_timeout(Duration::from_millis(250)) {
                    entries.extend(std::env::split_paths(&path));
                }
                break;
            }
            if Instant::now() > deadline { let _ = process.kill(); let _ = process.wait(); break; }
            thread::sleep(Duration::from_millis(25));
        }
    }
    for p in [format!("{home}/.local/bin"), format!("{home}/.volta/bin"), format!("{home}/.asdf/shims"),
        format!("{home}/.cargo/bin"), "/opt/homebrew/bin".into(), "/usr/local/bin".into(),
        "/usr/bin".into(), "/bin".into(), "/usr/sbin".into(), "/sbin".into()] {
        entries.push(PathBuf::from(p));
    }
    if let Some(path) = std::env::var_os("PATH") { entries.extend(std::env::split_paths(&path)); }
    entries.retain(|p| p.is_absolute());
    let mut unique = Vec::new();
    for entry in entries { if !unique.contains(&entry) { unique.push(entry); } }
    std::env::join_paths(unique).unwrap_or_default().to_string_lossy().into_owned()
}

fn ready(port: u16, nonce: &str) -> bool {
    let addr: SocketAddr = ([127, 0, 0, 1], port).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) else { return false };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    if write!(stream, "GET /ready HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n").is_err() { return false; }
    let mut response = String::new();
    if stream.take(65536).read_to_string(&mut response).is_err() { return false; }
    if !response.starts_with("HTTP/1.0 200") && !response.starts_with("HTTP/1.1 200") { return false; }
    response.split_once("\r\n\r\n").and_then(|(_, body)| serde_json::from_str::<serde_json::Value>(body).ok())
        .is_some_and(|data| data["desktop_instance"].as_str() == Some(nonce))
}

fn show_failure(window: &tauri::WebviewWindow, failure: &Failure, detail: String) {
    *failure.lock().unwrap() = Some(("IVE stopped unexpectedly".into(), detail.clone()));
    let _ = window.navigate("tauri://localhost/desktop-startup.html".parse().unwrap());
}

fn spawn_backend(app: &tauri::AppHandle, data_dir: &Path, port: u16, nonce: &str) -> Result<PathBuf, String> {
    fs::create_dir_all(data_dir).map_err(|e| e.to_string())?;
    let log = data_dir.join("desktop-backend.log");
    if fs::metadata(&log).is_ok_and(|m| m.len() > 5_000_000) { let _ = fs::rename(&log, data_dir.join("desktop-backend.previous.log")); }
    let output = OpenOptions::new().create(true).append(true).open(&log).map_err(|e| e.to_string())?;
    let resources = app.path().resource_dir().map_err(|e| e.to_string())?;
    let executable = resources.join("backend/ive-backend");
    if !executable.is_file() { return Err(format!("The bundled service is missing: {}", executable.display())); }
    // A stable, dedicated port preserves localStorage across launches. Never
    // attach to an unrelated listener or the developer workspace on port 5111.
    let probe = TcpListener::bind(("127.0.0.1", port))
        .map_err(|_| format!("Local port {port} is already in use. Quit the other IVE app and open IVE again."))?;
    let mut command = Command::new(executable);
    for (key, _) in std::env::vars_os() {
        let k = key.to_string_lossy();
        if k.starts_with("IVE_") || k.starts_with("COMMANDER_") || matches!(k.as_ref(), "PYTHONPATH" | "PYTHONHOME" | "VIRTUAL_ENV") { command.env_remove(key); }
    }
    if let Some(opt_out) = std::env::var_os("IVE_TELEMETRY") { command.env("IVE_TELEMETRY", opt_out); }
    command.args(["--headless"]).current_dir(data_dir)
        .env("COMMANDER_HOST", "127.0.0.1").env("COMMANDER_PORT", port.to_string())
        .env("IVE_DATA_DIR", data_dir).env("IVE_DESKTOP_INSTANCE", nonce)
        .env("PATH", finder_path()).env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null()).stdout(Stdio::from(output.try_clone().map_err(|e| e.to_string())?))
        .stderr(Stdio::from(output));
    drop(probe);
    let mut child = command.spawn().map_err(|e| format!("The local service could not start: {e}"))?;
    let pid = child.id();
    let state = app.state::<Backend>();
    let mut guard = state.0.lock().unwrap();
    if state.1.load(Ordering::SeqCst) {
        let _ = child.kill(); let _ = child.wait();
        return Err("IVE is quitting.".into());
    }
    *guard = Some(child);
    drop(guard);
    let _ = fs::write(data_dir.join("desktop-runtime.json"), serde_json::to_vec_pretty(&serde_json::json!({
        "pid": pid, "port": port, "app_pid": std::process::id(), "version": env!("CARGO_PKG_VERSION")
    })).unwrap());
    Ok(log)
}

fn main() {
    let failure: Failure = Default::default();
    let app = tauri::Builder::default().manage(Backend::default()).manage(updates::Updates::default())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![needs_you_notify, set_badge_count, focus_main_window, window_is_focused, remember_startup_colors,
            updates::desktop_update_status, updates::desktop_update_check, updates::desktop_update_automatic,
            updates::desktop_update_download, updates::desktop_update_install, updates::desktop_update_restart])
        .setup(move |app| {
            let port = std::env::var("IVE_DESKTOP_PORT").ok().and_then(|s| s.parse::<u16>().ok()).filter(|p| *p > 1024).unwrap_or(5112);
            let data_dir = std::env::var_os("IVE_DESKTOP_DATA_DIR").map(PathBuf::from)
                .filter(|p| p.is_absolute()).unwrap_or(app.path().app_data_dir()?);
            fs::create_dir_all(&data_dir)?;
            let window_receipt = data_dir.join("desktop-window.json");
            let startup_colors = data_dir.join("desktop-startup-colors.json");
            let saved_colors = saved_startup_colors(&startup_colors);
            app.manage(StartupColors(startup_colors));
            let origin = format!("http://127.0.0.1:{port}");
            updates::configure(app.handle(), &data_dir, origin.clone())?;
            // The eyelid in the menu bar: created here on the main thread, it shows
            // "checking" until the backend answers and then follows its status.
            if let Err(error) = tray::install(app.handle(), port, data_dir.clone()) { eprintln!("menu bar item unavailable: {error}"); }
            let own_origin = origin.clone();
            let current_failure = failure.clone();
            let window_background = saved_colors.as_ref().and_then(|c| hex_rgb(c["bg"].as_str()?));
            let mut builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("desktop-startup.html".into()))
                .title("IVE").inner_size(1400.0, 900.0).min_inner_size(900.0, 600.0)
                .initialization_script(format!("window.__IVE_BACKEND__={};window.__IVE_STARTUP_COLORS__={};",
                    serde_json::to_string(&origin).unwrap(), saved_colors.unwrap_or(serde_json::Value::Null)))
                .on_navigation(move |url| {
                    if url.scheme() == "tauri" || (url.origin().ascii_serialization() == own_origin) { return true; }
                    external_url(url); false
                })
                .on_new_window(|url, _| { external_url(&url); tauri::webview::NewWindowResponse::Deny })
                .on_page_load(move |window, payload| {
                    if payload.event() == tauri::webview::PageLoadEvent::Finished {
                        let _ = fs::write(&window_receipt, serde_json::to_vec(&serde_json::json!({
                            "url": payload.url().as_str(), "loaded": true,
                            "app_pid": std::process::id(), "version": env!("CARGO_PKG_VERSION")
                        })).unwrap());
                    }
                    if let Some((title, detail)) = current_failure.lock().unwrap().as_ref() {
                        let _ = window.eval(&format!("window.iveDesktopStatus?.({}, {})", serde_json::to_string(title).unwrap(), serde_json::to_string(detail).unwrap()));
                    }
                });
            if let Some((r, g, b)) = window_background { builder = builder.background_color(tauri::window::Color(r, g, b, 255)); }
            let window = builder.build()?;
            let handle = app.handle().clone();
            // A click on a notification brings the window back; the page then
            // focuses the oldest open question itself.
            let click_handle = handle.clone();
            let _ = app.notification().on_action(move |_| {
                if let Some(main) = click_handle.get_webview_window("main") { let _ = bring_to_front(&main); }
            });
            let signal_handle = handle.clone();
            let _ = ctrlc::set_handler(move || signal_handle.exit(0));
            let failure = failure.clone();
            thread::spawn(move || {
                // Never replace a bundle while another instance owns its service.
                let update_probe = match TcpListener::bind(("127.0.0.1", port)) {
                    Ok(probe) => probe,
                    Err(_) => { show_failure(&window, &failure, format!("Local port {port} is already in use. Quit the other IVE app and open IVE again.")); return; }
                };
                if updates::install_on_launch(&handle) { return; }
                drop(update_probe);
                let nonce = format!("{}-{}", std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos());
                let log = match spawn_backend(&handle, &data_dir, port, &nonce) {
                    Ok(path) => path,
                    Err(error) => { show_failure(&window, &failure, error); return; }
                };
                let deadline = Instant::now() + Duration::from_secs(75);
                loop {
                    let exited = handle.state::<Backend>().0.lock().unwrap().as_mut().and_then(|p| p.try_wait().ok().flatten());
                    if let Some(status) = exited { show_failure(&window, &failure, format!("The local service stopped ({status}).\nDiagnostics: {}", log.display())); return; }
                    if ready(port, &nonce) { tray::set_backend_ready(true); break; }
                    if Instant::now() > deadline {
                        handle.state::<Backend>().stop();
                        show_failure(&window, &failure, format!("The local service is not responding.\nDiagnostics: {}", log.display())); return;
                    }
                    thread::sleep(Duration::from_millis(200));
                }
                if let Err(error) = window.navigate(origin.parse().unwrap()) { show_failure(&window, &failure, error.to_string()); }

                // Detect failures after startup as well, rather than leaving a
                // disconnected workspace looking ready forever.
                loop {
                    thread::sleep(Duration::from_secs(2));
                    let state = handle.state::<Backend>();
                    let mut guard = state.0.lock().unwrap();
                    let Some(child) = guard.as_mut() else { return; };
                    if let Ok(Some(status)) = child.try_wait() {
                        drop(guard);
                        tray::set_backend_ready(false);
                        show_failure(&window, &failure, format!("The local service stopped ({status}).\nDiagnostics: {}", log.display())); return;
                    }
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!()).expect("IVE could not start");
    app.run(|handle, event| {
        if matches!(event, tauri::RunEvent::Exit) { tray::set_backend_ready(false); handle.state::<Backend>().stop(); }
        // Closing the window keeps IVE, its agents and the menu bar item running;
        // the Dock icon or the menu bar brings the window back. Quit ends everything.
        if let tauri::RunEvent::WindowEvent { label, event: tauri::WindowEvent::CloseRequested { api, .. }, .. } = &event {
            if label == "main" {
                api.prevent_close();
                if let Some(window) = handle.get_webview_window("main") { let _ = window.hide(); }
            }
        }
        #[cfg(target_os = "macos")]
        if let tauri::RunEvent::Reopen { .. } = &event {
            if let Some(window) = handle.get_webview_window("main") { let _ = bring_to_front(&window); }
        }
    });
}

#[cfg(test)]
mod startup_color_tests {
    use super::*;

    #[test]
    fn accepts_plain_colors_and_a_known_scheme() {
        let input = serde_json::json!({"bg": "#212734", "ink": "#E6E6E6", "muted": "#9aa3b5", "faint": "#6c7489", "accent": "#89b4fa", "scheme": "dark", "extra": "ignored"});
        let palette = startup_palette(&input).unwrap();
        assert_eq!(palette["ink"], "#e6e6e6");
        assert!(palette.get("extra").is_none());
        assert_eq!(hex_rgb("#212734"), Some((0x21, 0x27, 0x34)));
    }

    #[test]
    fn rejects_anything_that_could_escape_the_page() {
        for bad in ["red", "#fff", "#12345g", "#123456;}body{display:none", "rgb(1,2,3)"] {
            let input = serde_json::json!({"bg": bad, "ink": "#ffffff", "muted": "#ffffff", "faint": "#ffffff", "accent": "#ffffff", "scheme": "dark"});
            assert!(startup_palette(&input).is_none(), "{bad}");
        }
        let input = serde_json::json!({"bg": "#000000", "ink": "#ffffff", "muted": "#ffffff", "faint": "#ffffff", "accent": "#ffffff", "scheme": "auto"});
        assert!(startup_palette(&input).is_none());
    }

    #[test]
    fn a_saved_palette_round_trips_and_a_broken_file_is_ignored() {
        let dir = std::env::temp_dir().join(format!("ive-startup-colors-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("desktop-startup-colors.json");
        fs::write(&path, b"{not json").unwrap();
        assert!(saved_startup_colors(&path).is_none());
        let palette = serde_json::json!({"bg": "#dfdbc3", "ink": "#4d2f2d", "muted": "#6b5a4e", "faint": "#857565", "accent": "#30547b", "scheme": "light"});
        fs::write(&path, serde_json::to_vec(&palette).unwrap()).unwrap();
        assert_eq!(saved_startup_colors(&path), Some(palette));
        let _ = fs::remove_dir_all(&dir);
    }
}
