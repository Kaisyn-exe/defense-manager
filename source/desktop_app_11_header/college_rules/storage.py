"""版本化 .defense 存储兼容层、历史组长关联读取与 Excel 核对表导出（ROUND-04B V3）。

核心保证：
1. 100% 复用第四轮修复基线（desktop_app/patched_baseline/project_store）的
   只读探针、乐观锁（base_rev）、BEGIN IMMEDIATE、inprocess_path_lock、
   在线备份（backup_project）与无硬链接 O_CREAT|O_EXCL 独占发布保护；
2. 通过同库只追加扩展表 `college_ext_revisions`（含禁止 UPDATE/DELETE 触发器与独立 SHA-256）
   在同一个 SQLite 事务内原子保存每版学院规则快照，绝不旁路写库、绝不两阶段撕裂；
3. 旧版 .defense 文件（如 demo-519.defense）只读无损打开，不建表、不改写原件；
4. 跨届复用模板彻底清空学生名单、历史关联、答辩秘书与答辩助理，绝不改动来源原件。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from audit.checker import EXIT_PASS as AUDIT_EXIT_PASS, audit as std_audit  # noqa: E402
from project_store import (  # noqa: E402
    backup_project,
    list_history,
    verify_project,
)
from project_store.db import (  # noqa: E402
    DB_FORMAT_TAG,
    DB_FORMAT_VERSION,
    DEFAULT_BUSY_TIMEOUT_MS,
    inprocess_path_lock,
    initialize_new_database,
    inspect_and_validate_db,
    make_temp_sibling_path,
    open_readonly,
    open_readwrite_validated,
    publish_temp_file_exclusive,
)
from project_store.errors import (  # noqa: E402
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    ProjectStoreError,
    RevisionNotFoundError,
    SessionMismatchError,
    UnsupportedDatabaseError,
    VersionConflictError,
)


class LegacyProjectReadOnlyError(UnsupportedDatabaseError):
    """旧版只读兼容项目禁止原地追加保存或恢复写回（仅允许另存为新学院项目）。"""


class MissingCollegeConfigError(InvalidFormatError):
    """学院规则项目保存时缺失规则配置，禁止退化为旧版格式。"""


class CollegeRuleViolationError(InvalidFormatError):
    """排组结果违反学院规则或通用审计硬约束，禁止写入有效版本。"""


class InvalidHistoryRestoreError(InvalidFormatError):
    """历史版本包含不符合其对应规则或通用审计的排组结果，禁止恢复为有效版本。"""
from project_store.schema import (  # noqa: E402
    compute_sha256,
    parse_json_strict,
    validate_snapshot,
)

from .models import (  # noqa: E402
    COLLEGE_EXT_SCHEMA_VERSION,
    STAGE_LABELS,
    CollegeRulesConfig,
    GroupExtDef,
    create_default_college_config,
)
from .validator import validate_college_assignment  # noqa: E402


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical_json(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _ensure_college_ext_table(conn: sqlite3.Connection) -> None:
    """在同一事务/数据库内初始化只追加的 college_ext_revisions 扩展表及防篡改触发器。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS college_ext_revisions (
            rev INTEGER PRIMARY KEY CHECK (rev >= 1),
            ext_schema_version INTEGER NOT NULL,
            college_mode INTEGER NOT NULL CHECK (college_mode IN (0, 1)),
            payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            FOREIGN KEY (rev) REFERENCES revisions(rev)
        );

        CREATE TRIGGER IF NOT EXISTS trg_college_ext_no_update
        BEFORE UPDATE ON college_ext_revisions
        BEGIN
            SELECT RAISE(ABORT, 'college_ext_revisions table is append-only');
        END;

        CREATE TRIGGER IF NOT EXISTS trg_college_ext_no_delete
        BEFORE DELETE ON college_ext_revisions
        BEGIN
            SELECT RAISE(ABORT, 'college_ext_revisions table is append-only');
        END;
        """
    )


def _has_college_ext_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='college_ext_revisions'"
    ).fetchone()
    return row is not None


def _check_session_match(meta: Any, snapshot: Any) -> None:
    if (
        meta.cohort != snapshot.cohort
        or meta.stage != snapshot.stage
        or meta.round_num != snapshot.round_num
    ):
        raise SessionMismatchError(
            f"场次不一致：项目为 ({meta.cohort}届/{meta.stage}/第{meta.round_num}次)，"
            f"待保存为 ({snapshot.cohort}届/{snapshot.stage}/第{snapshot.round_num}次)"
        )


def _validate_college_result_for_write(
    snapshot_dict: dict[str, Any],
    college_config: CollegeRulesConfig,
    *,
    is_restore: bool = False,
    source_rev: int | None = None,
) -> None:
    """写盘/恢复前复核非空 result：同时执行学院规则校验与通用审计（不要求最优）。"""
    result_obj = snapshot_dict.get("result")
    if result_obj is None:
        return

    raw_assigns = result_obj.get("assignments", {})
    val_res = validate_college_assignment(
        college_config,
        snapshot_dict["input"]["groups"],
        snapshot_dict["input"]["students"],
        raw_assigns,
    )
    if not val_res["ok"]:
        first_err = next(
            (f["message"] for f in val_res["findings"] if f["severity"] == "error"),
            "排组结果未通过学院规则校验",
        )
        if is_restore:
            raise InvalidHistoryRestoreError(
                f"拒绝恢复第 {source_rev} 版（该历史版本排组结果违反其学院规则）：{first_err}"
            )
        raise CollegeRuleViolationError(
            f"保存被拒绝（排组结果不符合当前学院规则）：{first_err}"
        )

    std_rep = std_audit(snapshot_dict["input"], result_obj, require_optimal=False)
    if std_rep.exit_code != AUDIT_EXIT_PASS:
        errs = [f.message for f in std_rep.errors()]
        first_err = errs[0] if errs else "通用独立审计未通过"
        if is_restore:
            raise InvalidHistoryRestoreError(
                f"拒绝恢复第 {source_rev} 版（该历史版本未通过通用独立审计）：{first_err}"
            )
        raise CollegeRuleViolationError(
            f"保存被拒绝（排组结果未通过通用独立审计）：{first_err}"
        )


def create_college_project(
    project_path: str | Path,
    snapshot_dict: dict[str, Any],
    college_config: CollegeRulesConfig | None,
    *,
    note: str = "初始版本",
    _before_publish_hook: Any = None,
) -> dict[str, Any]:
    """原子创建包含第 1 版（标准载荷 + 可选学院规则扩展载荷）的新 .defense 文件。"""
    target_path = Path(project_path)
    if target_path.exists():
        raise PathExistsError(f"项目文件已存在，拒绝覆盖：{target_path}")

    snapshot = validate_snapshot(snapshot_dict)
    # 保存边界强制门禁：学院规则项目若携带非空 result，必须通过学院规则与通用审计双重复核
    if college_config is not None and snapshot_dict.get("result") is not None:
        _validate_college_result_for_write(snapshot_dict, college_config, is_restore=False)

    project_id = str(uuid.uuid4())
    created_at = _utc_now_iso()

    ext_json: str | None = None
    ext_sha: str | None = None
    if college_config is not None:
        ext_json = _canonical_json(college_config.to_dict())
        ext_sha = compute_sha256(ext_json)

    tmp_path = make_temp_sibling_path(target_path, suffix=".defense.tmp")
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            str(tmp_path),
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        initialize_new_database(conn)
        if college_config is not None:
            _ensure_college_ext_table(conn)

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT INTO project_meta (
                    id, format_tag, db_format_version, project_id,
                    schema_version, cohort, stage, round, created_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    DB_FORMAT_TAG,
                    DB_FORMAT_VERSION,
                    project_id,
                    snapshot.schema_version,
                    snapshot.cohort,
                    snapshot.stage,
                    snapshot.round_num,
                    created_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO revisions (
                    rev, created_at, note, title, student_count, group_count,
                    has_result, restored_from_rev, payload_json, payload_sha256
                ) VALUES (1, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    created_at,
                    note,
                    snapshot.title,
                    snapshot.student_count,
                    snapshot.group_count,
                    1 if snapshot.has_result else 0,
                    snapshot.canonical_json,
                    snapshot.sha256,
                ),
            )
            if college_config is not None and ext_json is not None and ext_sha is not None:
                conn.execute(
                    """
                    INSERT INTO college_ext_revisions (
                        rev, ext_schema_version, college_mode, payload_json, payload_sha256
                    ) VALUES (1, ?, ?, ?, ?)
                    """,
                    (
                        college_config.ext_schema_version,
                        1 if college_config.college_mode else 0,
                        ext_json,
                        ext_sha,
                    ),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        conn.close()
        conn = None

        verify_college_project(tmp_path)
        if _before_publish_hook is not None:
            _before_publish_hook()
        publish_temp_file_exclusive(tmp_path, target_path)
    except Exception:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "project_id": project_id,
        "rev": 1,
        "created_at": created_at,
        "note": note,
        "student_count": snapshot.student_count,
        "group_count": snapshot.group_count,
        "has_result": snapshot.has_result,
        "has_college_ext": college_config is not None,
    }


def save_college_revision(
    project_path: str | Path,
    snapshot_dict: dict[str, Any],
    college_config: CollegeRulesConfig | None,
    *,
    base_rev: int,
    note: str = "",
    _before_commit_hook: Any = None,
) -> dict[str, Any]:
    """在同一 BEGIN IMMEDIATE 事务内基于乐观锁 base_rev 追加保存新版本（含学院规则快照）。

    严格底线（任何建表或可写打开之前先只读核验，拒绝时原文件字节与版本数 100% 不变）：
    1. 旧版项目（无 college_ext_revisions 或当前版本无学院规则快照）禁止原地追加保存，
       只能另存为新学院项目；
    2. 学院规则项目保存时缺失 college_config（传入 None）强制拒绝，禁止退化为旧格式；
    3. 含非空 result 时强制通过学院规则校验与通用审计（不要求最优）。
    """
    if not isinstance(base_rev, int) or isinstance(base_rev, bool) or base_rev < 1:
        raise InvalidFormatError(f"基准版本号 base_rev 必须为正整数（当前：{base_rev!r}）")

    snapshot = validate_snapshot(snapshot_dict)
    path = Path(project_path)

    from ..results_flow.storage import project_cross_process_lock

    with project_cross_process_lock(path):
        # 第一阶段：严格只读探针核验，不以 rw 打开原文件、不建表，确保任何拒绝时原文件字节零变动
        ro_conn = open_readonly(path)
        try:
            ro_meta = inspect_and_validate_db(ro_conn, path)
            _check_session_match(ro_meta, snapshot)

            row = ro_conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
            current_rev = int(row[0]) if row and row[0] is not None else 0
            if current_rev != base_rev:
                raise VersionConflictError(
                    f"版本冲突：预期基于第 {base_rev} 版保存，但项目当前最新已是第 {current_rev} 版"
                )

            has_ext_tbl = _has_college_ext_table(ro_conn)
            base_ext_row = (
                ro_conn.execute(
                    "SELECT 1 FROM college_ext_revisions WHERE rev = ?", (base_rev,)
                ).fetchone()
                if has_ext_tbl
                else None
            )
            if not has_ext_tbl or base_ext_row is None:
                raise LegacyProjectReadOnlyError(
                    "旧版项目仅支持只读兼容，禁止原地追加保存；如需迁移编辑，请另存为新学院项目"
                )
        finally:
            ro_conn.close()

        if college_config is None:
            raise MissingCollegeConfigError(
                "学院项目保存时缺失学院规则配置（college_config 不能为空），禁止退化为旧版格式"
            )

        _validate_college_result_for_write(snapshot_dict, college_config, is_restore=False)

        ext_json = _canonical_json(college_config.to_dict())
        ext_sha = compute_sha256(ext_json)

        # 第二阶段：进入可写事务，在 BEGIN IMMEDIATE 内复核并发版本与学院项目身份后原子提交
        conn, meta = open_readwrite_validated(path)
        in_tx = False
        try:
            _check_session_match(meta, snapshot)
            try:
                conn.execute("BEGIN IMMEDIATE")
                in_tx = True
            except sqlite3.OperationalError as exc:
                raise VersionConflictError(f"并发写入冲突：无法获取项目写锁（{exc}）") from exc

            row = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
            current_rev = int(row[0]) if row and row[0] is not None else 0
            if current_rev != base_rev:
                raise VersionConflictError(
                    f"版本冲突：预期基于第 {base_rev} 版保存，但项目当前最新已是第 {current_rev} 版"
                )

            if not _has_college_ext_table(conn) or (
                conn.execute(
                    "SELECT 1 FROM college_ext_revisions WHERE rev = ?", (base_rev,)
                ).fetchone()
                is None
            ):
                raise LegacyProjectReadOnlyError(
                    "旧版项目仅支持只读兼容，禁止原地追加保存；如需迁移编辑，请另存为新学院项目"
                )

            next_rev = base_rev + 1
            created_at = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO revisions (
                    rev, created_at, note, title, student_count, group_count,
                    has_result, restored_from_rev, payload_json, payload_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    next_rev,
                    created_at,
                    note,
                    snapshot.title,
                    snapshot.student_count,
                    snapshot.group_count,
                    1 if snapshot.has_result else 0,
                    snapshot.canonical_json,
                    snapshot.sha256,
                ),
            )
            conn.execute(
                """
                INSERT INTO college_ext_revisions (
                    rev, ext_schema_version, college_mode, payload_json, payload_sha256
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    next_rev,
                    college_config.ext_schema_version,
                    1 if college_config.college_mode else 0,
                    ext_json,
                    ext_sha,
                ),
            )
            if _before_commit_hook is not None:
                _before_commit_hook()
            conn.execute("COMMIT")
            in_tx = False
        except Exception:
            if in_tx:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    return {
        "project_id": meta.project_id,
        "rev": next_rev,
        "created_at": created_at,
        "note": note,
        "student_count": snapshot.student_count,
        "group_count": snapshot.group_count,
        "has_result": snapshot.has_result,
        "has_college_ext": True,
    }


def _read_and_validate_restore_source(
    conn: sqlite3.Connection,
    meta: Any,
    source_rev: int,
    base_rev: int,
) -> tuple[str, str, int, int, int, str, tuple[Any, Any, Any, Any]]:
    """校验待恢复版本（含旧版阻断、哈希核对、该版学院规则与通用审计双重复核）。"""
    row = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
    current_rev = int(row[0]) if row and row[0] is not None else 0
    if current_rev != base_rev:
        raise VersionConflictError(
            f"版本冲突：预期基于第 {base_rev} 版恢复，但当前最新已是第 {current_rev} 版"
        )

    has_ext_tbl = _has_college_ext_table(conn)
    if not has_ext_tbl:
        raise LegacyProjectReadOnlyError(
            "旧版项目仅支持只读兼容，禁止原地恢复写入；如需迁移编辑，请另存为新学院项目"
        )
    base_ext = conn.execute(
        "SELECT 1 FROM college_ext_revisions WHERE rev = ?", (base_rev,)
    ).fetchone()
    if base_ext is None:
        raise LegacyProjectReadOnlyError(
            "当前版本缺少学院规则扩展配置，禁止原地恢复写入"
        )

    src_row = conn.execute(
        """
        SELECT payload_json, payload_sha256, student_count, group_count, has_result, title
        FROM revisions WHERE rev = ?
        """,
        (source_rev,),
    ).fetchone()
    if src_row is None:
        raise RevisionNotFoundError(f"项目中不存在第 {source_rev} 版")

    payload_json, payload_sha, stu_cnt, grp_cnt, has_res, title = src_row
    if compute_sha256(str(payload_json)) != str(payload_sha):
        raise CorruptedDatabaseError(f"第 {source_rev} 版内容校验失败")
    parsed_snap = parse_json_strict(str(payload_json))
    snap = validate_snapshot(parsed_snap)
    _check_session_match(meta, snap)

    ext_row = conn.execute(
        """
        SELECT ext_schema_version, college_mode, payload_json, payload_sha256
        FROM college_ext_revisions WHERE rev = ?
        """,
        (source_rev,),
    ).fetchone()
    if ext_row is None:
        raise MissingCollegeConfigError(
            f"第 {source_rev} 版缺少学院规则配置，禁止恢复以防学院项目退化为旧版格式"
        )

    ext_ver, college_mode, e_json, e_sha = ext_row
    if int(ext_ver) > COLLEGE_EXT_SCHEMA_VERSION:
        raise UnsupportedDatabaseError(
            f"第 {source_rev} 版学院扩展格式版本过新（{ext_ver} > {COLLEGE_EXT_SCHEMA_VERSION}）"
        )
    if compute_sha256(str(e_json)) != str(e_sha):
        raise CorruptedDatabaseError(f"第 {source_rev} 版学院扩展配置校验失败")
    src_cfg = CollegeRulesConfig.from_dict(parse_json_strict(str(e_json)))

    # 若来源历史版本含非空 result，按该版自身规则复核学院硬约束和通用独立审计（不要求最优）；
    # 合法无结果草稿（result is None）放行恢复；违规版本绝不静默清空结果、绝不写入新版本！
    _validate_college_result_for_write(
        parsed_snap,
        src_cfg,
        is_restore=True,
        source_rev=source_rev,
    )

    return (
        str(payload_json),
        str(payload_sha),
        int(stu_cnt),
        int(grp_cnt),
        int(has_res),
        str(title),
        (ext_ver, college_mode, e_json, e_sha),
    )


def restore_college_revision(
    project_path: str | Path,
    source_rev: int,
    *,
    base_rev: int,
    note: str | None = None,
    _before_commit_hook: Any = None,
) -> dict[str, Any]:
    """在同一事务内将合法的第 source_rev 版（含学院扩展配置）恢复追加为 base_rev+1 版。

    严格先只读门禁核验（拦截旧版写入、拦截不合规历史排组恢复、拦截缺配置退化），
    拒绝时绝不打开可写连接，原文件字节与版本数 100% 保持不变。
    """
    if not isinstance(base_rev, int) or isinstance(base_rev, bool) or base_rev < 1:
        raise InvalidFormatError(f"基准版本号 base_rev 必须为正整数（当前：{base_rev!r}）")
    if not isinstance(source_rev, int) or isinstance(source_rev, bool) or source_rev < 1:
        raise InvalidFormatError(f"目标恢复版本号 source_rev 必须为正整数（当前：{source_rev!r}）")

    final_note = f"恢复自第 {source_rev} 版" if note is None else note
    path = Path(project_path)
    from ..results_flow.storage import project_cross_process_lock

    with project_cross_process_lock(path):
        # 第一阶段：严格只读探针全量核验（任何拒绝均不触碰文件写句柄，保证字节零变化）
        ro_conn = open_readonly(path)
        try:
            ro_meta = inspect_and_validate_db(ro_conn, path)
            _read_and_validate_restore_source(ro_conn, ro_meta, source_rev, base_rev)
        finally:
            ro_conn.close()

        # 第二阶段：可写事务内复核乐观锁与来源快照，原子追加 base_rev + 1 版
        conn, meta = open_readwrite_validated(path)
        in_tx = False
        try:
            try:
                conn.execute("BEGIN IMMEDIATE")
                in_tx = True
            except sqlite3.OperationalError as exc:
                raise VersionConflictError(f"并发写入冲突：无法获取项目写锁（{exc}）") from exc

            payload_json, payload_sha, stu_cnt, grp_cnt, has_res, title, ext_row = (
                _read_and_validate_restore_source(conn, meta, source_rev, base_rev)
            )

            next_rev = base_rev + 1
            created_at = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO revisions (
                    rev, created_at, note, title, student_count, group_count,
                    has_result, restored_from_rev, payload_json, payload_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    next_rev,
                    created_at,
                    final_note,
                    title,
                    stu_cnt,
                    grp_cnt,
                    has_res,
                    source_rev,
                    payload_json,
                    payload_sha,
                ),
            )
            conn.execute(
                """
                INSERT INTO college_ext_revisions (
                    rev, ext_schema_version, college_mode, payload_json, payload_sha256
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (next_rev, ext_row[0], ext_row[1], ext_row[2], ext_row[3]),
            )
            if _before_commit_hook is not None:
                _before_commit_hook()
            conn.execute("COMMIT")
            in_tx = False
        except Exception:
            if in_tx:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    return {
        "project_id": meta.project_id,
        "rev": next_rev,
        "restored_from_rev": source_rev,
        "created_at": created_at,
        "note": final_note,
        "student_count": stu_cnt,
        "group_count": grp_cnt,
        "has_result": bool(has_res),
    }


def read_college_revision(
    project_path: str | Path, rev: int | None = None
) -> dict[str, Any]:
    """严格只读加载指定版本（默认最新）及学院规则配置；旧版项目不修改原件并返回 is_legacy=True。"""
    path = Path(project_path)
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            meta = inspect_and_validate_db(conn, path)
            if rev is None:
                r_max = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
                if not r_max or r_max[0] is None:
                    raise CorruptedDatabaseError("项目不含任何版本记录")
                target_rev = int(r_max[0])
            else:
                target_rev = int(rev)

            row = conn.execute(
                "SELECT payload_json, payload_sha256 FROM revisions WHERE rev = ?",
                (target_rev,),
            ).fetchone()
            if row is None:
                raise RevisionNotFoundError(f"项目中没有第 {target_rev} 版")

            payload_json, payload_sha = str(row[0]), str(row[1])
            if compute_sha256(payload_json) != payload_sha:
                raise CorruptedDatabaseError(f"第 {target_rev} 版摘要校验失败")
            snapshot_dict = parse_json_strict(payload_json)
            validate_snapshot(snapshot_dict)

            college_config: CollegeRulesConfig | None = None
            if _has_college_ext_table(conn):
                erow = conn.execute(
                    """
                    SELECT ext_schema_version, college_mode, payload_json, payload_sha256
                    FROM college_ext_revisions WHERE rev = ?
                    """,
                    (target_rev,),
                ).fetchone()
                if erow is not None:
                    ext_ver, _, e_json, e_sha = erow
                    if int(ext_ver) > COLLEGE_EXT_SCHEMA_VERSION:
                        raise InvalidFormatError(
                            f"项目学院规则扩展格式版本过新（{ext_ver} > {COLLEGE_EXT_SCHEMA_VERSION}），已保持原文件不变"
                        )
                    if compute_sha256(str(e_json)) != str(e_sha):
                        raise CorruptedDatabaseError(
                            f"第 {target_rev} 版学院扩展配置 SHA-256 校验失败"
                        )
                    parsed_ext = parse_json_strict(str(e_json))
                    college_config = CollegeRulesConfig.from_dict(parsed_ext)
        finally:
            conn.close()

    return {
        "project_id": meta.project_id,
        "rev": target_rev,
        "snapshot": snapshot_dict,
        "college_config": college_config,
        "is_legacy": college_config is None,
    }


def verify_college_project(project_path: str | Path) -> dict[str, Any]:
    """同时核验标准 .defense 结构与全部学院规则扩展版本 SHA-256 完整性。"""
    base_res = verify_project(project_path)
    path = Path(project_path)
    ext_count = 0
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            if _has_college_ext_table(conn):
                rows = conn.execute(
                    """
                    SELECT rev, ext_schema_version, payload_json, payload_sha256
                    FROM college_ext_revisions ORDER BY rev ASC
                    """
                ).fetchall()
                for rev, ext_ver, e_json, e_sha in rows:
                    if compute_sha256(str(e_json)) != str(e_sha):
                        raise CorruptedDatabaseError(
                            f"第 {rev} 版学院扩展配置 SHA-256 校验失败"
                        )
                    parsed = parse_json_strict(str(e_json))
                    CollegeRulesConfig.from_dict(parsed)
                    ext_count += 1
            from ..results_flow.storage import verify_result_flow_table

            rf_check = verify_result_flow_table(conn)
        finally:
            conn.close()

    out = dict(base_res)
    out["college_ext_revisions"] = ext_count
    out["has_result_flow"] = rf_check["has_table"]
    out["result_flow_batches"] = rf_check["batch_count"]
    return out


def extract_history_chairs_from_project(
    project_path: str | Path,
    rev: int | None = None,
) -> dict[str, Any]:
    """从往场/往次 .defense 项目中按学号提取原组长映射（严格只读，不依赖专业名称）。"""
    loaded = read_college_revision(project_path, rev=rev)
    snap = loaded["snapshot"]
    meta = snap["meta"]
    cfg: CollegeRulesConfig | None = loaded["college_config"]
    result = snap.get("result")

    stage = str(meta.get("stage", ""))
    round_num = int(meta.get("round", 1))
    stage_cn = STAGE_LABELS.get(stage, stage)
    label = f"{meta.get('title', '')}（{meta.get('cohort')}届 {stage_cn} 第{round_num}次 · 第{loaded['rev']}版）"

    if result is None or not isinstance(result.get("assignments"), dict):
        return {
            "ok": False,
            "reason": f"来源项目“{label}”尚未生成正式排组结果，无法提取历史组长",
            "source_label": label,
            "source_stage": stage,
            "source_round": round_num,
            "source_rev": loaded["rev"],
            "chair_by_student": {},
        }

    if cfg is None:
        return {
            "ok": False,
            "reason": f"来源项目“{label}”为旧版格式，未显式记录组长角色（系统禁止凭评委列表第一项猜测组长）",
            "source_label": label,
            "source_stage": stage,
            "source_round": round_num,
            "source_rev": loaded["rev"],
            "chair_by_student": {},
        }

    chair_by_group = {
        gid: gext.chair_id
        for gid, gext in cfg.group_ext.items()
        if gext.chair_id
    }
    if not chair_by_group:
        return {
            "ok": False,
            "reason": f"来源项目“{label}”各组均未记录组长角色，无法提取历史组长",
            "source_label": label,
            "source_stage": stage,
            "source_round": round_num,
            "source_rev": loaded["rev"],
            "chair_by_student": {},
        }

    chair_by_student: dict[str, str] = {}
    for sid, gid in result["assignments"].items():
        ch = chair_by_group.get(str(gid))
        if ch:
            chair_by_student[str(sid)] = str(ch)

    return {
        "ok": True,
        "source_label": label,
        "source_stage": stage,
        "source_round": round_num,
        "source_rev": loaded["rev"],
        "student_count": len(chair_by_student),
        "chair_by_student": chair_by_student,
    }


def create_next_cohort_college_project(
    *,
    source_path: str | Path,
    source_rev: int | None,
    output_path: str | Path,
    title: str,
    cohort: int,
    stage: str,
    round_num: int,
    note: str | None = None,
) -> dict[str, Any]:
    """沿用上届配置创建新一届独立项目：保留专业配置与教师/教室框架，严格不带入学生、历史与秘书/助理。"""
    loaded = read_college_revision(source_path, rev=source_rev)
    src_snap = loaded["snapshot"]
    src_cfg: CollegeRulesConfig | None = loaded["college_config"]

    new_groups = deepcopy(src_snap["input"]["groups"])
    new_snap = {
        "schema": 1,
        "meta": {
            "title": title,
            "cohort": int(cohort),
            "stage": stage,
            "round": int(round_num),
        },
        "input": {
            "groups": new_groups,
            "students": [],
        },
        "result": None,
    }

    if src_cfg is not None:
        new_cfg = src_cfg.clone_for_next_cohort()
    else:
        new_cfg = create_default_college_config(
            group_ids=[str(g["id"]) for g in new_groups]
        )

    final_note = note or f"沿用自第 {loaded['rev']} 版配置（不含学生、历史与秘书助理）"
    res = create_college_project(
        output_path,
        new_snap,
        new_cfg,
        note=final_note,
    )
    res["source_rev"] = loaded["rev"]
    res["output_path"] = str(output_path)
    return res


# ---------------------------------------------------------------------------
# Excel 核对表导出（含组长/组员、专业匹配依据、答辩秘书/助理，独占落盘+回读核对）
# ---------------------------------------------------------------------------


def _safe_excel_text(value: Any) -> str:
    """防 Excel 公式注入，同时保留学号等纯数字前导零文本。"""
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def export_college_excel(
    output_path: str | Path,
    *,
    title: str,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
    assignments: dict[str, str],
    config: CollegeRulesConfig,
) -> dict[str, Any]:
    """导出学院规则核对表（两张工作表：学生明细 + 组别与专业/秘书助理汇总）并回读核验。"""
    import openpyxl

    out_path = Path(output_path)
    if out_path.exists():
        raise PathExistsError(f"导出目标文件已存在，拒绝覆盖：{out_path}")

    validation = validate_college_assignment(config, groups, students, assignments)
    if not validation["ok"]:
        first_err = next(
            (f["message"] for f in validation["findings"] if f["severity"] == "error"),
            "当前排组未通过学院规则独立校验",
        )
        raise InvalidFormatError(f"排组未通过独立校验，禁止导出：{first_err}")

    major_map = config.major_map()
    teacher_by_id = config.teacher_map()
    group_reports = validation["group_reports"]
    history_checked = bool(config.history_link.checked)
    history_map = config.history_link.chair_by_student if history_checked else {}

    wb = openpyxl.Workbook()
    ws_stu = wb.active
    ws_stu.title = "学生分组核对表"
    stu_headers = [
        "学号",
        "姓名",
        "班级",
        "专业",
        "指导教师编号",
        "指导教师姓名",
        "答辩组号",
        "答辩教室",
        "组主专业",
        "答辩组长",
        "答辩组员1",
        "答辩组员2",
        "答辩秘书",
        "答辩助理",
        "历史组长核对",
    ]
    ws_stu.append(stu_headers)

    sorted_students = sorted(
        students,
        key=lambda s: (assignments.get(str(s["id"]), ""), str(s["id"])),
    )
    for stu in sorted_students:
        sid = str(stu["id"])
        gid = assignments[sid]
        gr = group_reports[gid]
        sext = config.student_ext.get(sid)
        cls_name = sext.class_name if sext else ""
        mid = sext.major_id if sext else ""
        m_name = major_map[mid].name if mid in major_map else mid
        adv_id = str(stu["advisor"])
        adv_name = teacher_by_id[adv_id].name if adv_id in teacher_by_id else adv_id

        chair_id = gr["chair_id"] or ""
        chair_disp = f"{gr['chair_name']}（{chair_id}）" if chair_id else ""
        mems = gr["member_ids"]
        mem_names = gr["member_names"]
        m1 = f"{mem_names[0]}（{mems[0]}）" if len(mems) >= 1 else ""
        m2 = f"{mem_names[1]}（{mems[1]}）" if len(mems) >= 2 else ""

        if not history_checked:
            hist_text = "未核对"
        else:
            prev_ch = history_map.get(sid)
            if not prev_ch:
                hist_text = "无历史记录（未核对）"
            elif prev_ch == chair_id:
                hist_text = f"重复原组长（{prev_ch}）"
            else:
                hist_text = "已避开原组长"

        row_vals = [
            _safe_excel_text(sid),
            _safe_excel_text(stu["name"]),
            _safe_excel_text(cls_name),
            _safe_excel_text(m_name),
            _safe_excel_text(adv_id),
            _safe_excel_text(adv_name),
            _safe_excel_text(gid),
            _safe_excel_text(gr["room"]),
            _safe_excel_text(gr["major_match"]["main_major_name"]),
            _safe_excel_text(chair_disp),
            _safe_excel_text(m1),
            _safe_excel_text(m2),
            _safe_excel_text(gr["secretary"]),
            _safe_excel_text(gr["assistant"]),
            _safe_excel_text(hist_text),
        ]
        ws_stu.append(row_vals)
        # 强制学号与教师编号单元格为纯文本格式，确保前导零不丢失
        cur_row_idx = ws_stu.max_row
        for col_idx in (1, 5, 7):
            cell = ws_stu.cell(row=cur_row_idx, column=col_idx)
            cell.number_format = "@"

    ws_grp = wb.create_sheet("答辩组与规则汇总")
    ws_grp.append(
        [
            "组号",
            "教室",
            "学生数",
            "容量上限",
            "主专业",
            "组内专业构成",
            "答辩组长（及匹配依据）",
            "答辩组员1（及匹配依据）",
            "答辩组员2（及匹配依据）",
            "答辩秘书",
            "答辩助理",
            "专业借用说明",
        ]
    )
    for g in groups:
        gid = str(g["id"])
        gr = group_reports[gid]
        mm = gr["major_match"]
        dist_text = "、".join(
            f"{info['name']}{info['count']}人"
            for info in mm["student_major_counts"].values()
        )
        t_descs = []
        for tm in mm["teacher_matches"]:
            t_descs.append(f"{tm['teacher_name']}({tm['teacher_id']})：{tm['basis']}")
        while len(t_descs) < 3:
            t_descs.append("")
        ws_grp.append(
            [
                _safe_excel_text(gid),
                _safe_excel_text(gr["room"]),
                gr["count"],
                gr["capacity"],
                _safe_excel_text(mm["main_major_name"]),
                _safe_excel_text(dist_text),
                _safe_excel_text(t_descs[0]),
                _safe_excel_text(t_descs[1]),
                _safe_excel_text(t_descs[2]),
                _safe_excel_text(gr["secretary"]),
                _safe_excel_text(gr["assistant"]),
                _safe_excel_text("；".join(mm["borrow_notes"])),
            ]
        )

    tmp_path = make_temp_sibling_path(out_path, suffix=".tmp.xlsx")
    try:
        wb.save(str(tmp_path))
        wb.close()

        # 回读核验
        rb = openpyxl.load_workbook(str(tmp_path), data_only=True)
        try:
            r_ws = rb["学生分组核对表"]
            read_rows = list(r_ws.iter_rows(min_row=2, values_only=True))
            if len(read_rows) != len(students):
                raise InvalidFormatError(
                    f"导出回读核验失败：预期 {len(students)} 行，实际读到 {len(read_rows)} 行"
                )
            read_ids = {str(r[0]) for r in read_rows}
            expected_ids = {_safe_excel_text(str(s["id"])) for s in students}
            if read_ids != expected_ids:
                raise InvalidFormatError("导出回读核验失败：学号集合不一致")
        finally:
            rb.close()

        publish_temp_file_exclusive(tmp_path, out_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "output_path": str(out_path),
        "title": title,
        "student_rows": len(students),
        "group_rows": len(groups),
        "verified": True,
    }
