; PC Stats v2.1 - Inno Setup installer script
; Build with:  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss
; Produces dist\PCStats-setup.exe next to the onefile build.

#define MyAppName "PC Stats"
#define MyAppVersion "2.1"
#define MyAppPublisher "orges-eng"
#define MyAppExeName "PCStats.exe"

[Setup]
AppId={{8F3D2A1B-9C4E-4F6A-B7D1-2E5A0C9F1D34}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=PCStats-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName} {#MyAppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\PCStats.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\PC Stats"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall PC Stats"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PC Stats"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch PC Stats now"; Flags: nowait postinstall skipifsilent
