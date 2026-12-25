; Compile via build.py. Public binaries contain no discovery or project linking.
#ifndef Version
#error Missing product identity. Run packaging/build.py or packaging/release.py.
#endif
[Setup]
#ifdef LinkedOnly
AppId={#AppFolder}.Workspace
DefaultDirName={localappdata}\Programs\{#AppFolder}-Workspace
#else
AppId={#AppFolder}.Desktop
DefaultDirName={localappdata}\Programs\{#AppFolder}
#endif
AppName={#AppName}
AppVersion={#Version}
AppVerName={#AppName} {#Version}
VersionInfoVersion={#Version}.0
VersionInfoDescription={#AppName} · 钢琴转谱工作台
DefaultGroupName={#AppName}
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
DisableReadyPage=no
#ifdef LinkedOnly
OutputBaseFilename={#AppName}-{#Version}-本机关联版-x64
#else
OutputBaseFilename={#AppName}-{#Version}-Windows-x64
#endif
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#AppName}.exe
WizardStyle=modern dynamic
WizardSizePercent=112
Compression=lzma2/ultra64
LZMADictionarySize=131072
LZMANumBlockThreads=1
SolidCompression=yes
DiskSpanning=no
RestartApplications=no
CloseApplications=no
Uninstallable=not PortableCheck
CreateUninstallRegKey=not PortableCheck
UsePreviousAppDir=yes
UsePreviousTasks=no
UsePreviousGroup=no
UsePreviousLanguage=no
ChangesEnvironment=no

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
#ifdef LinkedOnly
WelcomeLabel1=安装{#AppName} · 本机关联版
WelcomeLabel2=此版本使用本机已有的工作区。请保留原文件夹。更换电脑时请使用独立安装包。
#else
WelcomeLabel1=欢迎安装{#AppName}
WelcomeLabel2=从钢琴录音、视频、MIDI、PDF 或 MusicXML 制作可编辑的乐谱。%n%n模型和制谱工具随程序安装。首次使用默认在本机处理，导入 B 站视频链接和调用云端接口需要联网。%n%n内含仅限非商业研究的模型。请只处理有权使用的素材。建议预留 4 GB 空间，系统临时目录至少留出 1 GB。支持的 NTFS 磁盘会自动压缩程序文件。
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式"; Check: not PortableCheck

[Files]
#ifdef LinkedOnly
Source: "{#Launcher}"; DestDir: "{app}"; Flags: ignoreversion
#else
#include PackList
#endif

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Check: not PortableCheck
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Tasks: desktopicon; Check: not PortableCheck

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "启动{#AppName}"; Flags: nowait postinstall skipifsilent

#ifdef LinkedOnly
[UninstallDelete]
Type: files; Name: "{app}\library.path"
#endif

[Code]
#ifndef LinkedOnly
procedure CompactProgramFiles;
var
  ListName, Line, Name, Pending, Progress, Saved: String;
  Files: TArrayOfString;
  I, Mark, ExitCode: Integer;
begin
  if ExpandConstant('{param:COMPACT|1}') = '0' then exit;
  Saved := WizardForm.StatusLabel.Caption;
  try
    ExtractTemporaryFile('compact-files.txt');
    ListName := ExpandConstant('{tmp}\compact-files.txt');
    if not LoadStringsFromFile(ListName, Files) then exit;
    Pending := '';
    { No recursive search. Batch only paths from the verified installer. }
    for I := 0 to GetArrayLength(Files)-1 do
    begin
      Line := Files[I];
      Mark := Pos(#9, Line);
      if Mark < 2 then exit;
      Progress := Copy(Line, 1, Mark-1);
      Name := Copy(Line, Mark+1, Length(Line));
      if (Name = '') or (Copy(Name, 1, 1) = '\') or (Pos('..\', Name) <> 0) or
         (Pos('/', Name) <> 0) or (Pos(':', Name) <> 0) or (Pos('"', Name) <> 0) or
         (Pos('?', Name) <> 0) or (Pos('*', Name) <> 0) then exit;
      Name := ExpandConstant('{app}\') + Name;
      Pending := Pending + ' "' + Name + '"';
      if (Length(Pending) >= 6400) or (I = GetArrayLength(Files)-1) then
      begin
        WizardForm.StatusLabel.Caption := '正在节省磁盘空间… ' + Progress + '%';
        if not Exec(ExpandConstant('{sys}\compact.exe'), '/C /I /Q /EXE:LZX' + Pending,
                    ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
        begin
          Log('Optional disk compression utility unavailable.');
          exit;
        end;
        if ExitCode <> 0 then Log('Skipped optional compression for one or more files.');
        Pending := '';
      end;
    end;
    Log('Processed optional disk compression plan.');
  finally
    WizardForm.StatusLabel.Caption := Saved;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    try
      CompactProgramFiles;
    except
      Log('Skipped optional disk compression.');
    end;
  end;
end;

procedure RestoreModel(Name, Digest: String; LengthBytes: Integer);
var
  Script, Target, Params, Saved: String;
  ExitCode: Integer;
begin
  Target := ExpandConstant('{tmp}\') + Name;
  Saved := WizardForm.StatusLabel.Caption;
  WizardForm.StatusLabel.Caption := '正在还原并校验离线模型…';
  try
    Script := ExpandConstant('{tmp}\restore_model.py');
    if not FileExists(Script) then ExtractTemporaryFile('restore_model.py');
    Params := '-I -S -B -X utf8 "' + Script + '" "' + Target + '" ' + IntToStr(LengthBytes) + ' ' + Digest;
    if not Exec(ExpandConstant('{app}\runtime\python.exe'), Params, ExpandConstant('{app}\runtime'),
                SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
      Log('Model restore failed with status ' + IntToStr(ExitCode))
    else
      Log('Restored offline model ' + Name);
    { The following external entry checks the expected SHA-256 while copying.
      A script error must never turn the packed bytes into an installed model. }
  finally
    WizardForm.StatusLabel.Caption := Saved;
  end;
end;

procedure ClearModel(Name: String);
begin
  DeleteFile(ExpandConstant('{tmp}\') + Name);
end;
#endif

function PortableCheck: Boolean;
begin
  Result := ExpandConstant('{param:PORTABLE|0}') = '1';
end;

#ifdef LinkedOnly
function LibraryRoot: String;
begin
  Result := ExtractFileDir(RemoveBackslashUnlessRoot(ExpandConstant('{src}')));
end;
#endif

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\packaging\build.py')) or
    DirExists(ExpandConstant('{app}\.venv')) or DirExists(ExpandConstant('{app}\output')) or
    DirExists(ExpandConstant('{app}\preferences')) or
    FileExists(ExpandConstant('{app}\config\responses.json')) then
  begin
    Result := '请选择独立安装目录，避免与项目或曲库混放。';
    exit;
  end;
#ifndef LinkedOnly
  if FileExists(ExpandConstant('{app}\library.path')) then
  begin
    Result := '这里已有本机关联版，请选择独立安装目录。';
    exit;
  end;
#endif
#ifdef LinkedOnly
  if not (FileExists(LibraryRoot + '\{#AppName}.exe') and
      FileExists(LibraryRoot + '\.venv\Scripts\pythonw.exe') and
      FileExists(LibraryRoot + '\app\gui.py') and
      FileExists(LibraryRoot + '\app\worker.py') and
      FileExists(LibraryRoot + '\config\components.json')) then
    Result := '无法关联已有工作区，请在工作区的安装包目录中运行。'
  else if DirExists(ExpandConstant('{app}\runtime')) or FileExists(ExpandConstant('{app}\app\gui.py')) then
    Result := '这里已有独立版，请另选安装位置。';
#endif
end;

#ifdef LinkedOnly
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    if not SaveStringToFile(ExpandConstant('{app}\library.path'), UTF8Encode(LibraryRoot), False) then
      RaiseException('无法保存工作区位置，请检查目录写入权限。');
end;
#endif
