#ifndef Stage
  #error Specify the staged onedir folder with /DStage=...
#endif
#ifndef AppVersion
  #error Specify /DAppVersion=...
#endif
#define Repo "https://github.com/xiaoguotang-hub/daybook-notice-assistant"

[Setup]
AppId=Daybook.NoticeAssistant.Desktop
AppName=DAYBOOK
AppVersion={#AppVersion}
AppVerName=DAYBOOK {#AppVersion}
AppPublisher=xiaoguotang-hub
AppPublisherURL={#Repo}
AppSupportURL={#Repo}/issues
AppUpdatesURL={#Repo}/releases/latest
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\Programs\DAYBOOK
DefaultGroupName=DAYBOOK
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=Daybook-Setup-{#AppVersion}-x64
SetupIconFile=..\notice_app\web\assets\daybook.ico
UninstallDisplayIcon={app}\Daybook.exe
WizardStyle=modern
WizardSmallImageFile=..\notice_app\web\assets\daybook.png
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=no
DisableFinishedPage=yes
DisableStartupPrompt=yes
RestartApplications=no
Compression=lzma2/normal
SolidCompression=yes
UninstallDisplayName=DAYBOOK 通知助手

[LangOptions]
LanguageName=简体中文
LanguageID=$0804
DialogFontName=Microsoft YaHei UI
DialogFontSize=10

[Messages]
SetupAppTitle=安装 DAYBOOK
SetupWindowTitle=安装 %1
WizardReady=DAYBOOK · 通知助手
ReadyLabel1=整理群聊通知，安排今天的待办与日程。
ReadyLabel2a=点击「安装」后将为当前用户安装、创建桌面和开始菜单快捷方式，并启动 DAYBOOK。升级前请先退出旧版。
ReadyLabel2b=点击「安装」后将为当前用户安装、创建桌面和开始菜单快捷方式，并启动 DAYBOOK。升级前请先退出旧版。
ReadyMemoDir=安装目录
ButtonInstall=安装(&I)
ButtonBack=返回(&B)
ButtonNext=下一步(&N)
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonNo=否(&N)
ButtonOK=确定
ButtonFinish=完成
WizardPreparing=准备安装
PreparingDesc=正在准备安装 DAYBOOK。
WizardInstalling=正在安装 DAYBOOK
InstallingLabel=安装完成后将自动打开 DAYBOOK。
StatusCreateDirs=创建安装目录…
StatusExtractFiles=安装程序文件…
StatusCreateIcons=创建快捷方式…
StatusCreateRegistryEntries=注册应用…
StatusSavingUninstall=保存卸载信息…
StatusRunProgram=启动 DAYBOOK…
StatusRollback=正在撤销更改…
ExitSetupTitle=退出安装
ExitSetupMessage=安装尚未完成，确定退出吗？
UninstallAppTitle=卸载 DAYBOOK
UninstallAppFullTitle=卸载 %1
ConfirmUninstall=确定卸载 %1 吗？%n本机任务、个人档案和密钥等个人数据将保留。
UninstallStatusLabel=正在卸载 %1…
UninstalledAll=%1 已卸载。
UninstalledMost=%1 已卸载。部分文件保留在安装目录。

[Files]
Source: "{#Stage}\Daybook.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Stage}\.env.example"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\profile.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\FIRST_USE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\RELEASE_NOTES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\DAYBOOK"; Filename: "{app}\Daybook.exe"; WorkingDir: "{app}"; AppUserModelID: "Daybook.NoticeAssistant.Desktop"
Name: "{userdesktop}\DAYBOOK"; Filename: "{app}\Daybook.exe"; WorkingDir: "{app}"; AppUserModelID: "Daybook.NoticeAssistant.Desktop"

[Run]
Filename: "{app}\Daybook.exe"; WorkingDir: "{app}"; Flags: nowait skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Scheduler, Root, Task, Actions, Action: Variant;
begin
  if CurUninstallStep <> usUninstall then Exit;
  { A separate portable or source installation may own the user's logon task. }
  try
    Scheduler := CreateOleObject('Schedule.Service');
    Scheduler.Connect();
    Root := Scheduler.GetFolder('\');
    Task := Root.GetTask('NoticeAssistant');
    Actions := Task.Definition.Actions;
    if Actions.Count <> 1 then Exit;
    Action := Actions.Item(1);
    if (CompareText(Action.Path, ExpandConstant('{app}\Daybook.exe')) = 0)
       and (CompareText(Action.Arguments, 'daemon') = 0) then
      Root.DeleteTask('NoticeAssistant', 0);
  except
    Log('No matching DAYBOOK logon task was removed.');
  end;
end;
