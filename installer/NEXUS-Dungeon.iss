; Build via scripts/build_windows.py. LocalTest keeps a separate library and uninstall identity.
#ifndef PayloadDir
  #error PayloadDir must point to the bundled application
#endif
#ifndef ProductVersion
  #define ProductVersion "1.0.0"
#endif
#ifndef BuildId
  #define BuildId "untracked"
#endif
#ifdef LocalTest
  #define ProductId "4f2edc92-1bfe-4f98-ae92-824e6effa05f"
  #define ProductName "NEXUS Dungeon Local Test"
#endif
#ifndef ProductId
  #define ProductId "e43630af-8f59-46d3-a8fa-619677df51a0"
#endif
#ifndef ProductName
  #define ProductName "NEXUS Dungeon"
#endif
#define Launcher "runtime\python\pythonw.exe"

[Setup]
AppId={{{#ProductId}}
AppName={#ProductName}
AppVersion={#ProductVersion}
AppPublisher=NEXUS Dungeon
VersionInfoVersion={#ProductVersion}
VersionInfoDescription={#ProductName} Setup
VersionInfoTextVersion={#ProductVersion} ({#BuildId})
VersionInfoProductTextVersion={#BuildId}
DefaultDirName={localappdata}\Programs\{#ProductName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0.22000
ArchitecturesAllowed=x64compatible and not arm64
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=NEXUS-Dungeon-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern dark hidebevels
WizardSizePercent=125,115
WizardResizable=yes
WizardImageFile=SetupPanel.png
WizardSmallImageFile=SetupMark.png
WizardImageBackColor=$1A100E
DisableWelcomePage=no
DisableDirPage=no
SetupIconFile=Nexus.ico
UninstallDisplayIcon={app}\desktop\NEXUS-Dungeon.exe
; No automatic process termination, restart, or forced reboot.
CloseApplications=no
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Messages]
WelcomeLabel1=Welcome to NEXUS Dungeon
WelcomeLabel2=Your world. Your story. Your data.%n%nInstall the desktop app first. The launcher then checks your hardware, finds compatible local components and lets you choose what else to install.%n%nReview the recommended narrator and download size before installing models.
FinishedHeadingLabel=NEXUS Dungeon is installed
FinishedLabelNoIcons=Select Set up AI to see the recommended story model for this PC. Choose Install && optimize to download the selected components. Existing adventures are kept.
FinishedLabel=Select Set up AI to see the recommended story model for this PC. Choose Install && optimize to download the selected components. Existing adventures are kept.

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{#ProductName}"; Filename: "{app}\{#Launcher}"; Parameters: "{code:LauncherArguments}"; WorkingDir: "{app}"; IconFilename: "{app}\desktop\NEXUS-Dungeon.exe"
Name: "{userdesktop}\{#ProductName}"; Filename: "{app}\{#Launcher}"; Parameters: "{code:LauncherArguments}"; WorkingDir: "{app}"; IconFilename: "{app}\desktop\NEXUS-Dungeon.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\desktop\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing the Microsoft WebView2 Runtime..."; Check: NeedsWebView; Flags: waituntilterminated
Filename: "{app}\{#Launcher}"; Parameters: "{code:LauncherArguments} --setup-pc"; WorkingDir: "{app}"; Description: "Review recommended AI models for this PC"; Flags: postinstall nowait skipifsilent

[Code]
function NeedsWebView: Boolean;
var
  ExitCode: Integer;
begin
  Result := not Exec(ExpandConstant('{app}\desktop\NEXUS-Dungeon.exe'), '--check-runtime',
    ExpandConstant('{app}\desktop'), SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0);
end;
function DataDir: String;
begin
#ifdef FixtureDataDir
  Result := '{#FixtureDataDir}';
#else
#ifdef LocalTest
  Result := ExpandConstant('{localappdata}\NEXUSDungeon\LocalTestData');
#else
  Result := ExpandConstant('{localappdata}\NEXUSDungeon\UserData');
#endif
#endif
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo,
  MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := '01   Desktop application' + NewLine + Space + ExpandConstant('{app}') + NewLine +
    Space + 'Build {#BuildId}' + NewLine + NewLine +
    '02   Your local library' + NewLine + Space + DataDir + NewLine +
    Space + 'Adventures and compatible models are not replaced.' + NewLine + NewLine +
    '03   Downloads' + NewLine +
    Space + 'No model downloads during setup. Microsoft WebView2 is installed only if missing.';
  if MemoTasksInfo <> '' then Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

procedure SetupChoiceChanged(Sender: TObject);
begin
  if WizardForm.RunList.Checked[0] then
    WizardForm.NextButton.Caption := 'Set up AI'
  else
    WizardForm.NextButton.Caption := SetupMessage(msgButtonFinish);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  case CurPageID of
    wpFinished: if WizardForm.RunList.Items.Count > 0 then
    begin
      WizardForm.RunList.OnClickCheck := @SetupChoiceChanged;
      SetupChoiceChanged(nil);
    end;
    wpSelectDir: WizardForm.PageNameLabel.Caption := '01  /  Installation location';
    wpSelectTasks: WizardForm.PageNameLabel.Caption := '02  /  Shortcuts';
    wpReady: WizardForm.PageNameLabel.Caption := '03  /  Review your installation';
    wpInstalling: WizardForm.PageNameLabel.Caption := '04  /  Installing NEXUS Dungeon';
  end;
end;

function LauncherArguments(Param: String): String;
begin
  Result := '-E -s -B "' + ExpandConstant('{app}\scripts\installed_nexus.py') +
    '" --data-dir "' + DataDir + '"';
end;

function StopNexus: String;
var
  ExitCode: Integer;
  Arguments: String;
begin
  Result := '';
  Arguments := LauncherArguments('') + ' --stop';
  // Versions before the open-source release installed only installed_nexus.pyc.
  if not FileExists(ExpandConstant('{app}\scripts\installed_nexus.py')) then
    StringChangeEx(Arguments, 'installed_nexus.py"', 'installed_nexus.pyc"', True);
  if not Exec(ExpandConstant('{app}\{#Launcher}'), Arguments,
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    Result := 'Could not request a clean shutdown: ' + SysErrorMessage(ExitCode)
  else if ExitCode <> 0 then
    Result := 'NEXUS Dungeon did not confirm a clean shutdown (exit ' + IntToStr(ExitCode) + ').';
  if Result <> '' then
    Result := Result + #13#10 + 'Close NEXUS Dungeon normally before trying again.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  OldDir: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#ProductId}}_is1',
    'InstallLocation', OldDir) then
  begin
    if CompareText(RemoveBackslashUnlessRoot(OldDir), ExpandConstant('{app}')) <> 0 then
      Result := 'Uninstall the previous NEXUS Dungeon before changing the installation folder. Your data will be kept.'
    else
      Result := StopNexus;
  end;
end;

function InitializeUninstall: Boolean;
var
  ErrorMessage: String;
begin
  ErrorMessage := StopNexus;
  Result := ErrorMessage = '';
  if not Result then
  begin
    Log(ErrorMessage);
    SuppressibleMsgBox(ErrorMessage, mbError, MB_OK, IDOK);
  end;
end;
