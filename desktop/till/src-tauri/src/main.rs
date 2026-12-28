// StoreHub Till: kiosk webview for the store Hub's staff UI.
// First run asks for the Hub address; it is persisted and reused on boot.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::path::PathBuf;
use tauri::{Manager, Url};

fn config_path(app: &tauri::AppHandle) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|dir| dir.join("hub.json"))
}

fn load_hub_url(app: &tauri::AppHandle) -> Option<String> {
    let path = config_path(app)?;
    fs::read_to_string(path).ok().map(|text| text.trim().trim_matches('"').to_string())
}

fn save_hub_url(app: &tauri::AppHandle, url: &str) -> Result<(), String> {
    let path = config_path(app).ok_or("no config directory")?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    fs::write(&path, format!("\"{}\"", url.trim())).map_err(|error| error.to_string())
}

fn valid_hub(raw: &str) -> Option<Url> {
    let trimmed = raw.trim();
    let candidate = if trimmed.starts_with("http") { trimmed.to_string() } else { format!("http://{}", trimmed) };
    Url::parse(&candidate).ok().filter(|url| url.host_str().is_some())
}

fn show_setup(app: &tauri::AppHandle) -> tauri::Result<()> {
    tauri::WebviewWindowBuilder::new(
        app,
        "setup",
        tauri::WebviewUrl::App("setup.html".into()),
    )
    .title("StoreHub Till — connect to your Hub")
    .inner_size(560.0, 360.0)
    .build()
    .map(|_| ())
}

fn main() {
    // WebView2 on some GPU drivers paints the window black; this flag is the
    // standard workaround (no effect on non-Windows platforms).
    #[cfg(windows)]
    std::env::set_var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-gpu");
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![set_hub_address, get_hub_address, launch_hub])
        // The config declares no windows: tauri.conf.json must not auto-create
        // one, because a config window without a url defaults to index.html,
        // which this shell does not ship ("asset not found: index.html").
        // Decide here instead: a saved, valid Hub address opens the Hub UI
        // straight away; otherwise show the first-run setup page.
        .setup(|app| {
            let handle = app.handle().clone();
            let saved = load_hub_url(&handle).and_then(|raw| valid_hub(&raw));
            match saved {
                Some(url) => {
                    tauri::WebviewWindowBuilder::new(&handle, "main", tauri::WebviewUrl::External(url))
                        .title("StoreHub Till")
                        .maximized(true)
                        .build()?;
                }
                None => show_setup(&handle)?,
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running StoreHub Till");
}

#[tauri::command]
fn get_hub_address(app: tauri::AppHandle) -> Option<String> {
    load_hub_url(&app)
}

#[tauri::command]
fn set_hub_address(app: tauri::AppHandle, raw: String) -> Result<String, String> {
    let url = valid_hub(&raw).ok_or("enter the hub address, e.g. http://192.168.1.2:3000")?;
    save_hub_url(&app, url.as_str())?;
    Ok(url.to_string())
}

#[tauri::command]
fn launch_hub(app: tauri::AppHandle, raw: String) -> Result<(), String> {
    let url = valid_hub(&raw).ok_or("enter the hub address, e.g. http://192.168.1.2:3000")?;
    save_hub_url(&app, url.as_str())?;
    tauri::WebviewWindowBuilder::new(&app, "main", tauri::WebviewUrl::External(url))
        .title("StoreHub Till")
        .maximized(true)
        .build()
        .map(|window| {
            let setup = app.get_webview_window("setup");
            if let Some(window) = setup {
                window.close().ok();
            }
        })
        .map_err(|error| error.to_string())
}
