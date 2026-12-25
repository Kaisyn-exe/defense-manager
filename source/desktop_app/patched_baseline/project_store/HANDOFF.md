# 本地项目存储第二轮交接文档（A 角色）

## 一、完成情况总览

本轮已完成 `docs/ROUND-02.md` 中 A 角色全部 **P0 与 P1** 开发任务、自动化测试及 519 人 30 版性能体积实测。所有改动严格限定在 `project_store/` 目录内，未改动 `engine/`、`audit/`、`docs/` 或其他任何目录，完全离线运行，零第三方依赖。

### 模块结构

- `project_store/__init__.py`：公共 Python API 与异常类导出。
- `project_store/__main__.py`：CLI 入口（`python -m project_store <command> ...`），仅负责参数解析、JSON 摘要输出与错误退出码，不打印整份名单。
- `project_store/errors.py`：结构化异常层级（文件已存在、项目不存在、格式/校验错误、场次不一致、并发版本冲突、不支持的数据库格式/版本、数据库损坏、版本不存在）。
- `project_store/schema.py`：严格 UTF-8 JSON 读取（拒绝重复键与 `NaN`/`Infinity`）、共同单版本格式白名单校验与一致性校验（`result=null` 允许待处理业务冲突但仍拒结构错误；非空 `result` 必须为完整 `ok` 结果并核对全覆盖、回避、容量、锁定与 `moved`/`previous` 一致性）。
- `project_store/db.py`：SQLite `.defense` 底层管理，含显式魔数 `PRAGMA application_id = 0x44454653`（`DEFS`）与 `PRAGMA user_version = 1`、只读探针优先校验（损坏或更高版本原文件字节零改动）、防自动建空库（URI `mode=ro`/`mode=rw`）、`journal_mode = DELETE` 独立单文件落盘、防改写/防删历史触发器、独占原子发布以及进程内路径锁。
- `project_store/store.py`：可复用的核心业务函数：
  - `create_project`：新建 `.defense` 文件，生成 UUID4 独立项目 ID，写入第 1 版；
  - `list_history`：按版本号递增返回 `rev / created_at(UTC) / note / student_count / group_count / has_result`（不含学生明细）；
  - `save_revision`：在 `BEGIN IMMEDIATE` 事务内基于 `--base N` 乐观锁追加 `N+1` 版，失败自动回滚，绝不改写历史或把旧结果自动套给新名单；
  - `export_revision` / `get_revision_data`：校验 SHA-256 与结构后精确导出单版本共同 JSON（不含数据库内部字段）；
  - `restore_revision`：在 `BEGIN IMMEDIATE` 事务内将第 `N` 版追加保存为 `M+1` 版，所有旧版完好保留；
  - `backup_project`：通过 SQLite 官方 Online Backup API（`Connection.backup()`）生成独立可跨电脑打开的 `.defense` 副本并自动全量自检，显式声明**包含完整历史且未加密**；
  - `verify_project`：全量校验 SQLite `integrity_check`、版本连续性（`1..K`）、每版 `payload_sha256` 及每版 JSON 语义与统计一致性。
- `project_store/tests/test_store.py`：15 项 P0 + P1 完整自动化测试。
- `project_store/tests/benchmark_30revs.py`：519 人 15 组连续保存 30 版性能与文件大小实测脚本。

---

## 二、依赖与运行环境

- **第三方依赖**：**无（零第三方依赖）**，纯 Python 标准库（`sqlite3`、`json`、`hashlib`、`uuid`、`pathlib`、`multiprocessing` 等）。
- **Python 版本要求**：推荐 Python 3.11+（已在 **Python 3.12.16 / SQLite 3.54.1** 与 **Python 3.9.6** 环境下双双全量通过）。

---

## 三、可复制的运行命令

所有命令均从项目根目录执行（下方以本机 Python 3.12 为例，通用环境可替换为 `python` / `python3`）：

```bash
# 1. 运行全部自动化测试（15 项，涵盖 P0 与 P1）
/opt/homebrew/bin/python3.12 -m unittest discover -s project_store -v

# 2. 运行 519 人 15 组连续保存 30 版性能与体积实测
/opt/homebrew/bin/python3.12 -m project_store.tests.benchmark_30revs

# 3. CLI 标准用法（支持带空格的中文路径；所有目标输出路径已存在时拒绝覆盖）
/opt/homebrew/bin/python3.12 -m project_store create "$D/原项目.defense" "$D/v1.json"
/opt/homebrew/bin/python3.12 -m project_store history "$D/原项目.defense"
/opt/homebrew/bin/python3.12 -m project_store save "$D/原项目.defense" "$D/v2.json" --base 1 --note "调整评委"
/opt/homebrew/bin/python3.12 -m project_store export "$D/原项目.defense" 1 "$D/a.json"
/opt/homebrew/bin/python3.12 -m project_store restore "$D/原项目.defense" 1 --base 2
/opt/homebrew/bin/python3.12 -m project_store backup "$D/原项目.defense" "$D/交接副本.defense"
/opt/homebrew/bin/python3.12 -m project_store verify "$D/交接副本.defense"
```

### 退出码与输出约定

- `0`：命令成功，stdout 输出结构化 JSON 摘要（`history` 输出 JSON 数组），绝不打印学生名单明细。
- 非零（`1` 业务/校验/冲突/损坏错误，`2` I/O 或参数错误）：中文错误说明输出到 `stderr`，保持原文件与目标路径安全。

---

## 四、实际测试结果

### 1. 自动化测试（P0 + P1）

- **Python 3.12.16（macOS arm64）**：**通过 15 项，失败 0 项，跳过 0 项**（耗时 `1.287s`）。
- **Python 3.9.6（macOS arm64）**：**通过 15 项，失败 0 项，跳过 0 项**（耗时 `1.105s`）。
- 实测覆盖点：
  - 完整生命周期 CLI 端到端（含中文空格与 `#` 路径）：创建、关闭重开查历史、保存两版、旧窗口 `--base 1` 冲突拒绝、旧结果套新名单拒绝、恢复第 1 版为第 3 版、备份到独立目录并追加第 4 版、核实原库保持 3 版且删除原库后备份副本完全独立可用；
  - 519 人 15 组完整创建/保存/恢复/备份/导出（保留前导零）；
  - 空学生列表模板创建与每次 `create` 生成独立 `project_id`；
  - `result=null` 允许待处理业务冲突但拒绝重复学号等结构错误；
  - 读取不存在项目绝不创建空库；目标路径存在绝不覆盖；
  - 损坏文件、普通 SQLite、未来格式版本（`user_version=99`）一律拒绝且**原文件字节级零改动**；
  - 底层触发器禁止 `UPDATE`/`DELETE` 历史与元信息；外部强行篡改载荷可被 SHA-256 校验检出；
  - 禁止同文件变更场次（`cohort`/`stage`/`round`），拒绝非 `ok` 结果、回避/锁定/容量/moved 不一致、重复 JSON 键、未知 `schema`、扩展字段；
  - **P1 真实多进程并发**：6 个独立 `spawn` 子进程同步 `save --base 1`，恰好 1 个成功、5 个冲突回滚；双进程 `save --base 2` 与 `restore 1 --base 2` 竞争，恰好 1 个成功、1 个冲突回滚；
  - **P1 并发在线备份**：多线程及跨进程持续写入期间执行 `backup`，每次备份均通过全量完整性与 SHA-256 校验；
  - **P1 写入中断回滚**：事务提交前异常中断自动回滚 + 真实子进程未提交事务被 `SIGKILL` 强杀后 SQLite rollback journal 自动恢复且可继续保存。

### 2. P1 性能与体积实测（519 人 15 组连续保存 30 版）

- **实测环境**：`macOS-27.3-arm64-arm-64bit (arm64)`，Python `3.12.16`，SQLite `3.54.1`
- **实测数据**：

| 指标 | 实测结果 |
| --- | --- |
| 创建第 1 版耗时 | `5.28 ms` |
| 第 1 版 `.defense` 文件大小 | `45,056` 字节（`44.0 KB`） |
| 连续保存第 2~30 版（29 次）总耗时 | `64.58 ms` |
| 单次 `save` 耗时（平均 / 最小 / 最大） | `2.00 ms` / `1.71 ms` / `2.40 ms` |
| 第 30 版 `.defense` 文件大小 | `1,241,088` 字节（`1212.0 KB` / `1.18 MB`） |
| 查询 30 版 `history` 耗时 | `0.56 ms` |
| 精确导出第 30 版 JSON 耗时 | `4.41 ms` |
| SQLite 在线一致性 `backup`（含全量自检）耗时 | `45.32 ms` |
| 备份副本全量 `verify`（30 版 SHA-256 + 语义校验）耗时 | `38.72 ms` |

---

## 五、未完成项与已知限制

- **未完成项**：无（本轮 A 角色 P0 与 P1 需求已全部完成并通过实测）。
- **已知限制与安全提示**：
  1. **备份文件未加密**：`.defense` 及其 `backup` 副本均包含项目全部历史版本与明文学生名单（未加密），仅限离线本地使用，严禁将真实学生数据上传到外网或公共仓库。
  2. **未做历史载荷压缩**：每版以完整规范 JSON 独立存储，以换取最强的单版抗损坏能力与极速读写；按 519 人规模测算，每版约增 `41 KB`，30 版仅 `1.18 MB`，若未来单项目保存上千版可再考虑按需开启 zlib 压缩并升级 `db_format_version`。
  3. **网络共享盘限制**：并发写入保护依赖本地文件系统的 SQLite 文件锁（`BEGIN IMMEDIATE`）；建议在本地磁盘编辑，通过 `backup` 生成独立副本后再拷贝交接，不建议多台电脑同时直接读写同一 SMB/网盘同步目录中的 `.defense` 文件。
  4. **仅校验一致性，不验证最优性**：按第二轮共同约定，`project_store` 保存时核对结构、场次、全覆盖、回避、容量、锁定与 `moved` 一致性，但不重新运行求解或证明最优性；正式导出前仍须通过第一轮独立审查器 `audit` 复核。
  5. **空列表与容量边界**：沿用第一轮约定，组 `capacity` 必须为正整数（`>= 1`），`input.previous` 若存在则其中学号与组号均须存在于当前 `students`/`groups` 中。
