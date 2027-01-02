; Inno Setup script for EVE-Setup.exe (free: jrsoftware.org/isinfo.php)
; Build order: pyinstaller eve.spec   -> dist\EVE.exe
;              then compile this file -> Output\EVE-Setup.exe
; Memory is NOT installed here: eve_app.py keeps it per-user under
; %LOCALAPPDATA%\EVE so upgrades/uninstall never delete Housein's data.
[Setup]
AppId={{8E7A1C42-5B3D-4F6A-9E21-0E7EC0126026}
AppName=EVE
AppVersion=0.32.0
AppPublisher=Housein
DefaultDirName={autopf}\EVE
DefaultGroupName=EVE
OutputBaseFilename=EVE-Setup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
UninstallDisplayName=EVE — مساعد حسين
UninstallDisplayIcon={app}\EVE.exe
CloseApplications=yes
RestartApplications=no

[Files]
Source: "dist\EVE.exe"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{localappdata}\EVE"

[Icons]
Name: "{group}\EVE"; Filename: "{app}\EVE.exe"; WorkingDir: "{localappdata}\EVE"
Name: "{autodesktop}\EVE"; Filename: "{app}\EVE.exe"; WorkingDir: "{localappdata}\EVE"

[Run]
Filename: "{app}\EVE.exe"; Description: "تشغيل EVE"; WorkingDir: "{localappdata}\EVE"; Flags: nowait postinstall skipifsilent

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "EVE"; ValueData: """{app}\EVE.exe"" --central"; Flags: uninsdeletevalue
