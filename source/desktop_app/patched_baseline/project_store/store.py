"""本地项目存储核心业务逻辑（可直接作为 Python 函数调用）。

涵盖 P0 与 P1 全部能力：
- create_project：创建独立 .defense 项目数据库，生成唯一项目 ID，写入第 1 版；
- list_history：按版本号递增返回轻量历史摘要（不含学生明细）；
- save_revision：基于乐观锁 (--base N) 追加 N+1 版，事务内串行校验、失败自动回滚；
- export_revision：校验哈希并精确导出指定版本为共同 JSON 格式；
- restore_revision：将第 N 版追加保存为 M+1 版，所有旧版原样保留；
- backup_project：通过 SQLite Online Backup API 生成独立可迁移 .defense 文件并全量自检；
- verify_project：校验数据库魔数、格式版本、SQLite 完整性、版本连续性、SHA-256 及各版语义一致性。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any, Callable
import uuid

from .db import (
    DB_FORMAT_TAG,
    DB_FORMAT_VERSION,
    DEFAULT_BUSY_TIMEOUT_MS,
    ProjectMeta,
    inprocess_path_lock,
    inspect_and_validate_db,
    initialize_new_database,
    make_temp_sibling_path,
    open_readonly,
    open_readwrite_validated,
    publish_temp_file_exclusive,
)
from .errors import (
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    RevisionNotFoundError,
    SessionMismatchError,
    VersionConflictError,
)
from .schema import (
    ValidatedSnapshot,
    compute_sha256,
    format_pretty_json,
    load_json_file_strict,
    parse_json_strict,
    validate_snapshot,
    write_json_exclusive,
)

BACKUP_SECURITY_NOTICE = (
    "备份文件包含项目完整历史版本且未加密，请妥善保管，严禁用于真实敏感数据外传"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_and_validate_snapshot_source(source: str | Path | dict[str, Any]) -> ValidatedSnapshot:
    if isinstance(source, dict):
        return validate_snapshot(source)
    raw = load_json_file_strict(source)
    return validate_snapshot(raw)


def _validate_base_rev(base_rev: int) -> None:
    if not isinstance(base_rev, int) or isinstance(base_rev, bool) or base_rev < 1:
        raise InvalidFormatError(f"基准版本号 --base 必须为正整数（当前值：{base_rev!r}）")


def _validate_target_rev(rev: int) -> None:
    if not isinstance(rev, int) or isinstance(rev, bool) or rev < 1:
        raise InvalidFormatError(f"目标版本号必须为正整数（当前值：{rev!r}）")


def _check_session_match(meta: ProjectMeta, snapshot: ValidatedSnapshot) -> None:
    if (
        meta.cohort != snapshot.cohort
        or meta.stage != snapshot.stage
        or meta.round_num != snapshot.round_num
    ):
        raise SessionMismatchError(
            f"场次不一致，禁止保存到同一项目文件：项目场次为 "
            f"({meta.cohort}届 / {meta.stage} / 第{meta.round_num}次)，"
            f"待保存版本场次为 ({snapshot.cohort}届 / {snapshot.stage} / 第{snapshot.round_num}次)"
        )


def create_project(
    project_path: str | Path,
    snapshot_source: str | Path | dict[str, Any],
    *,
    note: str = "初始版本",
) -> dict[str, Any]:
    """新建 .defense 项目文件，生成独立项目 ID 并写入第 1 版。"""
    if not isinstance(note, str):
        raise InvalidFormatError("版本备注 note 必须为字符串")

    target_path = Path(project_path)
    if target_path.exists():
        raise PathExistsError(f"项目文件已存在，拒绝覆盖：{target_path}")

    snapshot = _load_and_validate_snapshot_source(snapshot_source)
    project_id = str(uuid.uuid4())
    created_at = _utc_now_iso()

    tmp_path = make_temp_sibling_path(target_path, suffix=".defense.tmp")
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            str(tmp_path),
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        initialize_new_database(conn)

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
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        conn.close()
        conn = None

        # 发布前只读校验新生成的临时库
        check_conn = open_readonly(tmp_path)
        try:
            inspect_and_validate_db(check_conn, tmp_path)
        finally:
            check_conn.close()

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
    }


def list_history(project_path: str | Path) -> list[dict[str, Any]]:
    """以版本号递增顺序返回历史摘要列表（不含学生明细）。"""
    path = Path(project_path)
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            inspect_and_validate_db(conn, path)
            rows = conn.execute(
                """
                SELECT rev, created_at, note, student_count, group_count, has_result
                FROM revisions
                ORDER BY rev ASC
                """
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise CorruptedDatabaseError(f"读取历史记录失败：{exc}") from exc
        finally:
            conn.close()

    return [
        {
            "rev": int(rev),
            "created_at": str(created_at),
            "note": str(note),
            "student_count": int(student_count),
            "group_count": int(group_count),
            "has_result": bool(has_result),
        }
        for rev, created_at, note, student_count, group_count, has_result in rows
    ]


def save_revision(
    project_path: str | Path,
    snapshot_source: str | Path | dict[str, Any],
    *,
    base_rev: int,
    note: str = "",
    _before_commit_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """仅当项目当前最新版本为 base_rev 时追加保存 base_rev + 1 版。

    在 SQLite BEGIN IMMEDIATE 事务内原子校验并写入，失败自动回滚。
    绝不改写历史，也绝不把旧结果自动套用给新名单。
    """
    _validate_base_rev(base_rev)
    if not isinstance(note, str):
        raise InvalidFormatError("版本备注 note 必须为字符串")

    snapshot = _load_and_validate_snapshot_source(snapshot_source)
    path = Path(project_path)

    with inprocess_path_lock(path):
        conn, meta = open_readwrite_validated(path)
        in_tx = False
        try:
            _check_session_match(meta, snapshot)
            try:
                conn.execute("BEGIN IMMEDIATE")
                in_tx = True
            except sqlite3.OperationalError as exc:
                raise VersionConflictError(
                    f"并发写入冲突：无法获取项目写锁（{exc}），请稍后重试"
                ) from exc

            row = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
            current_rev = int(row[0]) if row and row[0] is not None else 0
            if current_rev != base_rev:
                raise VersionConflictError(
                    f"版本冲突：预期基于第 {base_rev} 版保存，但项目当前最新已是第 {current_rev} 版，已中止保存"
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

            if _before_commit_hook is not None:
                _before_commit_hook()

            conn.execute("COMMIT")
            in_tx = False
        except sqlite3.IntegrityError as exc:
            if in_tx:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise VersionConflictError(f"版本写入发生唯一性冲突：{exc}") from exc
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
    }


def _read_revision_payload_verified(
    conn: sqlite3.Connection, rev: int
) -> tuple[str, str, int, int, int, str]:
    """读取指定版本并核对 SHA-256，返回 (payload_json, payload_sha256, student_count, group_count, has_result, title)。"""
    try:
        row = conn.execute(
            """
            SELECT payload_json, payload_sha256, student_count, group_count, has_result, title
            FROM revisions
            WHERE rev = ?
            """,
            (rev,),
        ).fetchone()
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"读取第 {rev} 版数据失败：{exc}") from exc

    if row is None:
        raise RevisionNotFoundError(f"版本不存在：项目中没有第 {rev} 版")

    payload_json, stored_sha, stu_cnt, grp_cnt, has_res, title = row
    actual_sha = compute_sha256(str(payload_json))
    if actual_sha != str(stored_sha):
        raise CorruptedDatabaseError(
            f"数据完整性校验失败：第 {rev} 版内容摘要不匹配（文件可能已被损坏或篡改）"
        )
    return str(payload_json), str(stored_sha), int(stu_cnt), int(grp_cnt), int(has_res), str(title)


def get_revision_data(project_path: str | Path, rev: int) -> dict[str, Any]:
    """读取并校验指定版本的完整单版本 JSON 字典（不含数据库内部字段）。"""
    _validate_target_rev(rev)
    path = Path(project_path)
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            inspect_and_validate_db(conn, path)
            payload_json, *_ = _read_revision_payload_verified(conn, rev)
        finally:
            conn.close()

    parsed = parse_json_strict(payload_json)
    validate_snapshot(parsed)
    return parsed


def export_revision(
    project_path: str | Path,
    rev: int,
    output_path: str | Path,
) -> dict[str, Any]:
    """精确导出指定版本到新 JSON 文件（目标已存在时拒绝覆盖）。"""
    _validate_target_rev(rev)
    out_path = Path(output_path)
    if out_path.exists():
        raise PathExistsError(f"输出文件已存在，拒绝覆盖：{out_path}")

    path = Path(project_path)
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            meta = inspect_and_validate_db(conn, path)
            payload_json, _, stu_cnt, grp_cnt, has_res, _ = _read_revision_payload_verified(conn, rev)
        finally:
            conn.close()

    # 导出前再校验一次结构完整性
    parsed = parse_json_strict(payload_json)
    validate_snapshot(parsed)

    pretty_text = format_pretty_json(payload_json)
    write_json_exclusive(out_path, pretty_text)

    return {
        "project_id": meta.project_id,
        "exported_rev": rev,
        "output_path": str(out_path),
        "student_count": stu_cnt,
        "group_count": grp_cnt,
        "has_result": bool(has_res),
    }


def restore_revision(
    project_path: str | Path,
    source_rev: int,
    *,
    base_rev: int,
    note: str | None = None,
    _before_commit_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """将第 source_rev 版追加保存为 base_rev + 1 版，所有旧版保持不变。"""
    _validate_target_rev(source_rev)
    _validate_base_rev(base_rev)
    final_note = f"恢复自第 {source_rev} 版" if note is None else note
    if not isinstance(final_note, str):
        raise InvalidFormatError("版本备注 note 必须为字符串")

    path = Path(project_path)
    with inprocess_path_lock(path):
        conn, meta = open_readwrite_validated(path)
        in_tx = False
        try:
            try:
                conn.execute("BEGIN IMMEDIATE")
                in_tx = True
            except sqlite3.OperationalError as exc:
                raise VersionConflictError(
                    f"并发写入冲突：无法获取项目写锁（{exc}），请稍后重试"
                ) from exc

            row = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
            current_rev = int(row[0]) if row and row[0] is not None else 0
            if current_rev != base_rev:
                raise VersionConflictError(
                    f"版本冲突：预期基于第 {base_rev} 版恢复，但项目当前最新已是第 {current_rev} 版，已中止操作"
                )

            payload_json, payload_sha, stu_cnt, grp_cnt, has_res, title = (
                _read_revision_payload_verified(conn, source_rev)
            )
            # 确保被恢复的历史载荷仍满足当前格式校验
            parsed = parse_json_strict(payload_json)
            snapshot = validate_snapshot(parsed)
            _check_session_match(meta, snapshot)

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


def verify_project(project_path: str | Path) -> dict[str, Any]:
    """全面校验 .defense 文件的底层完整性、版本号连续性、SHA-256 摘要及每版内容一致性。"""
    path = Path(project_path)
    with inprocess_path_lock(path):
        conn = open_readonly(path)
        try:
            meta = inspect_and_validate_db(conn, path)

            integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
            if not integrity_rows or integrity_rows[0][0] != "ok":
                details = "; ".join(str(r[0]) for r in integrity_rows[:5])
                raise CorruptedDatabaseError(f"SQLite 全量完整性校验失败：{details}")

            rows = conn.execute(
                """
                SELECT rev, student_count, group_count, has_result, payload_json, payload_sha256
                FROM revisions
                ORDER BY rev ASC
                """
            ).fetchall()

            if not rows:
                raise CorruptedDatabaseError("项目数据库不含任何历史版本记录")

            for expected_rev, (rev, stu_cnt, grp_cnt, has_res, payload_json, stored_sha) in enumerate(
                rows, start=1
            ):
                if int(rev) != expected_rev:
                    raise CorruptedDatabaseError(
                        f"历史版本号不连续：预期第 {expected_rev} 版，实际读取到第 {rev} 版"
                    )
                actual_sha = compute_sha256(str(payload_json))
                if actual_sha != str(stored_sha):
                    raise CorruptedDatabaseError(
                        f"第 {rev} 版内容 SHA-256 摘要校验失败（数据已损坏或被外部篡改）"
                    )
                parsed = parse_json_strict(str(payload_json))
                snap = validate_snapshot(parsed)
                _check_session_match(meta, snap)
                if (
                    snap.student_count != int(stu_cnt)
                    or snap.group_count != int(grp_cnt)
                    or (1 if snap.has_result else 0) != int(has_res)
                ):
                    raise CorruptedDatabaseError(
                        f"第 {rev} 版索引统计字段与实际载荷不一致"
                    )

            latest_rev = int(rows[-1][0])
        finally:
            conn.close()

    return {
        "status": "ok",
        "project_id": meta.project_id,
        "db_format_version": DB_FORMAT_VERSION,
        "schema": meta.schema_version,
        "cohort": meta.cohort,
        "stage": meta.stage,
        "round": meta.round_num,
        "revision_count": latest_rev,
    }


def backup_project(
    project_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    """使用 SQLite 在线一致性备份接口生成独立可跨电脑打开的 .defense 副本。

    备份完成后自动校验副本完整性与版本记录数，绝不覆盖已有目标文件，
    并显式声明副本包含完整历史且未加密。
    """
    src_path = Path(project_path)
    dst_path = Path(output_path)

    if dst_path.exists():
        raise PathExistsError(f"备份目标文件已存在，拒绝覆盖：{dst_path}")

    tmp_path = make_temp_sibling_path(dst_path, suffix=".backup.tmp")
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        with inprocess_path_lock(src_path):
            src_conn = open_readonly(src_path)
            src_meta = inspect_and_validate_db(src_conn, src_path)

            dst_conn = sqlite3.connect(
                str(tmp_path),
                timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
                isolation_level=None,
            )
            dst_conn.execute("PRAGMA journal_mode = DELETE")
            dst_conn.execute("PRAGMA synchronous = FULL")

            # 使用 SQLite 官方在线一致性备份接口，不直接拷贝正在写入的文件
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA journal_mode = DELETE")

            dst_conn.close()
            dst_conn = None
            src_conn.close()
            src_conn = None

        # 对新备份文件执行完整独立性校验（底层完整性、版本连续性、每版 SHA-256 及语义一致性）
        backup_verify = verify_project(tmp_path)
        if backup_verify["project_id"] != src_meta.project_id:
            raise CorruptedDatabaseError("备份自检失败：项目 ID 与源库不一致")

        publish_temp_file_exclusive(tmp_path, dst_path)
    except Exception:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except sqlite3.Error:
                pass
        if src_conn is not None:
            try:
                src_conn.close()
            except sqlite3.Error:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "project_id": backup_verify["project_id"],
        "output_path": str(dst_path),
        "revision_count": backup_verify["revision_count"],
        "includes_full_history": True,
        "encrypted": False,
        "notice": BACKUP_SECURITY_NOTICE,
    }
