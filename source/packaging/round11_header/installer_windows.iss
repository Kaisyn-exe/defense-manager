; 第十轮补修（ROUND-10-REVIEW-FIX）答辩助手 Windows x64 当前用户免管理员离线测试安装脚本（Inno Setup 6）
;
; 严格满足 docs/ROUND-10.md 与 docs/ROUND-10-REVIEW-FIX.md 要求：
; 1. 正式名称「答辩助手」，嵌入正式图标 assets\defense-assistant\AppIcon.ico；
; 2. 严格保留既有 AppId={{8C4E91E2-6F0A-4A5D-9C3A-202709100001}，确保从旧版「答辩管理」无缝识别升级；
; 3. PrivilegesRequired=lowest：标准用户权限安装，支持中文路径与空格路径，不改系统策略/网络/全局文件关联；
; 4. 卸载仅移除程序目录与快捷方式，绝不删除 %LOCALAPPDATA%\DefenseManager 或用户项目/备份/导出目录；
; 5. 严禁静默联网下载或静默安装 WebView2。

#ifndef MyAppVersion
  #define MyAppVersion "0.10.4"
#endif
#ifndef MyBuildId
  #define MyBuildId "0.10.4-internal.1"
#endif
#ifndef MySourceDir
  #define MySourceDir "dist\windows\答辩助手-便携目录版-0.10.4-internal.1-win64"
#endif
#ifndef MyOutputDir
  #define MyOutputDir "dist\windows"
#endif
#ifndef MyIconIco
  #define MyIconIco "..\..\assets\defense-assistant\AppIcon.ico"
#endif

[Setup]
AppId={{8C4E91E2-6F0A-4A5D-9C3A-202709100001}
AppName=答辩助手
AppVersion={#MyAppVersion}
AppVerName=答辩助手 {#MyBuildId}（内部测试）
AppPublisher=重庆第二师范学院经济与工商管理学院（内部测试）
DefaultDirName={localappdata}\Programs\答辩助手
DefaultGroupName=答辩助手
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile={#MyIconIco}
UninstallDisplayIcon={app}\答辩助手.exe
OutputDir={#MyOutputDir}
OutputBaseFilename=答辩助手-内部测试安装程序-{#MyBuildId}-win64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=答辩助手（内部测试）
CloseApplications=yes
ChangesAssociations=no
ChangesEnvironment=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "在桌面创建快捷方式"; GroupDescription: "附加快捷方式："; Flags: unchecked

[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\答辩助手"; Filename: "{app}\答辩助手.exe"; IconFilename: "{app}\答辩助手.exe"
Name: "{group}\卸载答辩助手"; Filename: "{uninstallexe}"
Name: "{autodesktop}\答辩助手"; Filename: "{app}\答辩助手.exe"; IconFilename: "{app}\答辩助手.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\答辩助手.exe"; Description: "安装完成后启动答辩助手"; Flags: nowait postinstall skipifsilent

; 注意：故意不配置卸载清理规则去删 %LOCALAPPDATA%\DefenseManager 或用户文档目录，
; 确保卸载程序绝对保留用户所有 .defense 项目、交接备份包与导出表格。
