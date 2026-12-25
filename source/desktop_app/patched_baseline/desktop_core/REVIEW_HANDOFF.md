# 第三轮复核与并发状态污染修复交接说明

## 一、复核目标与隔离纪律

本交接文档对应 `docs/ROUND-03-REVIEW.md`，记录：
1. 阻断项（旧保存结果污染新会话）的**修复前复现证据**、全面排查出的 **7 类跨项目/并发状态污染点**，以及**独立候选修复实现与隔离验证结果**；
2. `project_store/db.py` 文件防覆盖候选补丁在**临时隔离副本**上的完整存储流程回归结果；
3. 五个模块全量自动化测试（**134/134 通过**）与 519/15、58/3 完整业务演示复测记录。

**严格隔离声明**：本轮未直接修改或覆盖任何已有正式文件（原 `desktop_core/service.py`、`desktop_core/HANDOFF.md`、`project_store/db.py`、`engine/`、`audit/`、`project_history/` 均保持原样未改动）。所有新增代码、补丁与回归测试均位于 `desktop_core/` 新增文件中，已知问题在合入补丁前仍如实标为待合入状态。

---

## 二、新增交付文件清单（均在 `desktop_core/` 内）

| 文件路径 | 作用说明 |
| --- | --- |
| `desktop_core/service_candidate.py` | 完整修复全部 7 类跨会话/并发状态污染的独立候选服务实现 |
| `desktop_core/patches/desktop_core_service_session_guard.patch` | 针对 `desktop_core/service.py` 的标准 unified diff 候选补丁（已通过 `patch --dry-run -p1`） |
| `desktop_core/tests/test_session_pollution_review.py` | 9 项零 `sleep` 并发回归测试（含修复前旧实现复现证据 + 候选模块 + 临时隔离补丁副本验证） |
| `desktop_core/tests/test_file_protection_isolated_store.py` | 4 项文件保护隔离副本测试（动态复制 `project_store/` 并打入补丁后实测完整存储流程） |
| `desktop_core/REVIEW_HANDOFF.md` | 本文档（第三轮复核交接说明） |

---

## 三、阻断项排查与修复前后证据

### 1. 修复前复现证据（旧实现 `desktop_core/service.py`）

测试方法：`TestLegacyPollutionReproduction.test_reproduce_old_save_pollutes_new_draft_b_in_legacy_service`（严格遵循 `docs/ROUND-03-REVIEW.md`，使用 `threading.Event`，零 `sleep`）：
- 创建草稿 A（2027 届 / `proposal` / 第 1 轮），用 `threading.Event` 拦截 `desktop_core.service.create_project`；
- 后台线程执行 `save_new_revision(target_path=A.defense)` 并在创建前暂停；
- 主线程调用 `create_draft(..., title="B", cohort=2027, stage="proposal", round_num=1, force=True)` 切换到新草稿 B（此时 `B.is_draft=True`, `B.project_path=None`, `B.base_rev=None`）；
- 放行 A 并等待后台保存返回。
- **复现结果（已证实缺陷）**：原实现写盘结束后回锁未校验 `session_token` 与保存基线，导致新草稿 B 虽然 `title == "B"`，但 `project_path` 被污染为 `A.defense`、`project_id` 被污染为 A 的 ID、`base_rev` 被污染为 `1`。

### 2. 全面排查出的 7 类跨项目/并发状态污染点与修复策略

在 `desktop_core/service_candidate.py` 中引入单调递增会话代数 `_transition_epoch` 与发起操作快照核对：

1. **`save_new_revision`（首次保存草稿 A 期间切换至新草稿 B 或打开另一项目）**：
   - 回锁严格校验 `session_token`、`_transition_epoch`、`project_id`、`base_rev` 及目标路径匹配。
   - 若已切换：绝不修改新会话 B 的任何字段，并在返回值中显式区分磁盘落盘事实与会话未接收：
     `persisted=True, applied_to_workspace=False, workspace_session_changed=True`，不诱导用户重试保存错项目；随后保存 B 到 `B.defense` 拥有独立新 ID，且 A 的版本数与内容不变。
2. **`save_new_revision`（首次保存草稿期间关闭窗口）**：
   - 窗口保持 `is_open=False, project_path=None, base_rev=None`，A 已落盘。
3. **`save_new_revision`（已有项目追加第 2 版期间关闭并重开同路径）**：
   - 因重开产生了新的 `session_token` 与 `_transition_epoch`，旧保存返回不改写新打开会话的 `base_rev` 与标题。
4. **`save_new_revision`（同一会话保存途中继续编辑名单）**：
   - 旧快照正常落盘推进磁盘基线，但因 `input_seq` / 快照哈希已变化，工作区保持 `dirty=True`（`stale_workspace_edited=True`），且**绝不将旧排组结果或旧审查凭证绑定到新编辑**（`has_result=False, audit_passed=False, can_export_excel=False`）。
5. **`restore_to_new_revision`（恢复历史版本期间切换草稿或关闭窗口）**：
   - 不再无条件调用 `open_project(..., force=True)` 劫持当前会话；仅当仍为同一会话、同一基线且未新编辑时原子切入恢复版本，否则仅回报 `persisted=True, applied_to_workspace=False`。
6. **`open_project` / `discard_unsaved_changes`（磁盘读取期间切换/新建/关闭）**：
   - 读盘返回回锁核对 `_transition_epoch` 与 `session_token`，发现已切换则抛 `ErrorCode.STALE_PREVIEW`，绝不覆盖新会话。
7. **`check_current`（旧会话独立审查失败返回）**：
   - 修复原实现 `elif not passed:` 分支未校对 `session_token` 导致误清当前新会话 `audit_passed` 的隐藏缺陷。

### 3. 修复后验证证据（候选模块 + 隔离补丁副本）

- `TestCandidateSessionGuardRegressions`（8 项回归断言，零 `sleep`）全部通过，涵盖上述全部 7 类并发场景，并在 `test_isolated_patched_service_copy_blocks_draft_a_polluting_draft_b` 中于临时目录将 `desktop_core_service_session_guard.patch` 真实打到 `desktop_core/service.py` 副本上通过验证。

---

## 四、文件保护候选补丁隔离副本验证结果

- **旧实现复现测试**（仍保留在 `desktop_core/tests/test_file_protection_repro.py`）：明确复现原 `project_store/db.py` 硬链接失败后走 `exists() -> os.replace()` 的 TOCTOU 窗口并拦截实际覆盖。
- **隔离副本完整存储流程测试**（新增 `desktop_core/tests/test_file_protection_isolated_store.py`，4 项全部通过）：
  - 在临时目录复制完整 `project_store/` 并打入 `desktop_core/patches/project_store_db_publish.patch`（不改动原库）；
  - 实测无硬链接文件系统（模拟 U 盘 FAT32/exFAT）下 `create_project -> save_revision -> restore_revision -> backup_project -> verify_project -> export_revision` 全链路通过；
  - 实测常规同名文件拒绝与无硬链接并发抢先创建目标均抛出 `PathExistsError`，抢先创建文件一字节未改且无残留临时文件；
  - 实测底层不支持 `O_CREAT | O_EXCL` 时明确抛出 `ProjectStoreError`，绝不降级 `os.replace`；
  - 实测独占拷贝中途发生 `EIO` 磁盘中断时，自动清理刚创建的半成品目标文件与同目录临时文件，目录零残留。

---

## 五、全项目测试数与 519/58 演示复测记录

### 实测环境

- 操作系统：`macOS-27.3-arm64-arm-64bit (arm64)`
- Python：`3.12.16`（`audit/.venv/bin/python`，含 `openpyxl 3.1.5`）
- SQLite：`3.54.1`

### 全部五模块自动化测试（合计 134 项，134 通过，0 失败）

| 模块 | 命令 | 通过 / 失败 | 说明 |
| --- | --- | --- | --- |
| `desktop_core` | `audit/.venv/bin/python -m unittest discover -s desktop_core -v` | **29 / 0** | 原 16 项 + 新增 9 项跨会话回归 + 4 项文件保护隔离全流程 |
| `engine` | `audit/.venv/bin/python -m unittest discover -s engine/tests` | **22 / 0** | 零回归 |
| `project_store` | `audit/.venv/bin/python -m unittest discover -s project_store` | **15 / 0** | 零回归 |
| `project_history` | `audit/.venv/bin/python -m unittest discover -s project_history` | **13 / 0** | 零回归 |
| `audit` | `audit/.venv/bin/python -m unittest discover -s audit/tests` | **55 / 0** | 零回归（含 97 样例与 2000 人压测） |
| **合计** | 五模块全量 | **134 / 0** | 全部通过 |

### 519 人 15 组 & 58 人 3 组业务演示复测

```bash
DEMO_ROOT="$(mktemp -d)"
audit/.venv/bin/python -m desktop_core.demo "$DEMO_ROOT/复核实测 演示目录"
```

- 总耗时：**`340.3 ms`**（519/15 与 58/3 两套全流程含首排、独立审查、Excel 导出回读前导零、换评委局部修复、真实差异比较、关闭重开、恢复、独立备份、跨届 0 人空模板全部通过，`summary.json` 零名单泄漏）。

---

## 六、仍待下一轮审批合入的文件（重要）

以下两项问题**在原正式模块中仍处于未合入状态**，已准备好独立候选补丁且均通过 `patch --dry-run -p1` 验证，待负责人/Codex 确认后统一合入：

1. **`desktop_core/patches/desktop_core_service_session_guard.patch`** → 目标文件 `desktop_core/service.py`（合入后同步更新旧复现断言为修复后回归断言）。
2. **`desktop_core/patches/project_store_db_publish.patch`** → 目标文件 `project_store/db.py`（消除无硬链接文件系统下的 `os.replace` 并发误覆盖窗口）。
3. **顺带提醒**：`audit/xlsx_export.py` 第 48–52 行在硬链接失败时也有类似的 `exists() -> os.rename()` 降级分支，建议在统一文件保护合入阶段一并评估加固。
