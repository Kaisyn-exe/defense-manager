# 答辩助手 · 选定图标 C（论文审核）

使用 AppIcon.png 对照原稿，保留蓝色论文、橙色对勾和浅色圆角底。AppIcon.svg 为矢量源文件。

- macOS 构建时在签名前将 AppIcon.icns 复制到 Contents/Resources，Info.plist 的 CFBundleIconFile 使用 AppIcon.icns。核对 Finder 和 Dock。
- Windows 程序、窗口、快捷方式及安装包使用 AppIcon.ico，包含 16、20、24、32、40、48、64、96、128、256 像素。核对资源管理器和任务栏。
- 对外显示名称为“答辩助手”。保持既有应用标识、用户数据目录和项目格式稳定。由构建脚本写入新内测包，勿直接修改已签名的产物。未发版。
