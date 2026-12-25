"""第七轮独立结果批次与教师决策快照版本化存储层（result_flow_revisions）。

核心存储保证（含 ROUND-07-REVIEW 跨窗口/跨进程一致性与事务原子恢复）：
1. 现有 `revisions.payload_json` 中的 `result.assignments` 严禁混入任何成绩、评语或决策；
2. 独立扩展表 `result_flow_revisions` 为严格只追加表（带禁止 UPDATE/DELETE 触发器 + 独立 SHA-256），
   每条批次显式外键绑定到 `bound_grouping_rev`（所属已保存且通过校验的分组版本）；
3. 旧版只读兼容项目（无 `college_ext_revisions`）只读打开，严禁原地建表或追加写入；
4. 跨窗口/跨进程一致性门禁（`project_cross_process_lock` + `verify_disk_consistency`）：
   - 核对磁盘项目 ID、最新分组版本、最新结果批次、绑定关系与 `payload_sha256`；
   - 拦截任何因其他窗口或进程更新导致的过期导出或过期子项目创建；
5. 恢复历史版本（`restore_college_revision_with_results`）：
   - 在单个 `BEGIN IMMEDIATE` 事务内原子写入恢复后的分组版本、学院规则快照及对应的结果批次快照；
   - 无结果的旧版本恢复绝不串入新成绩；失败完整回滚不留半份数据。
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any, Iterator

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from project_store.db import (  # noqa: E402
    inprocess_path_lock,
    inspect_and_validate_db,
    open_readonly,
    open_readwrite_validated,
)
from project_store.errors import (  # noqa: E402
    CorruptedDatabaseError,
    InvalidFormatError,
    ProjectStoreError,
    VersionConflictError,
)
from project_store.schema import compute_sha256, parse_json_strict  # noqa: E402

from ..college_rules.models import CollegeRulesConfig  # noqa: E402
from ..college_rules.storage import (  # noqa: E402
    LegacyProjectReadOnlyError,
    _has_college_ext_table,
    _read_and_validate_restore_source,
    _validate_college_result_for_write,
    read_college_revision,
)
from .models import (  # noqa: E402
    DECISION_PARTICIPATE,
    ResultFlowState,
    utc_now_iso,
)


class StaleDiskStateError(VersionConflictError):
    """磁盘上的项目身份、分组版本或结果批次已被其他窗口/进程更新，禁止基于过期快照继续发布或建项。"""


def _canonical_json(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _compute_grouping_fingerprint_from_dicts(
    snapshot_dict: dict[str, Any],
    college_cfg: CollegeRulesConfig | None,
) -> str:
    payload = {
        "snapshot": snapshot_dict,
        "college": college_cfg.to_dict() if college_cfg is not None else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _lock_file_for_project(project_path: Path) -> Path:
    resolved = project_path.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    lock_dir = Path(tempfile.gettempdir())
    return lock_dir / f".defense_mgr_{digest}.lock"


_THREAD_LOCK_STATE = threading.local()


def _thread_held_locks() -> dict[tuple[str, bool], int]:
    held = getattr(_THREAD_LOCK_STATE, "held", None)
    if held is None:
        held = {}
        _THREAD_LOCK_STATE.held = held
    return held


@contextmanager
def project_cross_process_lock(
    project_path: str | Path,
    *,
    timeout_sec: float = 15.0,
    force_atomic_fallback: bool = False,
) -> Iterator[None]:
    """跨线程 + 跨平台（macOS/Linux fcntl + Windows msvcrt + 通用原子 O_CREAT|O_EXCL 兜底）可重入互斥锁。

    始终使用临时目录中的独立锁文件，绝不触碰原 .defense 文件任何字节；
    同一线程对同一规范路径支持安全重入，不同线程与不同进程严格串行互斥；
    同时各关键业务路径仍保留磁盘版本/批次/哈希双重核验，不将文件锁作为唯一并发防线。
    """
    path = Path(project_path)
    lock_file = _lock_file_for_project(path)
    lock_key = (str(lock_file), bool(force_atomic_fallback))
    held = _thread_held_locks()
    if held.get(lock_key, 0) > 0:
        held[lock_key] += 1
        try:
            yield
        finally:
            held[lock_key] -= 1
            if held[lock_key] <= 0:
                held.pop(lock_key, None)
        return

    with inprocess_path_lock(path):
        # 1) POSIX fcntl 锁
        if not force_atomic_fallback and _fcntl is not None:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                _fcntl.flock(fd, _fcntl.LOCK_EX)
                held[lock_key] = 1
                try:
                    yield
                finally:
                    held.pop(lock_key, None)
            finally:
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
                finally:
                    os.close(fd)
            return

        # 2) Windows msvcrt 字节范围文件锁（跨进程有效）
        if not force_atomic_fallback and _msvcrt is not None:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
            locked = False
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"1")
                os.lseek(fd, 0, os.SEEK_SET)
                deadline = time.monotonic() + timeout_sec
                while True:
                    try:
                        _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise VersionConflictError("并发写入冲突：等待跨进程文件锁超时")
                        time.sleep(0.03)
                held[lock_key] = 1
                try:
                    yield
                finally:
                    held.pop(lock_key, None)
            finally:
                try:
                    if locked:
                        os.lseek(fd, 0, os.SEEK_SET)
                        _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)
            return

        # 3) 跨平台原子独占文件锁兜底（O_CREAT | O_EXCL）
        atomic_lock = lock_file.with_suffix(".alock")
        deadline = time.monotonic() + timeout_sec
        acquired_fd: int | None = None
        while True:
            try:
                acquired_fd = os.open(str(atomic_lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(acquired_fd, f"{os.getpid()}:{time.time():.3f}".encode("ascii"))
                os.close(acquired_fd)
                acquired_fd = None
                break
            except FileExistsError:
                # 清理超过 120 秒的遗留陈旧锁文件
                try:
                    if time.time() - atomic_lock.stat().st_mtime > 120.0:
                        atomic_lock.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise VersionConflictError("并发写入冲突：等待跨进程原子文件锁超时")
                time.sleep(0.03)
        try:
            held[lock_key] = 1
            try:
                yield
            finally:
                held.pop(lock_key, None)
        finally:
            try:
                atomic_lock.unlink(missing_ok=True)
            except OSError:
                pass


def has_result_flow_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='result_flow_revisions'"
    ).fetchone()
    return row is not None


def _ensure_result_flow_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS result_flow_revisions (
            batch_rev INTEGER PRIMARY KEY CHECK (batch_rev >= 1),
            bound_grouping_rev INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            note TEXT NOT NULL,
            source_count INTEGER NOT NULL,
            confirmed_count INTEGER NOT NULL,
            published_count INTEGER NOT NULL,
            next_round_yes_count INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            FOREIGN KEY (bound_grouping_rev) REFERENCES revisions(rev)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_result_flow_bound_rev
            ON result_flow_revisions(bound_grouping_rev, batch_rev)
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_result_flow_no_update
        BEFORE UPDATE ON result_flow_revisions
        BEGIN
            SELECT RAISE(ABORT, 'result_flow_revisions table is append-only');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_result_flow_no_delete
        BEFORE DELETE ON result_flow_revisions
        BEGIN
            SELECT RAISE(ABORT, 'result_flow_revisions table is append-only');
        END
        """
    )


def verify_result_flow_table(conn: sqlite3.Connection) -> dict[str, Any]:
    """在只读连接上校验 result_flow_revisions 表（若存在）全部记录的哈希与外键完整性。"""
    if not has_result_flow_table(conn):
        return {"has_table": False, "batch_count": 0}

    rev_rows = {int(r[0]) for r in conn.execute("SELECT rev FROM revisions").fetchall()}
    rows = conn.execute(
        """
        SELECT batch_rev, bound_grouping_rev, payload_json, payload_sha256
        FROM result_flow_revisions
        ORDER BY batch_rev ASC
        """
    ).fetchall()
    for b_rev, g_rev, p_json, p_sha in rows:
        if int(g_rev) not in rev_rows:
            raise CorruptedDatabaseError(
                f"结果批次第 {b_rev} 版绑定了不存在的分组版本第 {g_rev} 版"
            )
        if compute_sha256(p_json) != p_sha:
            raise CorruptedDatabaseError(
                f"结果批次第 {b_rev} 版 SHA-256 校验失败，数据可能已损坏"
            )
        parsed = parse_json_strict(p_json)
        if not isinstance(parsed, dict) or int(parsed.get("bound_grouping_rev") or 0) != int(g_rev):
            raise CorruptedDatabaseError(
                f"结果批次第 {b_rev} 版内部 bound_grouping_rev 元数据不一致"
            )
    return {"has_table": True, "batch_count": len(rows)}


def read_result_flow_state(
    project_path: str | Path,
    *,
    grouping_rev: int | None = None,
    batch_rev: int | None = None,
) -> dict[str, Any]:
    """只读加载指定分组版本或指定批次号对应的结果流快照（旧库不建表、不修改）。"""
    path = Path(project_path)
    conn = open_readonly(path)
    try:
        inspect_and_validate_db(conn, path)
        if not has_result_flow_table(conn):
            return {
                "has_table": False,
                "latest_batch_rev": 0,
                "matched_batch_rev": 0,
                "bound_grouping_rev": grouping_rev or 0,
                "payload_sha256": "",
                "state": None,
                "batches": [],
            }

        max_row = conn.execute("SELECT MAX(batch_rev) FROM result_flow_revisions").fetchone()
        latest_batch_rev = int(max_row[0]) if max_row and max_row[0] is not None else 0

        list_rows = conn.execute(
            """
            SELECT batch_rev, bound_grouping_rev, created_at, note,
                   source_count, confirmed_count, published_count, next_round_yes_count
            FROM result_flow_revisions
            ORDER BY batch_rev DESC
            """
        ).fetchall()
        batches = [
            {
                "batch_rev": int(r[0]),
                "bound_grouping_rev": int(r[1]),
                "created_at": str(r[2]),
                "note": str(r[3]),
                "source_count": int(r[4]),
                "confirmed_count": int(r[5]),
                "published_count": int(r[6]),
                "next_round_yes_count": int(r[7]),
            }
            for r in list_rows
        ]

        if batch_rev is not None:
            row = conn.execute(
                """
                SELECT batch_rev, bound_grouping_rev, created_at, note, payload_json, payload_sha256
                FROM result_flow_revisions
                WHERE batch_rev = ?
                """,
                (int(batch_rev),),
            ).fetchone()
        elif grouping_rev is not None:
            row = conn.execute(
                """
                SELECT batch_rev, bound_grouping_rev, created_at, note, payload_json, payload_sha256
                FROM result_flow_revisions
                WHERE bound_grouping_rev = ?
                ORDER BY batch_rev DESC
                LIMIT 1
                """,
                (int(grouping_rev),),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT batch_rev, bound_grouping_rev, created_at, note, payload_json, payload_sha256
                FROM result_flow_revisions
                ORDER BY batch_rev DESC
                LIMIT 1
                """
            ).fetchone()

        if row is None:
            return {
                "has_table": True,
                "latest_batch_rev": latest_batch_rev,
                "matched_batch_rev": 0,
                "bound_grouping_rev": grouping_rev or 0,
                "payload_sha256": "",
                "state": None,
                "batches": batches,
            }

        b_rev, g_rev, created_at, note, p_json, p_sha = row
        if compute_sha256(p_json) != p_sha:
            raise CorruptedDatabaseError(f"结果批次第 {b_rev} 版 SHA-256 校验失败")
        parsed = parse_json_strict(p_json)
        rf_state = ResultFlowState.from_dict(parsed)
        return {
            "has_table": True,
            "latest_batch_rev": latest_batch_rev,
            "matched_batch_rev": int(b_rev),
            "bound_grouping_rev": int(g_rev),
            "created_at": str(created_at),
            "note": str(note),
            "payload_sha256": str(p_sha),
            "state": rf_state,
            "batches": batches,
        }
    finally:
        conn.close()


def verify_disk_consistency(
    project_path: str | Path,
    *,
    expected_project_id: str | None,
    expected_grouping_rev: int,
    expected_batch_rev: int,
    expected_matched_batch_rev: int | None = None,
    expected_batch_sha256: str | None = None,
) -> dict[str, Any]:
    """只读核验磁盘上的真实项目身份、最新分组版本、最新结果批次与绑定哈希是否与当前窗口一致。"""
    path = Path(project_path)
    if not path.is_file():
        return {
            "ok": False,
            "error_code": "PROJECT_FILE_MISSING",
            "message": f"项目文件已不存在或被移动：{path}",
        }
    conn = open_readonly(path)
    try:
        meta = inspect_and_validate_db(conn, path)
        disk_pid = str(meta.project_id)
        if expected_project_id and disk_pid != str(expected_project_id):
            return {
                "ok": False,
                "error_code": "STALE_DISK_STATE",
                "message": "磁盘上的项目文件已被替换为另一项目，已拦截本次操作，请重新打开核对。",
                "details": {"expected_project_id": expected_project_id, "disk_project_id": disk_pid},
            }

        rev_row = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
        disk_latest_rev = int(rev_row[0]) if rev_row and rev_row[0] is not None else 0
        if disk_latest_rev != int(expected_grouping_rev):
            return {
                "ok": False,
                "error_code": "STALE_DISK_STATE",
                "message": (
                    f"磁盘项目分组版本已被其他窗口或进程更新（当前窗口为第 {expected_grouping_rev} 版，"
                    f"磁盘最新为第 {disk_latest_rev} 版）。已拦截过期操作，请先重新载入核对。"
                ),
                "details": {
                    "expected_grouping_rev": int(expected_grouping_rev),
                    "disk_latest_rev": disk_latest_rev,
                },
            }

        disk_latest_batch = 0
        disk_matched_batch = 0
        disk_batch_sha = ""
        disk_rf_state: ResultFlowState | None = None
        if has_result_flow_table(conn):
            b_row = conn.execute("SELECT MAX(batch_rev) FROM result_flow_revisions").fetchone()
            disk_latest_batch = int(b_row[0]) if b_row and b_row[0] is not None else 0

            m_row = conn.execute(
                """
                SELECT batch_rev, bound_grouping_rev, payload_json, payload_sha256
                FROM result_flow_revisions
                WHERE bound_grouping_rev = ?
                ORDER BY batch_rev DESC
                LIMIT 1
                """,
                (disk_latest_rev,),
            ).fetchone()
            if m_row is not None:
                m_brev, m_grev, p_json, p_sha = m_row
                if compute_sha256(str(p_json)) != str(p_sha):
                    raise CorruptedDatabaseError(f"磁盘结果批次第 {m_brev} 版 SHA-256 校验失败")
                disk_matched_batch = int(m_brev)
                disk_batch_sha = str(p_sha)
                disk_rf_state = ResultFlowState.from_dict(parse_json_strict(str(p_json)))

        if disk_latest_batch != int(expected_batch_rev):
            return {
                "ok": False,
                "error_code": "STALE_DISK_STATE",
                "message": (
                    f"磁盘答辩结果或授权状态已被其他窗口或进程更新（当前窗口为第 {expected_batch_rev} 批，"
                    f"磁盘最新为第 {disk_latest_batch} 批）。已拦截过期操作，请先重新载入核对。"
                ),
                "details": {
                    "expected_batch_rev": int(expected_batch_rev),
                    "disk_latest_batch_rev": disk_latest_batch,
                },
            }

        if expected_matched_batch_rev is not None and disk_matched_batch != int(expected_matched_batch_rev):
            return {
                "ok": False,
                "error_code": "STALE_DISK_STATE",
                "message": "当前分组版本绑定的结果批次已与磁盘不一致，请重新载入核对。",
                "details": {
                    "expected_matched_batch_rev": int(expected_matched_batch_rev),
                    "disk_matched_batch_rev": disk_matched_batch,
                },
            }

        if expected_batch_sha256 is not None and disk_batch_sha != str(expected_batch_sha256):
            return {
                "ok": False,
                "error_code": "STALE_DISK_STATE",
                "message": "磁盘结果批次内容哈希已发生变化，已拦截过期操作，请先重新载入核对。",
            }

        return {
            "ok": True,
            "disk_project_id": disk_pid,
            "disk_latest_rev": disk_latest_rev,
            "disk_latest_batch_rev": disk_latest_batch,
            "disk_matched_batch_rev": disk_matched_batch,
            "disk_batch_sha256": disk_batch_sha,
            "disk_result_state": disk_rf_state,
        }
    except ProjectStoreError as exc:
        return {"ok": False, "error_code": "DISK_VERIFY_FAILED", "message": str(exc)}
    finally:
        conn.close()


def save_result_flow_batch(
    project_path: str | Path,
    state: ResultFlowState,
    *,
    expected_grouping_rev: int,
    expected_batch_rev: int,
    note: str = "",
    _before_commit_hook: Any = None,
) -> dict[str, Any]:
    """在跨进程锁 + 单个 BEGIN IMMEDIATE 事务内原子追加保存新结果批次，严格校验分组版本与批次乐观锁。"""
    if not isinstance(expected_grouping_rev, int) or isinstance(expected_grouping_rev, bool) or expected_grouping_rev < 1:
        raise InvalidFormatError("目标分组版本号必须为正整数")
    if not isinstance(expected_batch_rev, int) or isinstance(expected_batch_rev, bool) or expected_batch_rev < 0:
        raise InvalidFormatError("基准结果批次号必须为非负整数")

    path = Path(project_path)
    with project_cross_process_lock(path):
        # 阶段一：严格只读探针校验（拒绝时绝不打开写句柄、绝不建表、字节零变动）
        ro_conn = open_readonly(path)
        try:
            inspect_and_validate_db(ro_conn, path)
            if not _has_college_ext_table(ro_conn):
                raise LegacyProjectReadOnlyError(
                    "旧版只读兼容项目禁止原地写入答辩结果，请先另存为学院项目。"
                )

            rev_row = ro_conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
            latest_rev = int(rev_row[0]) if rev_row and rev_row[0] is not None else 0
            if latest_rev != expected_grouping_rev:
                raise VersionConflictError(
                    f"分组版本冲突：预期绑定第 {expected_grouping_rev} 版，但项目当前最新分组已是第 {latest_rev} 版"
                )

            if has_result_flow_table(ro_conn):
                b_row = ro_conn.execute("SELECT MAX(batch_rev) FROM result_flow_revisions").fetchone()
                cur_batch_rev = int(b_row[0]) if b_row and b_row[0] is not None else 0
            else:
                cur_batch_rev = 0
            if cur_batch_rev != expected_batch_rev:
                raise VersionConflictError(
                    f"结果批次版本冲突：预期基于第 {expected_batch_rev} 批保存，但当前最新已是第 {cur_batch_rev} 批"
                )
        finally:
            ro_conn.close()

        # 校验目标分组版本存在有效分组且通过学院规则与通用审计
        loaded = read_college_revision(path, rev=expected_grouping_rev)
        snap = loaded["snapshot"]
        cfg = loaded["college_config"]
        if cfg is None:
            raise LegacyProjectReadOnlyError("当前版本缺少学院规则配置，禁止写入答辩结果")
        if not snap.get("result") or not snap["result"].get("assignments"):
            raise InvalidFormatError("当前已保存分组版本尚未生成有效排组结果，禁止录入或保存答辩结果")
        _validate_college_result_for_write(snap, cfg, is_restore=False)

        # 规范化 state 绑定字段并序列化
        state.bound_grouping_rev = int(expected_grouping_rev)
        payload_dict = state.to_dict()
        payload_json = _canonical_json(payload_dict)
        payload_sha = compute_sha256(payload_json)

        confirmed_cnt = sum(1 for d in state.decisions.values() if d.result_confirmed)
        published_cnt = sum(1 for d in state.decisions.values() if d.publish_authorized)
        yes_cnt = sum(
            1 for d in state.decisions.values() if d.next_round_decision == DECISION_PARTICIPATE
        )
        new_batch_rev = cur_batch_rev + 1
        created_at = utc_now_iso()

        # 阶段二：原子写事务（建表与写入同一事务，失败完整回滚不留半成品）
        conn, _meta = open_readwrite_validated(path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _ensure_result_flow_table(conn)
                # 事务内二次锁校验
                r2 = conn.execute("SELECT MAX(rev) FROM revisions").fetchone()
                if int(r2[0]) != expected_grouping_rev:
                    raise VersionConflictError("并发分组版本冲突，已中止保存结果批次")
                b2 = conn.execute("SELECT MAX(batch_rev) FROM result_flow_revisions").fetchone()
                cur_b2 = int(b2[0]) if b2 and b2[0] is not None else 0
                if cur_b2 != expected_batch_rev:
                    raise VersionConflictError("并发结果批次冲突，已中止保存结果批次")

                conn.execute(
                    """
                    INSERT INTO result_flow_revisions (
                        batch_rev, bound_grouping_rev, created_at, note,
                        source_count, confirmed_count, published_count, next_round_yes_count,
                        payload_json, payload_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_batch_rev,
                        int(expected_grouping_rev),
                        created_at,
                        str(note or ""),
                        len(state.sources),
                        confirmed_cnt,
                        published_cnt,
                        yes_cnt,
                        payload_json,
                        payload_sha,
                    ),
                )
                if _before_commit_hook is not None:
                    _before_commit_hook()
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

        return {
            "batch_rev": new_batch_rev,
            "bound_grouping_rev": int(expected_grouping_rev),
            "created_at": created_at,
            "note": str(note or ""),
            "payload_sha256": payload_sha,
            "source_count": len(state.sources),
            "confirmed_count": confirmed_cnt,
            "published_count": published_cnt,
            "next_round_yes_count": yes_cnt,
        }


def restore_college_revision_with_results(
    project_path: str | Path,
    source_rev: int,
    *,
    base_rev: int,
    note: str | None = None,
    _before_commit_hook: Any = None,
) -> dict[str, Any]:
    """在同一个 BEGIN IMMEDIATE 事务中原子恢复分组版本 + 学院配置 + 该历史版本绑定的结果批次快照。

    核心保证：
    1. 严格先只读核验，拦截旧版写入、不合规历史版本与缺配置退化（拒绝时原文件字节零改动）；
    2. 若 source_rev 绑定有结果批次，在同一事务内将其深拷贝重新绑定到 next_rev 并追加写入
       result_flow_revisions（含重算指纹与 SHA-256），关闭重开与备份恢复均 100% 持久一致；
    3. 若 source_rev 是无结果的旧分组版本（未绑定结果批次），绝不写入结果批次，避免新成绩串入无结果旧版；
    4. 事务失败完整回滚，不留半份分组版本或孤立结果批次。
    """
    if not isinstance(base_rev, int) or isinstance(base_rev, bool) or base_rev < 1:
        raise InvalidFormatError(f"基准版本号 base_rev 必须为正整数（当前：{base_rev!r}）")
    if not isinstance(source_rev, int) or isinstance(source_rev, bool) or source_rev < 1:
        raise InvalidFormatError(f"目标恢复版本号 source_rev 必须为正整数（当前：{source_rev!r}）")

    final_note = f"恢复自第 {source_rev} 版" if note is None else note
    path = Path(project_path)
    with project_cross_process_lock(path):
        # 第一阶段：严格只读探针全量核验
        ro_conn = open_readonly(path)
        try:
            ro_meta = inspect_and_validate_db(ro_conn, path)
            _read_and_validate_restore_source(ro_conn, ro_meta, source_rev, base_rev)
        finally:
            ro_conn.close()

        # 第二阶段：单个原子事务持久化恢复分组 + 学院规则 + 对应结果快照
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
            parsed_snap = parse_json_strict(payload_json)
            src_cfg = CollegeRulesConfig.from_dict(parse_json_strict(str(ext_row[2])))

            next_rev = base_rev + 1
            created_at = utc_now_iso()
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

            restored_batch_rev = 0
            restored_source_batch_rev = 0
            if has_result_flow_table(conn):
                src_rf_row = conn.execute(
                    """
                    SELECT batch_rev, payload_json, payload_sha256
                    FROM result_flow_revisions
                    WHERE bound_grouping_rev = ?
                    ORDER BY batch_rev DESC
                    LIMIT 1
                    """,
                    (int(source_rev),),
                ).fetchone()
                if src_rf_row is not None and has_res == 1:
                    s_brev, s_pjson, s_psha = src_rf_row
                    if compute_sha256(str(s_pjson)) != str(s_psha):
                        raise CorruptedDatabaseError(f"历史结果批次第 {s_brev} 版 SHA-256 校验失败")
                    rf_obj = ResultFlowState.from_dict(parse_json_strict(str(s_pjson)))
                    rf_obj.bound_grouping_rev = next_rev
                    rf_obj.bound_grouping_fingerprint = _compute_grouping_fingerprint_from_dicts(
                        parsed_snap, src_cfg
                    )
                    new_rf_json = _canonical_json(rf_obj.to_dict())
                    new_rf_sha = compute_sha256(new_rf_json)

                    max_b = conn.execute("SELECT MAX(batch_rev) FROM result_flow_revisions").fetchone()
                    cur_max_b = int(max_b[0]) if max_b and max_b[0] is not None else 0
                    restored_batch_rev = cur_max_b + 1
                    restored_source_batch_rev = int(s_brev)

                    confirmed_cnt = sum(1 for d in rf_obj.decisions.values() if d.result_confirmed)
                    published_cnt = sum(1 for d in rf_obj.decisions.values() if d.publish_authorized)
                    yes_cnt = sum(
                        1 for d in rf_obj.decisions.values() if d.next_round_decision == DECISION_PARTICIPATE
                    )
                    conn.execute(
                        """
                        INSERT INTO result_flow_revisions (
                            batch_rev, bound_grouping_rev, created_at, note,
                            source_count, confirmed_count, published_count, next_round_yes_count,
                            payload_json, payload_sha256
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            restored_batch_rev,
                            next_rev,
                            created_at,
                            f"随恢复第 {source_rev} 版同步恢复自第 {s_brev} 批结果快照",
                            len(rf_obj.sources),
                            confirmed_cnt,
                            published_cnt,
                            yes_cnt,
                            new_rf_json,
                            new_rf_sha,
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
        "rev": next_rev,
        "restored_from_rev": source_rev,
        "created_at": created_at,
        "note": final_note,
        "restored_result_batch_rev": restored_batch_rev,
        "restored_source_batch_rev": restored_source_batch_rev,
    }
