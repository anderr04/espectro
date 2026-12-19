; Instalador de Espectro (Inno Setup 6). Por usuario: no pide administrador.
#define Version "1.1.0"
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
ChangesAssociations=yes

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
es.AudioFile=Archivo de audio
en.AudioFile=Audio file
es.PickDefault=Elegir Espectro para abrir la música (abre los Ajustes de Windows)
en.PickDefault=Choose Espectro as the default music app (opens Windows Settings)
es.AppDesc=Visualizador y reproductor de música
en.AppDesc=Music visualizer and player

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Espectro\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Espectro"; Filename: "{app}\Espectro.exe"; AppUserModelID: "anderr04.Espectro"
Name: "{autodesktop}\Espectro"; Filename: "{app}\Espectro.exe"; AppUserModelID: "anderr04.Espectro"; Tasks: desktopicon

; Windows no deja que un programa se ponga solo como predeterminado: aquí se
; registra como candidato y el usuario lo elige en Ajustes o en "Abrir con".
[Registry]
Root: HKCU; Subkey: "Software\Classes\Espectro.Audio"; ValueType: string; ValueData: "{cm:AudioFile}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Espectro.Audio"; ValueType: string; ValueName: "AppUserModelID"; ValueData: "anderr04.Espectro"
Root: HKCU; Subkey: "Software\Classes\Espectro.Audio\DefaultIcon"; ValueType: string; ValueData: "{app}\Espectro.exe,0"
Root: HKCU; Subkey: "Software\Classes\Espectro.Audio\shell\open\command"; ValueType: string; ValueData: """{app}\Espectro.exe"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Espectro"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\shell\open\command"; ValueType: string; ValueData: """{app}\Espectro.exe"" ""%1"""
Root: HKCU; Subkey: "Software\anderr04"; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\anderr04\Espectro"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "Espectro"
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "{cm:AppDesc}"
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\Espectro.exe,0"
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "Espectro"; ValueData: "Software\anderr04\Espectro\Capabilities"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".mp3"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".mp3"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.mp3\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".flac"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".flac"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.flac\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".wav"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".wav"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.wav\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".m4a"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".m4a"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.m4a\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".aac"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".aac"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.aac\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ogg"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".ogg"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.ogg\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".oga"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".oga"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.oga\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\anderr04\Espectro\Capabilities\FileAssociations"; ValueType: string; ValueName: ".opus"; ValueData: "Espectro.Audio"
Root: HKCU; Subkey: "Software\Classes\Applications\Espectro.exe\SupportedTypes"; ValueType: string; ValueName: ".opus"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\.opus\OpenWithProgids"; ValueType: string; ValueName: "Espectro.Audio"; ValueData: ""; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Espectro.exe"; Description: "{cm:LaunchProgram,Espectro}"; Flags: nowait postinstall skipifsilent
Filename: "ms-settings:defaultapps?registeredAppUser=Espectro"; Description: "{cm:PickDefault}"; Flags: shellexec nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\Espectro"
