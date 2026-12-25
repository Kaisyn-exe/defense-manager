# 答辩助手｜Windows 电脑上的 ChatGPT 交接单

## 给接手的 ChatGPT

请接手 [Kaisyn-exe/defense-manager](https://github.com/Kaisyn-exe/defense-manager) 的 Windows x64 首次构建与实机验收。首先确认你能否访问这台 Windows 电脑的文件、PowerShell 和图形桌面。有本机权限就直接操作并核对结果。只有网页聊天能力时，请明确说明限制，一次给用户一个可复制的操作，依据实际输出继续。请用中文说明进度，别把远程 Linux 沙盒当成用户的 Windows 电脑。

**本轮目标**是在 Windows 11 x64 或 Windows 10 22H2 x64 标准用户环境中生成可离线启动的便携 ZIP，条件具备时再制作当前用户安装程序。用虚构项目走完一次分组、调组、保存重开、导出和备份恢复，最后交付可供 Mac 端复核的报告。先打通一个系统，另一个系统实测前标为未测。

### 工作范围

- 基线为 0.10.4-internal.1，正式名“答辩助手”，C 款图标，E 方案界面。只修复 Windows 兼容性及实际发现的数据问题，保持界面风格、分组规则、应用标识和旧项目兼容。
- 只做本地内测。不发版、不推送、不上传产物、不联系老师。仅使用虚构数据。遇到安装软件、覆盖文件、卸载、清空、付费或系统级变更先告知并获得确认。不要关闭 Defender、SmartScreen、代理、防火墙等系统保护。
- 新建独立目录，保留已有版本和用户项目。不得把真实名单、凭证、完整用户路径或老师评语贴进聊天或报告。不要用已有真实项目做损坏、覆盖、降级测试。
- Mac 本机已测试原始工作区 71 项回归和 15 步打包界面操作。独立源码副本在 Mac 通过 8 项自检、12 项第十一轮测试及 Windows 构建计划预检。**Windows 生成 EXE、安装、WebView2、跨进程锁、打印、真实跨机恢复及教师独立试用均未验收。**

## 1. 取得项目并确认环境

以下各段均在同一个普通 PowerShell 窗口执行。每步先检查输出和退出码。命令失败时暂停依赖它的后续步骤，定位原因后重试。仓库无需登录即可读取。

```powershell
Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,OSArchitecture
Get-Command git,py,python,ISCC.exe -ErrorAction SilentlyContinue
py -0p
```

优先使用 Python 3.12 x64。缺少 Python 或 Git 时先检查现有环境，不自动安装系统软件。无 Git 时可使用 [GitHub 源码 ZIP](https://github.com/Kaisyn-exe/defense-manager/archive/refs/heads/main.zip)，解压到新目录，将下面的 $repo 设为含 README.md 和 source 的文件夹，略过 Git 命令。GitHub 的源码 ZIP 不能直接交给老师运行。

```powershell
$ErrorActionPreference = 'Stop'
$work = Join-Path $env:LOCALAPPDATA ("DM-Test-" + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $work | Out-Null
$repo = Join-Path $work 'repo'
git clone https://github.com/Kaisyn-exe/defense-manager.git $repo
if ($LASTEXITCODE -ne 0) { throw '下载失败，请检查 Git 输出' }
git -C $repo rev-parse HEAD
```

使用 ZIP 时也要先创建一个全新的 $work。下面进入 **source** 目录，后续相对路径均以它为准。根目录 docs 是早期设计预览。业务引擎位于 desktop_app_11_header，修补后的存储模块位于 desktop_app/patched_baseline，二者都要保留。

```powershell
Set-Location (Join-Path $repo 'source')
$pkg = 'packaging\round11_header'
$build = '0.10.4-internal.1'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:DEFENSE_MANAGER_DATA_DIR = Join-Path $work '虚构 用户数据'
Get-Content "$pkg\build_manifest.json" -Encoding UTF8
py -3.12 -c "import platform,struct; print(platform.machine(),struct.calcsize('P')*8)"
```

确认架构为 AMD64、指针宽度为 64，记录提交号和 Python 版本。如果构建清单已变化，先确认新版本对应的包名和路径，不能将新版测试记录写到旧构建名下。

## 2. 建独立环境并跑源码自检

首次开发构建需要可用的依赖来源。优先使用已有可信离线依赖目录，或在获准联网的开发机上安装到项目专用虚拟环境。老师电脑运行时不应依赖 Python。直接调用虚拟环境中的解释器，无须修改 PowerShell 执行策略。

```powershell
py -3.12 -m venv (Join-Path $work 'venv')
$py = Join-Path $work 'venv\Scripts\python.exe'
function Invoke-DefensePython {
    & $py @args
    if ($LASTEXITCODE -ne 0) { throw "Python 任务失败，退出码 $LASTEXITCODE" }
}
Invoke-DefensePython -m pip install -r "$pkg\requirements-windows.txt" -r "$pkg\requirements-build.txt"
Invoke-DefensePython -m pip check
Invoke-DefensePython -m pip freeze | Set-Content (Join-Path $work 'windows-freeze.txt') -Encoding UTF8
Invoke-DefensePython -m desktop_app_11_header --self-check --report-out "$work\source-check.json"
Invoke-DefensePython -m unittest discover -s desktop_app_11_header/tests -p 'test_round11*.py' -v
Invoke-DefensePython "$pkg\build_windows.py" --dry-run-plan
```

核对 source-check.json 的 ok、passed、total。运行测试时记录跳过、失败和错误。旧轮次部分用例依赖历史构建或额外样例，不能把独立源码包当成含全部旧版本的开发目录。若缺依赖，记录具体包名、版本和报错，保留原清单。构建计划通过仅表示脚本可以列出计划。

## 3. Windows 实际打包

检查系统已有的 Microsoft Edge WebView2 Runtime，先试源码窗口。若缺少运行时，记录提示。只有在用户同意且具备分发权限时才使用可信的 x64 Fixed Version 离线运行时目录。禁止静默联网安装或退回旧网页引擎。

```powershell
Invoke-DefensePython -m desktop_app_11_header --demo-manual12
```

关闭虚构演示窗口后再继续。先读 build_windows.py、defense_manager_win.spec、installer_windows.iss、verify_windows_install.py。构建脚本会清理指定输出下的临时打包目录，并写入暂存文件。每次选用全新的输出目录，同一源码目录不要并行构建。若改了源码，使用新构建号，保留原始版本和变更清单。

```powershell
$out = Join-Path $work ("out-" + [guid]::NewGuid().ToString('N').Substring(0,8))
if (Test-Path "$pkg\_staging_build_info.json") { throw '暂存文件已存在，先核查正在运行的构建' }
$buildArgs = @("$pkg\build_windows.py", '--build-id', $build, '--out-dir', $out)
$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($iscc) { $buildArgs += @('--iscc', $iscc.Source) }
Invoke-DefensePython @buildArgs
$report = Get-Content "$out\build_report_$build.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$report | Select-Object ok,portable_dir,portable_zip,installer_exe
Get-FileHash -Algorithm SHA256 -LiteralPath $report.portable_zip
Get-Content "$out\SHA256SUMS.txt" -Encoding UTF8
```

如果 Inno Setup 6 在自定义位置，可在调用前把 --iscc 和 ISCC.exe 的完整路径加入 $buildArgs。受许可的 WebView2 目录同理使用 --webview2-fixed-dir，目录顶层应有 msedgewebview2.exe。没有安装器编译器时先完成便携版。installer_exe 为空必须写“安装程序未生成”。仅看到 ok 为真不足以证明安装版成功。

## 4. 从压缩包解压后验收

验证整个 ZIP。不能把单独的 EXE 拿出来运行。用含中文和空格的新目录模拟教师电脑，确认目录包含依赖、图标和资源。

```powershell
$stage = Join-Path $work ("教务 试用-" + [guid]::NewGuid().ToString('N').Substring(0,8))
Expand-Archive -LiteralPath $report.portable_zip -DestinationPath $stage
$found = @(Get-ChildItem -LiteralPath $stage -Recurse -File -Filter '答辩助手.exe')
if ($found.Count -ne 1) { throw '找不到唯一的主程序，请检查压缩包目录' }
$exe = $found[0].FullName
Invoke-DefensePython "$pkg\verify_windows_install.py" --exe $exe --report-out "$stage\便携版验收.json"
Get-Content "$stage\便携版验收.json" -Raw -Encoding UTF8
```

验收报告写在程序目录之外。核对版本、WebView2、界面自检、安装目录完整性和缺资源提示。无控制台版本通过报告文件回传结果。没有传入 --handover-bundle 时，跨机恢复仍为未测。若用户提供从 Mac 导出的**完整虚构交接包目录**，另用新报告路径和该参数实测，不能传源码 ZIP 或单个 .defense 代替。

有安装程序时，确认安装位置和旧版情况，获准后以标准账户安装，在实际安装的 EXE 上重复验证。未获准安装时先验证便携包。卸载和降级只在获准的一次性环境中做。另找无 Python 的干净电脑验证离线启动，别为此断开用户网络。

## 5. 必做的人工操作

1. 双击启动，确认显示“答辩助手”和蓝色论文、橙色对勾图标。检查 1366×768 下 100% 与 125% 缩放、中文输入、弹窗底部按钮。没有对应环境的项目记为未测。
2. 使用虚构项目。可将 source/docs/round-05/manual-12-college.defense 复制到工作目录后打开。005 移入 G01 应被导师回避拦截。003 与 007 是同名学生，互换后撤销、重做、独立检查、保存新版本、退出重开。应为 003 在 G02、007 在 G01。检查导出的学生快查表和签到表是否一致。
3. 在另一份副本里粘贴下方两行，不带表头。合并和替换都应拒绝重复编号，原名单、版本、分组与撤销状态不变。改第二行编号为 002，预备和正式两条都应保留。学生名单使用六列模板时，把表头一起复制。

```text
001	模拟甲	物流管理	讲师	否	预备教师
001	模拟乙	物流管理	讲师	否	正式
```

4. 双进程打开同一虚构副本，先保存的版本不能被过期窗口覆盖。检查工作目录不可写、备份损坏、缺失资源时能否给出清晰提示。只操作临时副本。
5. 分别在 Windows Excel、WPS 中检查前导零、同名、末组、教师查询公式、A4 打印预览、打印到 PDF、另存重导。实体打印单列。未安装的软件不填通过。
6. 跨机时带走完整虚构交接包，核对项目、版本、人数、分组、历史关联和下一轮名单，再反向恢复。确认学生可见材料没有内部评语。用户未提供第二台机器时，注明仅做同机模拟。

## 6. 给原 Mac 对话的回执

在 $work 下生成 WINDOWS-TEST-REPORT.md，并用简明中文告诉用户去哪里找。每项写通过、失败、阻断或未测，附证据。不要将任何文件自动发到外部。

- Git 提交号、源码版本、构建号、Windows 版本与架构、Python、PyInstaller、Inno Setup、WebView2 版本。
- 便携 ZIP、安装程序的本机位置、大小、SHA-256，各自的启动结果及验证报告。
- 源码自检、测试项数量与跳过原因、GUI、人工调组、跨进程、打印、跨机交接结果。
- 遇到的错误、最小复现、修改文件和改动理由。若有源码改动，输出供 Mac 端审阅的补丁和新增文件清单，不擅自提交推送。
- 分别判断能否继续内部试用、哪些项目仍阻止交给老师。发版由负责人另行决定。
