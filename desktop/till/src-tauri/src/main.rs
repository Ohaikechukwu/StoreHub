// StoreHub Till: kiosk webview for the store Hub's staff UI.
// First run asks for the Hub address; it is persisted and reused on boot.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::path::PathBuf;
use tauri::Url;

fn config_path() -> Option<PathBuf> {
    dirs_next::config_dir().map(|dir| dir.join("StoreHubTill").join("hub.json"))
}

fn load_hub_url() -> Option<String> {
    let path = config_path()?;
    fs::read_to_string(path).ok().map(|text| text.trim().trim_matches('"').to_string())
}

fn save_hub_url(url: &str) -> Result<(), String> {
    let path = config_path().ok_or("no config directory")?;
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

fn main() {
    let stored = load_hub_url();
    let startup = stored.as_deref().and_then(valid_hub);
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![set_hub_address, get_hub_address])
        .setup(move |app| {
            match startup {
                Some(url) => {
                    tauri::WebviewWindowBuilder::new(app, "main", tauri::WebviewUrl::External(url))
                        .title("StoreHub Till")
                        .maximized(true)
                        .build()?;
                }
                None => {
                    // No hub configured yet: open the bundled setup page that
                    // calls the set_hub_address command, then relaunch into it.
                    tauri::WebviewWindowBuilder::new(
                        app,
                        "setup",
                        tauri::WebviewUrl::App("setup.html".into()),
                    )
                    .title("StoreHub Till — connect to your Hub")
                    .inner_size(560.0, 360.0)
                    .build()?;
                }
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running StoreHub Till");
}

#[tauri::command]
fn set_hub_address(raw: String) -> Result<String, String> {
    let url = valid_hub(&raw).ok_or("enter the hub address, e.g. http://192.168.1.2:3000")?;
    save_hub_url(url.as_str())?;
    Ok(url.to_string())
}

#[tauri::command]
fn get_hub_address() -> Option<String> {
    load_hub_url()
}
