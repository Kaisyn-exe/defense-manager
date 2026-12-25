# 答辩助手（ROUND-10 补修内部测试包）安装、升级、卸载与回退说明

> **重要声明**：正式名称已定为「答辩助手」，采用 C 款正式图标（蓝底论文 + 橙色对勾）。本轮产物仅供本地内部测试验收，**尚未正式发版**，严禁上传公网、提交公证或自动更新。

---

## 一、macOS（Apple Silicon arm64，已在本机实测构建）

### 1. 产物位置与摘要核验
- 新构建目录：`packaging/round11_header/dist/macos/`（完整保留旧版 `packaging/round10/dist/` 不动）：
  - `答辩助手.app`（独立自包含应用包，含正式 `AppIcon.icns`）
  - `答辩助手-0.10.4-internal.1-arm64.zip`
  - `答辩助手-0.10.4-internal.1-arm64.dmg`
  - `SHA256SUMS.txt`
- 离线核验：
  ```bash
  cd packaging/round11_header/dist/macos && shasum -a 256 -c SHA256SUMS.txt
  ```

### 2. 数据兼容、升级与回退
- 继续沿用原有应用标识 `cn.edu.cque.econ.defense-manager`、用户数据目录 `~/Library/Application Support/DefenseManager/`、脱敏日志目录 `~/Library/Logs/DefenseManager/` 与 `.defense` 项目格式。
- 从旧测试包「答辩管理」升级至「答辩助手」时，既有项目索引与 `.defense` 文件可直接无缝继续打开；卸载（删除 `.app`）或回退旧版绝不删除任何项目、交接备份或导出表格。
- 签名说明：无 Apple 开发者账号，仅执行本地 ad-hoc 临时签名、未公证；另一台 Apple 芯片 Mac 首次打开时按系统标准“系统设置 → 隐私与安全性”确认，不得关闭系统安全保护。

### 3. 安装后独立自检与交接包恢复核验命令
```bash
# 独立离线自检 + 真实窗口挂载（写入独立 UTF-8 JSON 报告）
"/路径/答辩助手.app/Contents/MacOS/答辩助手" --self-check-gui --report-out /tmp/r10_selfcheck.json

# 真实校验并恢复交接包至隔离目录、关闭重开核对并确认原包未变
"/路径/答辩助手.app/Contents/MacOS/答辩助手" --verify-handover "/路径/交接包目录" --report-out /tmp/r10_handover.json
```

---

## 二、Windows x64（脚本与无控制台验收工具已补修就绪，待 Windows 真机构建与实测）

> **当前状态**：无 Windows x64 真机，**尚未完成 Windows 实机构建与真机测试，暂不可交付老师使用**。

1. 在 Windows 10 22H2 / Windows 11 x64 构建机执行：
   ```powershell
   py -3.12 -m venv packaging\round11_header\.win_build_venv
   packaging\round11_header\.win_build_venv\Scripts\pip install -r packaging\round11_header\requirements-windows.txt -r packaging\round11_header\requirements-build.txt
   packaging\round11_header\.win_build_venv\Scripts\pip freeze > packaging\round11_header\requirements-windows.lock.txt
   packaging\round11_header\.win_build_venv\Scripts\python packaging\round11_header\build_windows.py `
     --build-id 0.10.4-internal.1 `
     --webview2-fixed-dir D:\offline_deps\WebView2_Fixed_x64
   ```
2. 在干净标准用户 Windows 测试机运行无人值守验收（全部通过 `--report-out` 独立 JSON 报告文件通信，不依赖 `console=False` 的标准输出，且自动抑制弹窗阻塞）：
   ```powershell
   python packaging\round11_header\verify_windows_install.py `
     --exe "$env:LOCALAPPDATA\Programs\答辩助手\答辩助手.exe" `
     --handover-bundle "E:\测试介质\交接包"
   ```
3. 升级与卸载保护：Inno Setup 沿用原 `AppId={{8C4E91E2-6F0A-4A5D-9C3A-202709100001}}` 与 `%LOCALAPPDATA%\DefenseManager\`，支持从旧测试版升级识别，免管理员权限（`PrivilegesRequired=lowest`），卸载绝不删除用户项目、备份或导出目录。
