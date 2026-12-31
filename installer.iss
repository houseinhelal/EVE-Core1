[Setup]
AppName=EVE
AppVersion=0.26
AppPublisher=Housein
DefaultDirName={autopf}\EVE
DefaultGroupName=EVE
OutputBaseFilename=EVE-Setup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest

[Files]
Source: "dist\EVE.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\EVE"; Filename: "{app}\EVE.exe"
Name: "{autodesktop}\EVE"; Filename: "{app}\EVE.exe"

[Run]
Filename: "{app}\EVE.exe"; Description: "تشغيل EVE"; Flags: nowait postinstall skipifsilent
