; Instalador de Espectro (Inno Setup 6). Por usuario: no pide administrador.
#define Version "1.0.1"
[Setup]
AppId={{6B0B5B0E-2C0D-4C0B-9D3E-5E1F0A7C9E21}
AppName=Espectro
AppVersion={#Version}
AppPublisher=anderr04
AppPublisherURL=https://github.com/anderr04/espectro
DefaultDirName={localappdata}\Programs\Espectro
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.18362
OutputDir=..\dist
OutputBaseFilename=Espectro-Setup-{#Version}
SetupIconFile=..\espectro.ico
UninstallDisplayIcon={app}\Espectro.exe
UninstallDisplayName=Espectro
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
WizardStyle=modern
AppMutex=EspectroVisualizador
CloseApplications=yes

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Espectro\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Espectro"; Filename: "{app}\Espectro.exe"; AppUserModelID: "anderr04.Espectro"
Name: "{autodesktop}\Espectro"; Filename: "{app}\Espectro.exe"; AppUserModelID: "anderr04.Espectro"; Tasks: desktopicon

[Run]
Filename: "{app}\Espectro.exe"; Description: "{cm:LaunchProgram,Espectro}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\Espectro"
