#define AppVersion "0.9.0"
#define ReleaseDir "..\dist\windows\VisionWarden"

[Setup]
AppId={{5D5CE5AA-9E6D-45F2-83B2-E01499DD3E5C}
AppName=VisionWarden
AppVersion={#AppVersion}
AppPublisher=VisionWarden — Prototipo académico
DefaultDirName={localappdata}\Programs\VisionWarden
DefaultGroupName=VisionWarden
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist\installer
OutputBaseFilename=VisionWarden-Setup-{#AppVersion}-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\VisionWarden.exe
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear acceso directo en el escritorio"; Flags: checkedonce

[Files]
Source: "{#ReleaseDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: ".tools\downloads\MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy

[Icons]
Name: "{userprograms}\VisionWarden"; Filename: "{app}\VisionWarden.exe"
Name: "{userdesktop}\VisionWarden"; Filename: "{app}\VisionWarden.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\VisionWarden.exe"; Description: "Abrir VisionWarden"; Flags: nowait postinstall skipifsilent

[Code]
function HasWebView2: Boolean;
var Version: String;
begin
  Result := (RegQueryStringValue(HKLM32, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version) or
             RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)) and
             (Version <> '') and (Version <> '0.0.0.0');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var ExitCode: Integer;
begin
  Result := '';
  if not HasWebView2 then begin
    ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
    if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ExitCode) then
      Result := 'No se pudo preparar Microsoft WebView2. Revisá la conexión a Internet y volvé a intentar.'
    else if not HasWebView2 then
      Result := 'Microsoft WebView2 no quedó disponible. Instalá ese componente y volvé a ejecutar el instalador.';
  end;
end;

// Operational data and Windows credentials are deliberately preserved on
// update/uninstall. Use the explicit in-app reset before uninstall to remove them.
