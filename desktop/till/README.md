# StoreHub Till (client shell)

A deliberately tiny Tauri app: a kiosk webview for the Hub's staff UI plus a
first-run screen that remembers the Hub address. No local database, nothing to
sync — all business data lives on the Hub PC.

## Build (on a Windows machine)

1. Install Rust + Node 20.
2. `npm install`
3. `npm run tauri build` → installer under `src-tauri/target/release/bundle/`.

## First run

The shell asks for the Hub address once (e.g. `http://192.168.1.2:3000`),
stores it in `%APPDATA%/StoreHubTill/hub.json`, and reopens it full-screen
afterwards. Changing the address: system menu → "Change hub address".
