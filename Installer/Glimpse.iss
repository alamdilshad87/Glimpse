; Inno Setup script for Glimpse-Setup.exe
; Build with build.bat (needs Inno Setup 6: https://jrsoftware.org/isinfo.php)
;
; Installs for the current user only (no admin prompt), into
;   %LOCALAPPDATA%\Programs\Glimpse      the program
; and the app keeps its own data (AI models, search index) in
;   %LOCALAPPDATA%\Glimpse               never inside any photo folder

#define AppName "Glimpse"
#define AppVersion "1.0.0"
#define AppExe "Glimpse.exe"

[Setup]
AppId={{6F1C2B7E-4E0A-4F4B-9A3D-5D2C8E7B1A90}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Glimpse
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
OutputDir=output
OutputBaseFilename=Glimpse-Setup-{#AppVersion}
SetupIconFile=app\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
AppMutex=GlimpseDesktopApp
CloseApplications=yes
LicenseFile=LICENSE.txt

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "dist\Glimpse\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "StopGlimpse"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\Glimpse');
    if not DirExists(DataDir) then
      DataDir := ExpandConstant('{localappdata}\PhotoFinder');  { builds made before the rename }
    if DirExists(DataDir) then
      if SuppressibleMsgBox('Also delete Glimpse''s search data and downloaded AI models?' + #13#10 + #13#10 +
                'This removes the face index, saved people and the ~900 MB of AI models in:' + #13#10 +
                DataDir + #13#10 + #13#10 +
                'Your photos are NOT touched either way.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
