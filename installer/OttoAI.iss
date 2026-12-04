﻿; 说的道理 OttoAI — Windows 安装包（Inno Setup 6.3+）
; 按当前用户安装到 %LOCALAPPDATA%\Programs\OttoAI，不需要管理员权限。
; 用户数据在 %APPDATA%\ShuoDeDaoLi，安装、升级、卸载都不会碰它。
; 本文件以 UTF-8 BOM 保存（Inno Setup 依靠 BOM 识别中文）。
;
; 构建：ISCC.exe /DAppVersion=0.8.0 /DSourceDir=..\dist\ShuoDeDaoLi /DOutputDir=..\release installer\OttoAI.iss
; 签名：再加 /DSign "/Ssigntool=signtool.exe sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /f cert.pfx /p *** $f"
;
; 程序内升级会这样调用：OttoAI-x.y.z-windows-x64-setup.exe /SILENT /SUPPRESSMSGBOXES /NORESTART /WAITPID=<旧进程>
; 安装程序先等旧进程退出，覆盖文件后自动启动新版（--updated）。

#ifndef AppVersion
  #error "需要 /DAppVersion=x.y.z"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\ShuoDeDaoLi"
#endif
#ifndef OutputDir
  #define OutputDir "..\release"
#endif

#define AppName "说的道理 OttoAI"
#define AppExe "ShuoDeDaoLi.exe"
#define RunningMutex "ShuoDeDaoLi-Running"

[Setup]
AppId={{5B7E0C2A-6F3D-4C1B-9A8E-0D7A3F1E2B64}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=OttoAI contributors
AppPublisherURL=https://github.com/TeaFishMeow/OttoAI
AppSupportURL=https://github.com/TeaFishMeow/OttoAI/issues
AppUpdatesURL=https://github.com/TeaFishMeow/OttoAI/releases
DefaultDirName={localappdata}\Programs\OttoAI
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename=OttoAI-{#AppVersion}-windows-x64-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
#ifdef Sign
SignTool=signtool
SignedUninstaller=yes
#endif

[Languages]
; 简体中文语言文件不是 Inno Setup 的官方语言：装了就用（放进 Inno 的 Languages 目录即可），没有就退回英文界面
#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; 手动安装：完成页上的"启动"勾选框
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; 程序内升级（静默）：装完直接启动新版
Filename: "{app}\{#AppExe}"; Parameters: "--updated"; Flags: nowait skipifnotsilent; Check: ShouldLaunch

[Code]
// 发布自检静默安装时传 /NOLAUNCH=1：装完不启动常驻程序
function ShouldLaunch(): Boolean;
begin
  Result := ExpandConstant('{param:NOLAUNCH|0}') = '0';
end;

function OpenProcess(dwDesiredAccess: Cardinal; bInheritHandle: BOOL; dwProcessId: Cardinal): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

const
  SYNCHRONIZE = $00100000;

// 程序内升级传 /WAITPID=<旧进程>：先等它保存完数据、退出，再覆盖文件
function WaitForOldProcess(): Boolean;
var
  Pid: Integer;
  H: THandle;
begin
  Result := True;
  Pid := StrToIntDef(ExpandConstant('{param:WAITPID|0}'), 0);
  if Pid <= 0 then
    Exit;
  H := OpenProcess(SYNCHRONIZE, False, Pid);
  if H <> 0 then
  begin
    Result := WaitForSingleObject(H, 90000) = 0;
    CloseHandle(H);
  end;
end;

function InitializeSetup(): Boolean;
var
  Tries: Integer;
begin
  Result := True;
  if not WaitForOldProcess() then
  begin
    Result := False;
    Exit;
  end;
  Tries := 0;
  while CheckForMutexes('{#RunningMutex}') do
  begin
    if WizardSilent() then
    begin
      Tries := Tries + 1;
      if Tries > 60 then
      begin
        Log('ShuoDeDaoLi is still running; setup aborted.');
        Result := False;
        Exit;
      end;
      Sleep(500);
    end
    else if MsgBox('说的道理正在运行。请从托盘图标退出它，然后点「确定」继续；点「取消」放弃安装。',
                   mbInformation, MB_OKCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  while CheckForMutexes('{#RunningMutex}') do
    if UninstallSilent() then
    begin
      Result := False;
      Exit;
    end
    else if MsgBox('说的道理正在运行。请从托盘图标退出它，然后点「确定」继续卸载。',
                   mbInformation, MB_OKCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  V: String;
begin
  // 开机自启项指向本安装目录时一并删除；用户数据（%APPDATA%\ShuoDeDaoLi）保留
  if CurUninstallStep = usUninstall then
    if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ShuoDeDaoLi', V) then
      if Pos(Lowercase(ExpandConstant('{app}')), Lowercase(V)) > 0 then
        RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ShuoDeDaoLi');
end;
