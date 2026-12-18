; Inno Setup script for MeetNotes. Built by scripts/build_windows.ps1, which passes:
;   /DAppVersion=x.y.z  /DSourceDir=<folder with MeetNotes.exe and python\>  /DOutputDir=<dist>
; Installs for the current user (no administrator rights), like Ollama.

#define AppName "MeetNotes"

[Setup]
AppId={{6C1C3F0E-5B7A-4E0B-9C61-4D8E2A3B7F10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=MeetNotes
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=MeetNotes-Setup-{#AppVersion}
SetupIconFile={#SourceDir}\MeetNotes.ico
UninstallDisplayIcon={app}\MeetNotes.exe
WizardStyle=modern
; ~5 GB of files, most of them PyTorch/CUDA libraries
Compression=lzma2/normal
SolidCompression=no
LZMANumBlockThreads=8
LZMAUseSeparateProcess=yes
DiskSpanning=no
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "&Start MeetNotes when I sign in (in the tray, so meetings are detected)"; GroupDescription: "Startup:"

[InstallDelete]
; a clean Python folder on upgrade, so packages removed in a new version don't linger
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\MeetNotes.exe"; AppUserModelID: "MeetNotes.Desktop"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\MeetNotes.exe"; AppUserModelID: "MeetNotes.Desktop"; Tasks: desktopicon

[Registry]
; the same value the app's Settings toggle reads and writes (meetnotes/autostart.py)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "MeetNotes"; ValueData: """{app}\MeetNotes.exe"" --hidden"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\MeetNotes.exe"; Description: "Start MeetNotes"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "{code:StopCommand}"; Flags: runhidden waituntilterminated; RunOnceId: "StopMeetNotes"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"

[Messages]
FinishedLabel=Setup has installed [name] on your computer.%n%nYour meetings, transcripts and settings are kept in your user folder and are not removed when MeetNotes is uninstalled.

[Code]
// Stop a running MeetNotes (only the copy in the install folder) so its files can be replaced.
function StopCommand(Param: String): String;
begin
  Result := '-NoProfile -Command "Get-Process pythonw -ErrorAction SilentlyContinue | '
    + 'Where-Object { $_.Path -like ''' + ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec('powershell.exe', StopCommand(''), '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
