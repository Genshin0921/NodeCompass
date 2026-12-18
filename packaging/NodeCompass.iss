#ifndef PayloadDir
  #error Pass the directory containing the verified NodeCompass preview as /DPayloadDir=...
#endif

[Setup]
AppId={{6DDD4790-6A92-4BA2-B13D-5CFF231343FA}
AppName=节点罗盘
AppVersion=0.3.30
VersionInfoVersion=0.3.30.2
VersionInfoDescription=节点罗盘安装程序
DefaultDirName={localappdata}\Programs\NodeCompass
DefaultGroupName=节点罗盘
DisableProgramGroupPage=yes
DisableDirPage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
UninstallDisplayName=节点罗盘
UninstallDisplayIcon={app}\NodeCompass.exe
SetupIconFile=..\src\proxy_manager\assets\app.ico
OutputBaseFilename=NodeCompass-0.3.30-r3-Setup-win-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no
WizardImageFile={#PayloadDir}\wizard.bmp
WizardSmallImageFile={#PayloadDir}\header.bmp
WizardImageStretch=yes
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=no
UsePreviousTasks=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
WelcomeLabel1=欢迎安装节点罗盘
WelcomeLabel2=节点罗盘 0.3.30%n%n在一个工作区管理 ISP 代理、3X-UI、VPS 和虚拟卡。%n%n选择“下一步”检查安装位置和启动选项。
FinishedHeadingLabel=节点罗盘已安装
FinishedLabel=你可以从开始菜单打开节点罗盘，或选择下方的启动选项。

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: unchecked
Name: "autostart"; Description: "开机自启动（登录 Windows 后启动）"; GroupDescription: "启动选项："; Flags: unchecked

[Files]
Source: "{#PayloadDir}\NodeCompass.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\IP2Location-Python-LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\节点罗盘"; Filename: "{app}\NodeCompass.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\节点罗盘"; Filename: "{app}\NodeCompass.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\NodeCompass.exe"; Description: "启动节点罗盘"; WorkingDir: "{app}"; Flags: postinstall nowait skipifsilent unchecked

[Code]
const
  StartupKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  StartupValue = 'ProxyManager';
  ProcessQueryAndWait = $101000;
  WmClose = $0010;
  SendAbortIfHung = $0002;
  UpgradeExitMessageName = 'NodeCompass.ExitForUpgrade.v1';

function FindWindowEx(Parent, Previous: HWND; ClassName: DWORD_PTR; Title: String): HWND;
  external 'FindWindowExW@user32.dll stdcall';
function GetWindowThreadProcessId(Window: HWND; var ProcessId: Cardinal): Cardinal;
  external 'GetWindowThreadProcessId@user32.dll stdcall';
function OpenProcess(Access: Cardinal; InheritHandle: Boolean; ProcessId: Cardinal): Cardinal;
  external 'OpenProcess@kernel32.dll stdcall';
function QueryFullProcessImageName(Process: Cardinal; Flags: Cardinal; Buffer: String;
  var Size: Cardinal): Boolean;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';
function RegisterWindowMessage(Name: String): Cardinal;
  external 'RegisterWindowMessageW@user32.dll stdcall';
function SendWindowMessage(Window: HWND; Message: Cardinal; WParam, LParam: DWORD_PTR;
  Flags, Timeout: Cardinal; var Reply: DWORD_PTR): DWORD_PTR;
  external 'SendMessageTimeoutW@user32.dll stdcall';
function PostWindowMessage(Window: HWND; Message: Cardinal; WParam, LParam: DWORD_PTR): Boolean;
  external 'PostMessageW@user32.dll stdcall';
function WaitForSingleObject(Handle: Cardinal; Milliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: Cardinal): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function OpenExistingFile(Name: String; Access, Share: Cardinal; Security: DWORD_PTR;
  Disposition, Attributes: Cardinal; Template: DWORD_PTR): THandle;
  external 'CreateFileW@kernel32.dll stdcall';

{ The one-file launcher can outlive its GUI. Probe the existing image without writing. }
function ImageReleased(const Target: String): Boolean;
var
  FileHandle: THandle;
begin
  Result := True;
  if not FileExists(Target) then Exit;
  FileHandle := OpenExistingFile(Target, $40000000, 7, 0, 3, 0, 0);
  if FileHandle <> $FFFFFFFF then
    CloseHandle(FileHandle)
  else
    Result := False;
end;

function CloseInstalledNodeCompass(var Declined: Boolean): Boolean;
var
  Window: HWND;
  ProcessId, CurrentPid, Size, ExitMessage: Cardinal;
  Reply: DWORD_PTR;
  Process: Cardinal;
  ImagePath, Target: String;
  Approved: Boolean;
  Attempt: Integer;
  Progress: TOutputProgressWizardPage;
begin
  Result := True;
  Declined := False;
  Approved := WizardSilent;
  Target := ExpandConstant('{app}\NodeCompass.exe');
  ExitMessage := RegisterWindowMessage(UpgradeExitMessageName);
  Window := FindWindowEx(0, 0, 0, '节点罗盘');
  while Window <> 0 do
  begin
    if GetWindowThreadProcessId(Window, ProcessId) <> 0 then
    begin
      Process := OpenProcess(ProcessQueryAndWait, False, ProcessId);
      if Process <> 0 then
      try
        Size := 32768;
        SetLength(ImagePath, Size);
        if QueryFullProcessImageName(Process, 0, ImagePath, Size) then
        begin
          SetLength(ImagePath, Size);
          if (CompareText(ImagePath, Target) = 0) and
             (GetWindowThreadProcessId(Window, CurrentPid) <> 0) and (CurrentPid = ProcessId) then
          begin
            if not Approved then
            begin
              Approved := TaskDialogMsgBox('节点罗盘正在运行',
                '更新前需要退出节点罗盘。请先保存未提交的内容。' + #13#10 + Target,
                mbConfirmation, MB_YESNO, ['关闭软件并继续安装', '暂不安装，保持软件运行'], IDNO) = IDYES;
              if not Approved then
              begin
                Declined := True;
                Result := False;
                Exit;
              end;
              { User may have closed the window while the prompt was open. }
              if (WaitForSingleObject(Process, 0) = 0) or
                 (GetWindowThreadProcessId(Window, CurrentPid) = 0) or (CurrentPid <> ProcessId) then
              begin
                Window := FindWindowEx(0, 0, 0, '节点罗盘');
                Continue;
              end;
            end;
            Log('Requesting clean shutdown of the installed NodeCompass.');
            Result := False;
            Progress := CreateOutputProgressPage('正在关闭节点罗盘', '等待当前操作完成后将自动继续安装。');
            Progress.Show;
            try
              for Attempt := 1 to 150 do
              begin
                Progress.SetProgress(Attempt, 150);
                if WaitForSingleObject(Process, 0) = 0 then
                begin
                  Result := True;
                  Break;
                end;
                { A pending background job can defer an acknowledged exit.
                  Repeat only for this original process and window. }
                if ((Attempt = 1) or (Attempt = 16) or (Attempt = 51) or (Attempt = 101)) and
                   (GetWindowThreadProcessId(Window, CurrentPid) <> 0) and (CurrentPid = ProcessId) then
                begin
                  Reply := 0;
                  if (ExitMessage <> 0) and
                     (SendWindowMessage(Window, ExitMessage, 0, 0, SendAbortIfHung, 1500, Reply) <> 0) and
                     (Reply = 1) then
                    Log('NodeCompass acknowledged the shutdown request.')
                  else if (Attempt = 101) and
                          (GetWindowThreadProcessId(Window, CurrentPid) <> 0) and (CurrentPid = ProcessId) then
                    PostWindowMessage(Window, WmClose, 0, 0)
                  else
                    Log('Waiting for confirmation from NodeCompass.');
                end;
                if WaitForSingleObject(Process, 250) = 0 then
                begin
                  Result := True;
                  Break;
                end;
              end;
            finally
              Progress.Hide;
            end;
            if not Result then
              Log('NodeCompass did not exit before the installation timeout.');
            { Restart from the first window because the previous HWND may have been destroyed. }
            if Result then
              Window := FindWindowEx(0, 0, 0, '节点罗盘');
            if not Result then
              Exit;
            Continue;
          end;
        end;
      finally
        CloseHandle(Process);
      end;
    end;
    Window := FindWindowEx(0, Window, 0, '节点罗盘');
  end;
end;

function QuotePath(const Path: String): String;
begin
  { Match desktop_startup.py; these are absolute file/directory paths, not shell fragments. }
  if (Pos(' ', Path) > 0) or (Pos(#9, Path) > 0) then
    Result := '"' + Path + '"'
  else
    Result := Path;
end;

function StartupCommand(): String;
begin
  Result := QuotePath(ExpandConstant('{app}\NodeCompass.exe')) + ' --data-dir ' +
    QuotePath(ExpandConstant('{localappdata}\ProxyManager'));
end;

procedure RemoveOwnStartup();
var
  Existing: String;
begin
  { Do not remove startup entries pointing to a portable copy or a different profile. }
  if RegQueryStringValue(HKCU, StartupKey, StartupValue, Existing) and
     (CompareText(Existing, StartupCommand()) = 0) then
    if not RegDeleteValue(HKCU, StartupKey, StartupValue) then
      Log('Could not remove this installation''s startup entry.');
end;

function ReadyForUpgrade(): Boolean;
var
  Declined: Boolean;
  Reason: String;
  Attempt: Integer;
begin
  repeat
    Result := CloseInstalledNodeCompass(Declined);
    if Declined then Exit;
    Reason := '节点罗盘仍在运行。请等待当前任务结束，再点击重试。';
    if Result then
    begin
      for Attempt := 1 to 50 do
      begin
        if ImageReleased(ExpandConstant('{app}\NodeCompass.exe')) then Exit;
        Sleep(100);
      end;
      Result := False;
      Reason := '安装目录中的程序文件仍被占用或无法写入，请检查目录权限后重试。';
    end;
    if WizardSilent then Exit;
  until TaskDialogMsgBox('暂时无法更新节点罗盘',
    Reason,
    mbInformation, MB_YESNO, ['重试', '返回安装向导'], IDYES) <> IDYES;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpReady) and not WizardSilent then
    Result := ReadyForUpgrade();
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if WizardIsTaskSelected('autostart') and (Length(StartupCommand()) > 260) then
  begin
    Result := '安装路径太长，无法设置开机自启动。请选择较短的安装路径，或取消勾选开机自启动。';
    Exit;
  end;
  if not ReadyForUpgrade() then
    Result := '节点罗盘尚未退出。请等待当前操作完成，或从系统托盘选择「退出软件」，然后重试安装。';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if WizardIsTaskSelected('autostart') then
    begin
      if not RegWriteStringValue(HKCU, StartupKey, StartupValue, StartupCommand()) then
        SuppressibleMsgBox('程序已安装，但未能设置开机自启动。稍后可在系统设置中重试。',
          mbError, MB_OK, IDOK);
    end
    else
      RemoveOwnStartup();
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    RemoveOwnStartup();
end;

procedure InitializeWizard;
begin
  WizardForm.Color := $FFF7F0;
  WizardForm.MainPanel.Color := clWhite;
  WizardForm.WelcomeLabel1.Font.Color := $77390F;
  WizardForm.WelcomeLabel2.Font.Color := $775436;
  WizardForm.FinishedHeadingLabel.Font.Color := $77390F;
  WizardForm.PageNameLabel.Font.Color := $CB5E08;
  WizardForm.PageDescriptionLabel.Font.Color := $775436;
end;
