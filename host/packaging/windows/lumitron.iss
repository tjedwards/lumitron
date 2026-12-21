; Inno Setup 6 script: per-user installer for the Windows app (RELEASING.md).
; Built by .github/workflows/release.yml:
;   ISCC /DAppVersion=0.5.0-beta.2 /DAppNumVersion=0.5.0.2 /DSourceDir=..\..\dist\Lumitron /O..\..\dist lumitron.iss
; Output: Lumitron-Setup-<AppVersion>.exe (the name host_update.installer_url expects).
;
; Trust model: no admin rights ever (PrivilegesRequired=lowest), installs into %LOCALAPPDATA%\Programs\Lumitron.
; Updates run this silently (/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS) only after the user
; asked in the app; the app verified its signed sha256 first (host_update.py).

#ifndef AppVersion
  #error Define AppVersion (/DAppVersion=X.Y.Z[-beta.N])
#endif
#ifndef AppNumVersion
  #define AppNumVersion "0.0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\Lumitron"
#endif

[Setup]
; Tell the shell about the lumitron:// URL scheme registered below (install and uninstall)
ChangesAssociations=yes
; Fixed forever: identifies the installation for upgrades and uninstall.
AppId={{8B0E6C52-4D3A-4F0B-9E57-2C8F5A1D7E43}
AppName=Lumitron
AppVersion={#AppVersion}
AppVerName=Lumitron {#AppVersion}
AppPublisher=Lumitron
AppPublisherURL=https://github.com/tjedwards/lumitron
AppUpdatesURL=https://github.com/tjedwards/lumitron/releases
VersionInfoVersion={#AppNumVersion}
PrivilegesRequired=lowest
SetupIconFile=..\..\src\lumitron_host\lumitron_assets\brand\lumitron.ico
; {userpf} = %LOCALAPPDATA%\Programs in a per-user install.
DefaultDirName={userpf}\Lumitron
DisableDirPage=yes
UsePreviousAppDir=no
DefaultGroupName=Lumitron
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; The app is closed by the updater itself; these are the safety net. Never let Restart Manager relaunch it too
; (the [Run] entry below does that), or there would be two instances.
CloseApplications=force
RestartApplications=no
OutputBaseFilename=Lumitron-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Lumitron.exe
SetupLogging=yes

[InstallDelete]
; PyInstaller onedir: drop the previous build's libraries so removed DLLs / QML files don't linger.
; User data lives in %APPDATA%\Lumitron and %LOCALAPPDATA%\Lumitron, never under {app}.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "startup"; Description: "Start Lumitron when I sign in"; Flags: checkedonce
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: checkedonce

[Icons]
; AppUserModelID: toasts (and their "Update now" button) are attributed to this shortcut's app.
Name: "{userprograms}\Lumitron"; Filename: "{app}\Lumitron.exe"; AppUserModelID: "Lumitron.App"
Name: "{userdesktop}\Lumitron"; Filename: "{app}\Lumitron.exe"; AppUserModelID: "Lumitron.App"; Tasks: desktopicon

[Registry]
; Same value the tray's "Start at login" writes (oslayer.windows.adapters.RegistryRunAutostart): quoted path.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Lumitron"; ValueData: """{app}\Lumitron.exe"""; Tasks: startup; Flags: uninsdeletevalue
; lumitron:// share links ("Send to Lumitron"): the CLI path of Lumitron.exe, which never applies a pending update.
Root: HKCU; Subkey: "Software\Classes\lumitron"; ValueType: string; ValueName: ""; ValueData: "URL:Lumitron share link"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\lumitron"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\lumitron\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\Lumitron.exe"",0"
Root: HKCU; Subkey: "Software\Classes\lumitron\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Lumitron.exe"" share open -- ""%1"""
; Written by the app at start (toast attribution); removed with it.
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\Lumitron.App"; Flags: uninsdeletekey dontcreatekey
; Open with -> Lumitron for .png (per-user; never becomes the default .png handler; never deletes .png or OpenWithProgids)
Root: HKCU; Subkey: "Software\Classes\Lumitron.Image"; ValueType: string; ValueName: ""; ValueData: "Lumitron image"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Lumitron.Image\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\Lumitron.exe"",0"
Root: HKCU; Subkey: "Software\Classes\Lumitron.Image\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Lumitron"
Root: HKCU; Subkey: "Software\Classes\Lumitron.Image\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Lumitron.exe"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\.png\OpenWithProgids"; ValueType: none; ValueName: "Lumitron.Image"; Flags: uninsdeletevalue

[Run]
; First (interactive) install: a "Launch Lumitron" checkbox on the last page.
Filename: "{app}\Lumitron.exe"; Description: "Launch Lumitron"; Flags: nowait postinstall skipifsilent
; Silent update: relaunch the app the update closed.
Filename: "{app}\Lumitron.exe"; Flags: nowait skipifnotsilent

[Code]
// Wait (up to 15 s) for the running app to release its single-instance mutex (host_update.APP_MUTEX) after it
// started this installer and quit, so no file is locked while it is replaced.
function InitializeSetup(): Boolean;
var
  i: Integer;
begin
  i := 0;
  // Only a silent update waits: then the app has just started us and is exiting. An interactive install
  // relies on CloseApplications instead of a blank 15 s pause.
  while WizardSilent and CheckForMutexes('LumitronAppMutex') and (i < 30) do
  begin
    Sleep(500);
    i := i + 1;
  end;
  Result := True;
end;
