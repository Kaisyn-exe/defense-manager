"""SQLite 数据库底层管理：格式识别、只读探针、防篡改表结构与原子落位。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
from typing import Iterator
import uuid

from .errors import (
    CorruptedDatabaseError,
    PathExistsError,
    ProjectNotFoundError,
    ProjectStoreError,
    UnsupportedDatabaseError,
)

SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"
# ASCII 'DEFS' (Defense Store) 作为 SQLite application_id 显式标识
APP_ID = 0x44454653
DB_FORMAT_TAG = "defense-manager.project_store"
DB_FORMAT_VERSION = 1
DEFAULT_BUSY_TIMEOUT_MS = 5000

# 进程内按规范文件路径分片的锁：避免 POSIX 下同进程多线程 close(fd) 误释 fcntl 文件锁；
# 跨进程并发仍完全依赖 SQLite BEGIN IMMEDIATE 与操作系统文件锁。
_INPROC_LOCKS_GUARD = threading.Lock()
_INPROC_PATH_LOCKS: dict[str, threading.RLock] = {}


@contextmanager
def inprocess_path_lock(path: Path) -> Iterator[None]:
    """协调同一进程内多线程对同一 .defense 文件的连接生命周期。"""
    key = os.path.normcase(str(path.resolve()))
    with _INPROC_LOCKS_GUARD:
        lock = _INPROC_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _INPROC_PATH_LOCKS[key] = lock
    with lock:
        yield


@dataclass(frozen=True)
class ProjectMeta:
    """数据库内固化的项目元信息与场次标识。"""

    project_id: str
    schema_version: int
    cohort: int
    stage: str
    round_num: int
    created_at: str


def _sqlite_uri(path: Path, mode: str) -> str:
    """构造支持中文、空格及特殊字符路径的 SQLite URI。"""
    resolved = path.resolve()
    return f"{resolved.as_uri()}?mode={mode}"


def ensure_existing_file(path: Path) -> None:
    """确认项目文件存在且为普通文件，绝不自动创建空库。"""
    if not path.exists():
        raise ProjectNotFoundError(f"项目文件不存在：{path}")
    if not path.is_file():
        raise ProjectNotFoundError(f"目标路径不是普通文件：{path}")


def check_sqlite_header_readonly(path: Path) -> None:
    """在打开 SQLite 前先以只读方式校验文件头，确保损坏文件原样不动。"""
    ensure_existing_file(path)
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError as exc:
        raise CorruptedDatabaseError(f"无法读取项目文件：{exc}") from exc

    if len(header) < 16 or header != SQLITE_MAGIC_HEADER:
        raise CorruptedDatabaseError(
            f"文件已损坏或不是有效的 SQLite/.defense 项目文件：{path}"
        )


def open_readonly(path: Path) -> sqlite3.Connection:
    """以严格只读模式（mode=ro）打开已有数据库，绝不创建空库或改写原文件。"""
    check_sqlite_header_readonly(path)
    try:
        conn = sqlite3.connect(
            _sqlite_uri(path, "ro"),
            uri=True,
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA query_only = ON")
        return conn
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"无法以只读方式打开项目数据库：{exc}") from exc


def inspect_and_validate_db(conn: sqlite3.Connection, path_label: str | Path) -> ProjectMeta:
    """显式识别数据库格式、版本与底层完整性，返回 ProjectMeta。"""
    try:
        app_id_row = conn.execute("PRAGMA application_id").fetchone()
        user_ver_row = conn.execute("PRAGMA user_version").fetchone()
        check_row = conn.execute("PRAGMA quick_check").fetchone()
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"项目数据库损坏，读取失败：{path_label}（{exc}）") from exc

    if not check_row or check_row[0] != "ok":
        detail = check_row[0] if check_row else "未知错误"
        raise CorruptedDatabaseError(
            f"项目数据库底层完整性校验失败：{path_label}（{detail}）"
        )

    app_id = app_id_row[0] if app_id_row else 0
    user_ver = user_ver_row[0] if user_ver_row else 0

    if app_id != APP_ID:
        raise UnsupportedDatabaseError(
            f"文件不是有效的 .defense 项目数据库（标识不匹配）：{path_label}"
        )

    if user_ver > DB_FORMAT_VERSION:
        raise UnsupportedDatabaseError(
            f"项目文件格式版本过新（文件版本 {user_ver}，当前程序支持版本 {DB_FORMAT_VERSION}），"
            f"已保持原文件不变：{path_label}"
        )
    if user_ver < 1:
        raise CorruptedDatabaseError(
            f"项目文件格式版本号异常（user_version={user_ver}）：{path_label}"
        )

    # 校验核心表存在
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"读取项目表结构失败：{exc}") from exc

    if "project_meta" not in tables or "revisions" not in tables:
        raise CorruptedDatabaseError(
            f"项目数据库缺少核心数据表（project_meta 或 revisions）：{path_label}"
        )

    try:
        row = conn.execute(
            """
            SELECT format_tag, db_format_version, project_id, schema_version,
                   cohort, stage, round, created_at
            FROM project_meta
            WHERE id = 1
            """
        ).fetchone()
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"读取项目元信息失败：{exc}") from exc

    if row is None:
        raise CorruptedDatabaseError(f"项目数据库缺少元信息记录：{path_label}")

    (
        format_tag,
        db_fmt_ver,
        project_id,
        schema_version,
        cohort,
        stage,
        round_num,
        created_at,
    ) = row

    if format_tag != DB_FORMAT_TAG:
        raise UnsupportedDatabaseError(
            f"无法识别的项目格式标记：{format_tag!r}（文件：{path_label}）"
        )
    if not isinstance(db_fmt_ver, int) or db_fmt_ver > DB_FORMAT_VERSION:
        raise UnsupportedDatabaseError(
            f"项目内部格式版本过新（{db_fmt_ver} > {DB_FORMAT_VERSION}），已保持原文件不变"
        )
    if db_fmt_ver < 1:
        raise CorruptedDatabaseError(f"项目内部格式版本异常：{db_fmt_ver}")

    return ProjectMeta(
        project_id=str(project_id),
        schema_version=int(schema_version),
        cohort=int(cohort),
        stage=str(stage),
        round_num=int(round_num),
        created_at=str(created_at),
    )


def open_readwrite_validated(path: Path) -> tuple[sqlite3.Connection, ProjectMeta]:
    """先只读探针确认格式与完整性，再以 mode=rw 打开（绝不改动损坏或新版原文件）。"""
    probe_conn = open_readonly(path)
    try:
        meta = inspect_and_validate_db(probe_conn, path)
    finally:
        probe_conn.close()

    try:
        conn = sqlite3.connect(
            _sqlite_uri(path, "rw"),
            uri=True,
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = FULL")
        return conn, meta
    except sqlite3.DatabaseError as exc:
        raise CorruptedDatabaseError(f"以可写模式打开项目数据库失败：{exc}") from exc


def initialize_new_database(conn: sqlite3.Connection) -> None:
    """在新 SQLite 数据库中初始化 .defense 格式标记、表结构和只追加保护触发器。"""
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA application_id = {APP_ID}")
    conn.execute(f"PRAGMA user_version = {DB_FORMAT_VERSION}")

    conn.executescript(
        """
        CREATE TABLE project_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            format_tag TEXT NOT NULL,
            db_format_version INTEGER NOT NULL,
            project_id TEXT NOT NULL,
            schema_version INTEGER NOT NULL,
            cohort INTEGER NOT NULL,
            stage TEXT NOT NULL,
            round INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE revisions (
            rev INTEGER PRIMARY KEY CHECK (rev >= 1),
            created_at TEXT NOT NULL,
            note TEXT NOT NULL,
            title TEXT NOT NULL,
            student_count INTEGER NOT NULL CHECK (student_count >= 0),
            group_count INTEGER NOT NULL CHECK (group_count >= 1),
            has_result INTEGER NOT NULL CHECK (has_result IN (0, 1)),
            restored_from_rev INTEGER,
            payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        );

        CREATE TRIGGER trg_revisions_no_update
        BEFORE UPDATE ON revisions
        BEGIN
            SELECT RAISE(ABORT, '历史版本只读，禁止修改');
        END;

        CREATE TRIGGER trg_revisions_no_delete
        BEFORE DELETE ON revisions
        BEGIN
            SELECT RAISE(ABORT, '历史版本只读，禁止删除');
        END;

        CREATE TRIGGER trg_project_meta_no_update
        BEFORE UPDATE ON project_meta
        BEGIN
            SELECT RAISE(ABORT, '项目场次与标识不可修改');
        END;

        CREATE TRIGGER trg_project_meta_no_delete
        BEFORE DELETE ON project_meta
        BEGIN
            SELECT RAISE(ABORT, '项目元信息禁止删除');
        END;
        """
    )


def make_temp_sibling_path(target_path: Path, suffix: str = ".tmp") -> Path:
    """在目标路径同目录下生成唯一临时文件路径，确保后续同文件系统原子落位。"""
    parent = target_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:12]
    fd, raw_tmp = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=f".{token}{suffix}",
        dir=str(parent),
    )
    os.close(fd)
    return Path(raw_tmp)


_COPY_CHUNK_SIZE = 1024 * 1024


def _copy_exclusive_atomic(tmp_path: Path, target_path: Path) -> None:
    """在不支持硬链接的文件系统上使用内核原子 O_CREAT|O_EXCL 创建目标并流式拷贝。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        dst_fd = os.open(str(target_path), flags, 0o600)
    except FileExistsError as exc:
        raise PathExistsError(f"目标文件已存在，拒绝覆盖：{target_path}") from exc
    except OSError as exc:
        raise ProjectStoreError(
            f"当前文件系统不支持原子防覆盖发布，为保护已有文件已中止写入：{target_path}（{exc}）"
        ) from exc

    created_by_us = True
    try:
        with os.fdopen(dst_fd, "wb") as dst_fh, tmp_path.open("rb") as src_fh:
            shutil.copyfileobj(src_fh, dst_fh, length=_COPY_CHUNK_SIZE)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        created_by_us = False
    except Exception:
        if created_by_us:
            try:
                target_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass


def publish_temp_file_exclusive(tmp_path: Path, target_path: Path) -> None:
    """将临时文件独占发布到目标路径，目标已存在时严格拒绝覆盖并清理临时文件。"""
    if target_path.exists():
        raise PathExistsError(f"目标文件已存在，拒绝覆盖：{target_path}")
    try:
        # os.link 在目标存在时直接抛 FileExistsError，具备原子防覆盖保证
        os.link(tmp_path, target_path)
    except FileExistsError as exc:
        raise PathExistsError(f"目标文件已存在，拒绝覆盖：{target_path}") from exc
    except OSError:
        # 严禁降级为“exists() 后 os.replace()”的竞态路径，改用内核原子 O_CREAT|O_EXCL 独占创建
        _copy_exclusive_atomic(tmp_path, target_path)
    else:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
