; StoreHub — double-click Windows installer wrapping install-hub.ps1.
;
; The PowerShell script stays the single setup engine (it is also the repair
; path); this wizard adds the store-owner experience: UAC, directory choice,
; shortcuts, an uninstaller that stops and removes the services. Generated
; data (backend\.env secrets, ProgramData\StoreHub\pgsql database) is
; intentionally left on disk by uninstall so store data survives.
;
; Compile from the repo root (paths are relative to the .iss location, so the
; CI copies this file to the root first):
;   ISCC /DAppVersion=0.2.7 /DHubRoot=hub-package hub-setup.iss

#define AppName "StoreHub"
#ifndef AppVersion
#define AppVersion "0.2.7"
#endif
#ifndef HubRoot
#define HubRoot "hub-package"
#endif

[Setup]
AppId={{7A1C4E9F-2B3D-4E58-9C0F-6D2E8B4A1C35}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=StoreHub
DefaultDirName={autopf}\{#AppName}
PrivilegesRequired=admin
OutputDir=hub-setup
OutputBaseFilename=StoreHub-Setup-{#AppVersion}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut for staff"; \
  GroupDescription: "Additional icons:"

[Files]
Source: "{#HubRoot}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[INI]
Filename: "{userdesktop}\StoreHub.url"; Section: "InternetShortcut"; \
  Key: "URL"; StringValue: "http://localhost:3000"; Tasks: desktopicon

[Icons]
Name: "{userdesktop}\StoreHub"; Filename: "{userdesktop}\StoreHub.url"; \
  Tasks: desktopicon
Name: "{autoprograms}\StoreHub"; Filename: "{userdesktop}\StoreHub.url"

[Run]
Filename: "powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install-hub.ps1"""; \
  WorkingDir: "{app}"; \
  Flags: runhidden waituntilterminated; \
  StatusMsg: "Initialising database and registering services (a couple of minutes on first run)..."

; Stop order matters: API and web first, database last. Generated files
; (backend\.env, ProgramData\StoreHub\pgsql) survive uninstall on purpose.
[UninstallRun]
Filename: "{app}\nssm.exe"; Parameters: "remove StoreHubWeb confirm"; Flags: runhidden
Filename: "{app}\nssm.exe"; Parameters: "remove StoreHubAPI confirm"; Flags: runhidden
Filename: "{app}\nssm.exe"; Parameters: "remove StoreHubDB confirm"; Flags: runhidden
Filename: "{app}\pgsql\bin\pg_ctl.exe"; Parameters: "-D ""{commonappdata}\StoreHub\pgsql"" stop"; Flags: runhidden
