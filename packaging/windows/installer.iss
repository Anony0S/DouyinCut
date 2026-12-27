; DouyinCut Windows Installer Script for Inno Setup 6
; Generates a current-user offline installer that preserves work data on uninstall

#define AppName "DouyinCut"
#ifndef AppVersion
  #error AppVersion must be supplied by the build script from .trellis/spec/project/index.md
#endif
#define AppPublisher "DouyinCut"
#define AppURL "https://github.com/Anony0S/DouyinCut"
#define AppExeName "douyincut.exe"
#define RuntimeDirName "DouyinCutRuntime"

[Setup]
AppId={{8F3E7A2B-4C9D-4E6A-9B1F-2D5C8A7E6F3B}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
; Current user install - no admin required
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\desktop\src-tauri\target\release\installer
OutputBaseFilename=DouyinCut-{#AppVersion}-setup
SetupIconFile=..\..\desktop\src-tauri\icons\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Updates use the app's own graceful shutdown, never Restart Manager termination.
CloseApplications=no
RestartApplications=no
; Preserve work data on uninstall
UninstallFilesDir={app}\uninst

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
#ifdef UpdatePrefix
Source: "{#UpdatePrefix}.json"; DestDir: "{app}"; DestName: "installed.json"; Flags: ignoreversion
Source: "{#UpdatePrefix}.json.sig"; DestDir: "{app}"; DestName: "installed.json.sig"; Flags: ignoreversion
#endif
; Main executable
Source: "..\..\desktop\src-tauri\target\release\{#AppExeName}"; DestDir: "{app}"; Flags: ignoreversion
; Frozen runtime
Source: "..\..\desktop\src-tauri\runtime\{#RuntimeDirName}\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
; Media tools (FFmpeg)
Source: "..\..\desktop\src-tauri\runtime\media\*"; DestDir: "{app}\media"; Flags: ignoreversion recursesubdirs createallsubdirs
; Frontend assets
Source: "..\..\desktop\dist\*"; DestDir: "{app}\frontend"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; AppUserModelID: "com.douyincut.desktop"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent; Check: CanLaunchInstalledApp

[Code]
#include "update.iss"

var
  InstallVerified: Boolean;
  InstallProblem: String;
#ifdef UpdatePrefix
  SavedInventory: Boolean;
#endif

function CanLaunchInstalledApp(): Boolean;
begin
  Result := InstallVerified;
end;

function GetCustomSetupExitCode(): Integer;
begin
  if InstallVerified then Result := 0 else Result := 1;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and (InstallProblem <> '') then
  begin
    WizardForm.FinishedHeadingLabel.Caption := '安装异常，已阻止启动';
    WizardForm.FinishedLabel.Caption := InstallProblem;
  end;
end;

// Ordinary [Run] entries run before ssPostInstall. Keep automatic launch here,
// and expose the interactive postinstall checkbox only after the same check.
procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
#ifdef UpdatePrefix
  Args: String;
#endif
begin
  if CurStep <> ssPostInstall then Exit;
#ifdef UpdatePrefix
  Args := '--finish-install "' + ExpandConstant('{app}') + '\."';
  if SavedInventory then Args := Args + ' --retire-obsolete';
  if not Exec(ExpandConstant('{tmp}\{#AppExeName}'), Args, ExpandConstant('{tmp}'),
      SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    InstallProblem := '无法启动安装复核助手。'
  else if ExitCode = 20 then
    SuppressibleMsgBox('新版程序已通过校验，但旧文件清理未完成。请保留已修改的文件，检查安装目录中的文件占用和权限。', mbInformation, MB_OK, IDOK)
  else if ExitCode <> 0 then
    InstallProblem := '新版本文件未通过安装复核，助手退出码 ' + IntToStr(ExitCode) + '。';
  if InstallProblem <> '' then
  begin
    InstallProblem := InstallProblem + '已阻止启动。请勿运行此目录中的程序。请保留工作数据，重新下载官方签名完整包，在空目录重新安装。';
    Log(InstallProblem);
    SuppressibleMsgBox(InstallProblem, mbError, MB_OK, IDOK);
    Exit;
  end;
#endif
  InstallVerified := True;
  if WizardSilent and IsAppUpdate then
    if not Exec(ExpandConstant('{app}\{#AppExeName}'), '', ExpandConstant('{app}'),
        SW_SHOWNORMAL, ewNoWait, ExitCode) then
      SuppressibleMsgBox('安装已完成，但自动启动失败。请手动启动应用。', mbError, MB_OK, IDOK);
end;

function InitializeSetup(): Boolean;
begin
  Result := WaitForUpdateExit();
  if not Result then
    Exit;

  // Check if the application is running
  if CheckForMutexes('Local\DouyinCut-InstallerGuard') then
  begin
    Result := False;
    MsgBox('DouyinCut 正在运行。请先完全退出，再重新运行安装程序。', mbError, MB_OK);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
#ifdef UpdatePrefix
var
  CheckExitCode: Integer;
#endif
begin
  Result := '';
  if CheckForMutexes('Local\DouyinCut-InstallerGuard') then
    Result := 'DouyinCut 正在运行。请完全退出后重试安装。';
  if Result <> '' then Exit;
#ifdef UpdatePrefix
  SavedInventory := False;
  // Run the incoming verifier before [Files] for both interactive and /SILENT installs.
  ExtractTemporaryFile('installed.json');
  ExtractTemporaryFile('installed.json.sig');
  ExtractTemporaryFile('{#AppExeName}');
  if not Exec(ExpandConstant('{tmp}\{#AppExeName}'),
      '--check-install-target "' + ExpandConstant('{app}') + '\."',
      ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, CheckExitCode)
    or (CheckExitCode <> 0) then
    Result := '安装目录检查失败。请先保全冲突文件或选择新的安装目录。';
  if Result <> '' then Exit;
  if FileExists(ExpandConstant('{app}\installed.json')) then
  begin
    SavedInventory := ForceDirectories(ExpandConstant('{tmp}\previous'))
      and FileCopy(ExpandConstant('{app}\installed.json'), ExpandConstant('{tmp}\previous\installed.json'), False)
      and FileCopy(ExpandConstant('{app}\installed.json.sig'), ExpandConstant('{tmp}\previous\installed.json.sig'), False);
    if not SavedInventory then
      Result := '无法保留旧签名清单，已停止安装。';
  end;
#else
  if FileExists(ExpandConstant('{app}\installed.json')) then
    Result := '此目录已安装签名版本，请使用签名完整包。';
#endif
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;

  // Check if the application is running during uninstall
  if CheckForMutexes('Local\DouyinCut-InstallerGuard') then
  begin
    Result := False;
    MsgBox('DouyinCut 正在运行。请先完全退出，再重新运行卸载程序。', mbError, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  WorkDirConfigPath: String;
  WorkDir: String;
  ResultCode: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    // Remove current-user autostart and notification protocol registrations
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'DouyinCut');
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\Classes\AppUserModelId\com.douyincut.desktop');
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\Classes\douyincut');

    // Preserve work directory data, settings, and credentials
    // Work directory location is stored in user config, not in app directory
    // So uninstalling the app does NOT delete user data

    if MsgBox('是否保留所有项目数据、录制文件和设置？' + #13#10 +
              '选择"是"将保留工作目录数据（推荐）。' + #13#10 +
              '选择"否"将仅删除程序文件，工作数据仍需手动删除。',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON1) = IDYES then
    begin
      // User chose to keep data - do nothing
      MsgBox('程序文件已删除。' + #13#10 +
             '您的项目数据、录制文件和设置已保留。',
             mbInformation, MB_OK);
    end
    else
    begin
      // User wants guidance on manual deletion
      MsgBox('程序文件已删除。' + #13#10 +
             '如需删除工作数据，请打开工作目录并手动删除。' + #13#10 +
             '工作目录位置保存在：' + #13#10 +
             ExpandConstant('{localappdata}\DouyinCut\config\workspace.json'),
             mbInformation, MB_OK);
    end;
  end;
end;
