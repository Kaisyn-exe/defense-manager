# 桌面核心业务服务层第三轮交接文档

## 一、交付概览

本轮在 `desktop_core/` 目录内完成了不依赖界面框架的统一应用服务层（P0）、按需后台排组适配器（P1）、端到端 519/15 与 58/3 演示入口，以及针对 `project_store/db.py` 并发误覆盖窗口的隔离复现测试和跨平台候选修复补丁。

严格遵守隔离纪律：**仅新增 `desktop_core/` 内文件，未改动 `engine/`、`audit/`、`project_store/`、`project_history/`、`docs/`、`README.md` 或系统配置**；不绑定桌面 UI 框架、不启动常驻进程、不读取真实学生资料、不发版。

### 目录结构

- `desktop_core/__init__.py`：公共 API 导出。
- `desktop_core/errors.py`：结构化错误码 `ErrorCode` 与 `ServiceError`（附中文说明和 `to_dict()`）。
- `desktop_core/models.py`：只读状态模型（`WorkspaceStatus`、`PreviewBinding`、`SolvePreviewOutcome`、`AuditOutcome`、`ExcelExportOutcome`），不含整份学生名单明细。
- `desktop_core/service.py`：核心统一应用服务 `DefenseWorkspaceService`，直接调用 `engine`、`audit`、`project_store`、`project_history` 的公开 Python 接口。
- `desktop_core/background.py`：P1 后台排组控制器 `BackgroundSolveController`（按需短命线程、取消、绑定校验自动丢弃过期结果，零常驻进程）。
- `desktop_core/demo.py`：CLI 端到端演示入口（`python -m desktop_core.demo DIR`）。
- `desktop_core/file_protection_candidate.py`：针对 `project_store/db.py` 并发覆盖窗口的跨平台无竞态候选实现（未改动原模块）。
- `desktop_core/patches/project_store_db_publish.patch`：可直接 `patch -p1` 合入的独立候选 unified diff 补丁（已通过 `patch --dry-run -p1` 验证）。
- `desktop_core/tests/`：4 个独立测试模块，共 16 项自动化测试。

---

## 二、运行环境与可复制命令

### 实测环境

- **操作系统**：`macOS-27.3-arm64-arm-64bit (arm64)`
- **Python**：`3.12.16`（直接复用现有 `audit/.venv/bin/python`，含 `openpyxl 3.1.5`，未做任何全局安装）
- **SQLite**：`3.54.1`

### 可复制的运行命令（均从项目根目录执行）

```bash
# 1. 运行本轮全部自动化测试（16 项，覆盖 P0、P1、demo 与文件保护复现）
audit/.venv/bin/python -m unittest discover -s desktop_core -v

# 2. 在全新临时目录运行 519人15组 + 58人3组 完整业务演示（支持中文和空格路径）
D="$(mktemp -d)"
audit/.venv/bin/python -m desktop_core.demo "$D/第三轮 实测演示"
cat "$D/第三轮 实测演示/summary.json"

# 3. 仅干跑检查文件保护候选补丁能否干净合入 project_store/db.py（不修改原文件）
patch --dry-run -p1 < desktop_core/patches/project_store_db_publish.patch
```

---

## 三、测试与演示实测结果

### 1. 本轮自动化测试（`desktop_core`）

- **通过**：`16` 项 | **失败**：`0` 项 | **跳过**：`0` 项 | **耗时**：`0.879s`
- 分类明细：
  - `test_service.py`（6 项）：预览仅改内存与 `dirty` 退出拦截、编辑后旧预览返回自动忽略、并发旧窗口 `base=1` 冲突不覆盖且原文件/历史条数不变、锁定与回避冲突/超时/重复学号失败后原库零改动、同名输出拒绝与 Excel 前导零保留/回读失败拒绝、指定版本打开/真实比较/恢复/跨届空模板。
  - `test_background_p1.py`（5 项，全 `threading.Event` 屏障，**零 `sleep`**）：后台排组正常应用与线程退出、显式取消丢弃迟到结果、耗时中编辑丢弃过期结果、耗时中换项目不污染新项目、耗时中关窗口不复活已关闭状态。
  - `test_demo.py`（1 项）：带空格中文新目录端到端运行、`summary.json` 零名单泄漏校验、已存在目录拒绝复跑。
  - `test_file_protection_repro.py`（4 项）：复现 `project_store/db.py` 的 TOCTOU 覆盖窗口（拦截实际覆盖）、验证候选修复在竞态下原子拒绝覆盖、验证硬链接不支持时正常无损二进制发布、验证底层不支持原子独占创建时明确报错绝不降级。

### 2. `desktop_core.demo` 实测样例统计（清掉预置答案后真实求解与独立审查）

| 场景 | 首排耗时 / 极差 | 换评委局部修复耗时 / 真实换组 / 受影响留组 / 极差 | 独立审查 | 验证用 Excel 回读 & 前导零 | 恢复为第3版 | 备份副本 | 跨届0人模板 | 场景总耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **519人 / 15组** | `6.61 ms` / `1` | `31.0 ms` / **2 人** / **68 人** / `2` | 两版均最优通过 | 519 行文本前导零全部通过 | 3 版且与第 1 版一致 | 3 版独立可开（未加密） | 新 ID、1 版、0 人、15 组、无结果 | `339.64 ms` |
| **58人 / 3组** | `0.71 ms` / `1` | `1.15 ms` / **36 人** / **4 人** / `2` | 两版均最优通过 | 58 行文本前导零全部通过 | 3 版且与第 1 版一致 | 3 版独立可开（未加密） | 新 ID、1 版、0 人、3 组、无结果 | `91.74 ms` |

- 两套流程总计耗时：**`431.67 ms`**。
- 导出 Excel 均明确标注为**验证用单表，非学院正式导出模板**；`summary.json` 与终端输出均不含任何学生姓名或学号明细。

---

## 四、统一应用服务接口签名与错误码

### 核心方法签名（`DefenseWorkspaceService`）

- `get_status() -> WorkspaceStatus`：只读摘要（含 `dirty`、`can_export_excel`、`can_close_without_prompt`、`base_rev`、`input_seq` 等，不含名单）
- `create_draft(*, title, cohort, stage, round_num, groups, students=None, previous=None, force=False) -> WorkspaceStatus`
- `open_project(project_path, *, rev=None, force=False) -> WorkspaceStatus`
- `discard_unsaved_changes() -> WorkspaceStatus`
- `close_workspace(*, force=False) -> WorkspaceStatus`
- `update_title(new_title) -> WorkspaceStatus`
- `update_group(group_id, *, room=None, teachers=None, capacity=None) -> WorkspaceStatus`
- `swap_group_teachers(group_a_id, teacher_a, group_b_id, teacher_b) -> WorkspaceStatus`
- `update_student(student_id, *, name=None, advisor=None, locked=...) -> WorkspaceStatus`
- `add_student(student) -> WorkspaceStatus` / `remove_student(student_id) -> WorkspaceStatus`
- `set_previous_from_current_result() -> WorkspaceStatus` / `set_previous(previous) -> WorkspaceStatus`
- `preview_solve(*, timeout_seconds=30.0) -> SolvePreviewOutcome`（同步预览，仅改内存）
- `check_current(*, require_optimal=False, flow_time_limit=60.0) -> AuditOutcome`（调用 `audit.checker.audit`）
- `save_new_revision(*, note="", target_path=None, require_audited_if_has_result=True) -> dict`（使用原 `base_rev`，不自动重试覆盖）
- `get_history() -> list[dict]` / `export_version_json(rev, output_path) -> dict`
- `compare_revisions(old_rev, new_rev) -> dict`（返回 `summary`、`report_text`、`detail`）
- `restore_to_new_revision(source_rev, *, note=None, force=False) -> dict`
- `backup_current_project(output_path) -> dict`
- `create_next_cohort_template_project(output_path, *, title, cohort, stage, round_num, source_rev=None, note="跨届空模板") -> dict`
- `export_verification_excel(output_path) -> ExcelExportOutcome`（门禁：仅当前审查通过版本可导出，强制回读核对）

### P1 后台任务控制器（`BackgroundSolveController`）

- `start_solve_preview(*, timeout_seconds=30.0, on_finished=None) -> BackgroundSolveHandle`
- `cancel_active() -> bool`（工作区关闭、切换项目、放弃修改时由服务自动触发）

### 结构化错误码（`ErrorCode`）

`NO_ACTIVE_WORKSPACE`、`UNSAVED_CHANGES`、`FILE_EXISTS`、`PROJECT_NOT_FOUND`、`REVISION_NOT_FOUND`、`INVALID_INPUT`、`SOLVE_INFEASIBLE`、`SOLVE_UNKNOWN`、`SOLVE_CANCELLED`、`STALE_PREVIEW`、`AUDIT_FAILED`、`EXPORT_NOT_AUDITED`、`EXCEL_VERIFY_FAILED`、`VERSION_CONFLICT`、`SESSION_MISMATCH`、`CORRUPTED_DATABASE`、`UNSUPPORTED_DATABASE`、`HISTORY_ERROR`、`IO_ERROR`。

### 后续接界面的最小调用示例

```python
from desktop_core import (
    BackgroundSolveController,
    DefenseWorkspaceService,
    ErrorCode,
    ServiceError,
)

svc = DefenseWorkspaceService()
bg = BackgroundSolveController(svc)

# 1. 打开项目并在界面展示状态
status = svc.open_project("/path/to/2027开题.defense")

# 2. 编辑评委（旧排组与旧审查自动失效，dirty 变为 True）
svc.set_previous_from_current_result()
svc.swap_group_teachers("G01", "T002", "G02", "T005")

# 3. 发起非阻塞后台排组（界面在回调中切回主线程刷新）
def on_done(ev):
    if ev.applied:
        # 独立审查通过后才允许保存和导出验证用 Excel
        svc.check_current(require_optimal=True)
        svc.save_new_revision(note="调整评委后重排")
        svc.export_verification_excel("/path/to/核对单表.xlsx")
    elif ev.status in ("ignored_cancelled", "ignored_stale"):
        pass  # 已取消或期间已编辑/换项目，静默忽略
    elif ev.error is not None:
        print(ev.error.code.value, ev.error.message)

handle = bg.start_solve_preview(on_finished=on_done)

# 4. 关闭窗口前检查未保存提示
try:
    svc.close_workspace(force=False)
except ServiceError as err:
    if err.code == ErrorCode.UNSAVED_CHANGES:
        # 弹窗提示用户选择：保存 / 放弃修改(force=True) / 取消关闭
        pass
```

---

## 五、文件保护专项说明（已知问题，未在原模块修复）

- **已知未修复风险**：`project_store/db.py` 中 `publish_temp_file_exclusive` 在 `os.link` 抛 `OSError`（例如 FAT32/exFAT U 盘不支持硬链接）时，先执行 `target_path.exists()` 再执行 `os.replace(tmp_path, target_path)`，存在 TOCTOU 并发误覆盖窗口。**本轮未修改 `project_store/db.py`，该问题依然处于未修复状态。**
- **复现验证**：`desktop_core/tests/test_file_protection_repro.py` 已在隔离环境下通过 mock 复现该窗口，并拦截真实 `os.replace` 防止破坏测试文件。
- **跨平台修复建议与独立候选补丁**：
  - 优先 `os.link(tmp_path, target_path)`（macOS APFS/HFS+、Linux、Windows NTFS 均原子防覆盖）；
  - 硬链接失败时**严禁降级为 `os.replace`/`os.rename`**，改为内核级原子独占创建 `os.open(str(target_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)` 后流式拷贝并 `os.fsync`（Windows 下叠加 `O_BINARY` 防止换行转换破坏 SQLite 二进制）；
  - 若连 `O_CREAT | O_EXCL` 均抛出非 `FileExistsError` 的 `OSError`，直接报错中止以保护目标文件。
  - 候选实现见 `desktop_core/file_protection_candidate.py`，可直接合入的补丁见 `desktop_core/patches/project_store_db_publish.patch`。
  - **额外说明（同源风险记录）**：只读审阅 `audit/xlsx_export.py` 第 48-52 行发现其导出 xlsx 在 `os.link` 失败时同样退回到 `if os.path.exists(path): ... os.rename(tmp, path)`；在 POSIX 上 `os.rename` 也会覆盖同名目标，建议在后续统一加固阶段一并评估改为 `O_CREAT | O_EXCL`。

---

## 六、已有接口兼容性说明、未完成项与风险清单

1. **已有模块接口兼容性**：
   - `engine.solver.solve_from_dict`、`audit.checker.audit`、`audit.xlsx_export.export_xlsx/verify_xlsx`、`project_store.*`、`project_history.*` 全部直接以 Python 函数无障碍对接，未绕过任何审查。
   - 唯一细节差异：`audit.model.Finding` 的文本字段为 `.message`（非 `.msg`），`audit.xlsx_export.export_xlsx` 接收 `str` 路径，均已在 `desktop_core/service.py` 中正确适配。
2. **未完成项**：无（本轮 P0、文件保护专项及 P1 均已完成并通过实测）。
3. **已知风险**：
   - `project_store/db.py` 的 `publish_temp_file_exclusive` 并发覆盖窗口尚未合入原模块（见第五节）。
   - `.defense` 与其 `backup` 副本未加密，仅限离线本地使用。
   - `BackgroundSolveController.cancel_active()` 属于**协作式取消 + 结果丢弃**：取消后保证忽略过期结果、绝不污染当前会话，但已进入 `engine` 纯 Python 计算的短命线程会在当前求解自然完成或到达 `timeout_seconds` 后退出（519 人场景通常 `< 50 ms`）。
   - 导出 Excel 仅为**核对验证用单表**，正式学院上报模板待核实后接入。

---

## 七、Windows 待验证清单（本轮仅在 macOS arm64 实测）

1. **文件路径与 SQLite URI**：验证 Windows 盘符路径（含中文、空格、`#` 与长路径）下 `Path.resolve().as_uri()` + `?mode=ro`/`?mode=rw` 的兼容性。
2. **文件锁与并发删除**：验证 Windows 强制文件锁语义下，多进程并发 `save`、`backup` 与失败后临时文件 `unlink` 不会出现 `PermissionError (WinError 32)`。
3. **U 盘（exFAT / FAT32）独占发布**：验证合入候选补丁后，在 Windows exFAT/FAT32 U 盘上 `os.link` 失败回退至 `O_CREAT | O_EXCL | O_BINARY` 时，二进制 `.defense` 文件无换行符损坏且并发抢占严格报 `PathExistsError`。
4. **Windows `SIGKILL` 等价中断测试**：`project_store` 中强杀回滚测试在 Windows 上需以 `proc.terminate()` / `TerminateProcess` 验证。
5. **打包与离线 Python 环境**：确认学院目标 Windows 版本（Win7/Win10/Win11）对应的 Python 3.11+/3.12 及 `openpyxl` 离线分发方式。
