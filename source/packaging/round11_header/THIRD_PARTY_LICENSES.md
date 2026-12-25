# 第三方依赖与运行组件许可说明（ROUND-10 内部测试包）

> 本文件仅用于内部测试包合规核对，随应用只读资源及交付文档一并留档。

## 一、通用 Python 与核心库

| 组件 | 锁定/目标版本 | 许可证 | 用途说明 |
|---|---|---|---|
| Python Runtime | 3.12.16 | PSF License Version 2 | 离线嵌入式运行解释器 |
| pywebview | 6.2.1 | BSD-3-Clause | 原生桌面窗口与 JS 桥接层 |
| openpyxl | 3.1.5 | MIT | 学院 Excel (.xlsx) 读写与版式还原 |
| et_xmlfile | 2.0.0 | MIT | openpyxl 流式 XML 底层依赖 |
| bottle | 0.13.5 | MIT | pywebview 本机回环静态资源服务（仅 127.0.0.1） |
| proxy_tools | 0.1.0 | BSD-3-Clause | pywebview 依赖 |
| typing_extensions | 4.16.0 | PSF-2.0 | 类型标注兼容 |

## 二、macOS 专属桥接与捆绑动态库（Apple Silicon arm64）

| 组件 | 版本 | 许可证 | 用途说明 |
|---|---|---|---|
| pyobjc-core / Cocoa / Quartz / Security / UniformTypeIdentifiers / WebKit | 13.1 | MIT | macOS 原生 WKWebView 与文件选择器桥接 |
| SQLite (`libsqlite3.dylib`) | 随 Homebrew Python 3.12 捆绑 | Public Domain | `.defense` 本地项目数据库引擎 |
| OpenSSL 3 (`libssl.3.dylib`, `libcrypto.3.dylib`) | 随 Homebrew Python 3.12 捆绑 | Apache-2.0 | SHA-256 完整性校验与标准库 `hashlib` |
| mpdecimal (`libmpdec.4.dylib`) | 随 Homebrew Python 3.12 捆绑 | BSD-2-Clause | Python `decimal` 标准库依赖 |
| XZ Utils (`liblzma.5.dylib`) | 随 Homebrew Python 3.12 捆绑 | 0BSD / Public Domain | Python `lzma` 标准库依赖 |

## 三、Windows x64 专属运行与打包组件（待 Windows 构建机锁定实测版本）

| 组件 | 目标版本 | 许可证 / 分发条件 | 用途与离线说明 |
|---|---|---|---|
| pythonnet / clr-loader / cffi / pycparser | 待 Windows 实机锁定 | MIT | pywebview Windows EdgeChromium (WebView2) .NET 桥接 |
| Microsoft Edge WebView2 Fixed Version Runtime (x64) | 需从微软官方离线页下载获准分发的 Fixed Version CAB/目录 | Microsoft Edge WebView2 Software License Terms（允许随桌面应用离线分发 Fixed Version） | 放置于 `<程序目录>\runtime\webview2\`，支持缺组件 Windows 离线首启 |
| Microsoft Edge WebView2 Evergreen Standalone Installer (x64) | 可选离线安装包 | Microsoft Software License Terms（需用户显式确认，**禁止静默安装**） | 供无随包 Fixed Version 时由老师手动双击离线安装 |
| PyInstaller | >=6.11.0（仅构建机使用） | GPL-2.0 with Bootloader Exception（允许打包非 GPL 桌面程序） | Windows `onedir` 目录包构建 |
| Inno Setup 6 | 6.x（仅构建机使用） | Inno Setup License（免费商用与内部测试） | 生成当前用户权限（免管理员）离线安装程序与卸载器 |
