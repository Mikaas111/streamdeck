; Windows-installatieprogramma voor de StreamDeck-app (Inno Setup 6).
; Gebouwd door .github/workflows/release.yml, na bouw_app.py --alleen-bouwen:
;     iscc /DAppVersie=<n> installer\streamdeck.iss   ->  StreamDeck-Setup.exe
;
; Installeert per gebruiker (geen beheerdersrechten nodig) op dezelfde plek
; als bouw_app.py en de update-knop: %LOCALAPPDATA%\Programs\StreamDeck.

#ifndef AppVersie
  #define AppVersie "0"
#endif

[Setup]
AppId={{6F0D3C1B-5E2A-4B7C-9D41-2A8E7C3F5B10}
AppName=StreamDeck
AppVersion={#AppVersie}
AppVerName=StreamDeck {#AppVersie}
AppPublisher=StreamDeck
DefaultDirName={localappdata}\Programs\StreamDeck
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=..
OutputBaseFilename=StreamDeck-Setup
SetupIconFile=..\app\pictogram\streamdeck.ico
UninstallDisplayIcon={app}\StreamDeck.exe
UninstallDisplayName=StreamDeck
; Het verwijderprogramma staat buiten de app-map: de update-knop vervangt die
; map in zijn geheel.
UninstallFilesDir={localappdata}\StreamDeck-verwijderen
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes

[Languages]
Name: "nl"; MessagesFile: "compiler:Languages\Dutch.isl"

[InstallDelete]
; Oude bibliotheken van een vorige versie niet laten staan.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\bouw\dist\StreamDeck\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Run]
; Startmenu en starten bij inloggen: dat regelt de app zelf (net als bouw_app.py).
Filename: "{app}\StreamDeck.exe"; Parameters: "--installeer"; Flags: runhidden waituntilterminated
Filename: "{app}\StreamDeck.exe"; Description: "StreamDeck nu starten"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\StreamDeck.exe"; Parameters: "--deinstalleer"; Flags: runhidden waituntilterminated; RunOnceId: "Deinstalleer"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  { Een draaiende app eerst netjes laten afsluiten: hij laat dan ook de
    streamdeck los en de bestanden kunnen vervangen worden. }
  if FileExists(ExpandConstant('{app}\StreamDeck.exe')) then
    Exec(ExpandConstant('{app}\StreamDeck.exe'), '--stop', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
