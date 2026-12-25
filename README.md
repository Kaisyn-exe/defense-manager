<img src="source/assets/defense-assistant/AppIcon.png" width="92" alt="答辩助手图标">

# 答辩助手

供高校教务老师在本地组织开题和毕业答辩的桌面应用。支持导入名单、安排评委和学生、手动调组、收集答辩意见、生成下一轮名单、导出 Excel 和跨届交接。日常使用无需 AI 账号。

**当前为 0.10.4-internal.1 源码预览。** Mac 版已完成本机内测。Windows x64 构建与实机使用仍待验证。仓库未发布安装包。

- [Windows 电脑上的 ChatGPT 接手说明](WINDOWS-HANDOFF.md)
- [教师一页式操作说明](source/desktop_app_11_header/教师一页式操作说明.md)
- [应用源码](source/desktop_app_11_header) · [打包脚本](source/packaging/round11_header) · [第三方依赖说明](source/packaging/round11_header/THIRD_PARTY_LICENSES.md)
- [早期名称与图标提案](DESIGN-PREVIEW.md)

## 分组规则

指导老师不得评审自己的学生。每组 1 名组长、2 名组员，均须符合本组专业或允许的替代关系。预备教师不自动补位。先考虑人数均衡，再尽量集中同班、同专业学生，最后尽量避开重复担任组长的老师。

## 在 Mac 上从源码试跑

从仓库根目录开始，使用 Python 3.12 和独立虚拟环境。Windows 请看上面的专用说明。

```bash
cd source
python3.12 -m venv .venv
.venv/bin/python -m pip install -r packaging/round11_header/requirements-macos.txt
.venv/bin/python -m desktop_app_11_header --self-check
.venv/bin/python -m unittest discover -s desktop_app_11_header/tests -p 'test_round11*.py'
.venv/bin/python -m desktop_app_11_header --demo-manual12
```

主程序为 `desktop_app_11_header`，`desktop_app/patched_baseline` 提供项目存储和桌面核心模块。源码保留第十一轮维护者快照中的目录结构。部分历史测试依赖开发机上的旧轮次材料或打包产物，独立副本建议先跑上面的专项测试。

## 数据与许可

随附两个虚构演示项目。请勿把真实师生名单、论文、评语、项目备份或含个人信息的错误截图提交到仓库或 Issue。学院名称与表格仅说明适用场景，项目由个人维护。

项目源码许可待确定。第三方组件沿用各自的许可。
