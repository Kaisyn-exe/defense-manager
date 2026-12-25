"""独立候选修复方案：消除 project_store/db.py 中 publish_temp_file_exclusive 的并发误覆盖窗口。

重要声明：
- 本文件仅作为第三轮独立候选修复参考，未修改原 project_store/db.py。
- 原模块 project_store/db.py 的并发误覆盖风险仍是已知未修复问题，待下一轮审批后合入。

跨平台（macOS / Windows / Linux）无竞态防覆盖策略：
1. 优先尝试 os.link(tmp_path, target_path)：在 POSIX 与 Windows NTFS 上均为原子“不存在才创建”，
   目标已存在直接抛出 FileExistsError -> PathExistsError。
2. 当文件系统不支持硬链接（如 U 盘 FAT32/exFAT 或受限权限）抛出 OSError 时：
   绝对禁止回退到“exists() 后 os.replace()”（存在 TOCTOU 并发覆盖窗口）！
   改为使用内核级原子独占标志 os.open(target_path, O_WRONLY | O_CREAT | O_EXCL | O_BINARY)：
   - O_CREAT | O_EXCL 在 macOS (APFS/HFS+/exFAT/FAT32)、Windows (NTFS/exFAT/FAT32) 和 Linux
     均为内核原子检查+创建，另一进程哪怕早 1 微秒创建目标文件，也会原子失败抛出 FileExistsError；
   - O_BINARY 在 Windows 上防止文本模式换行转换破坏 SQLite 二进制内容；
   - 写入完毕执行 os.fsync(fd) 后再关闭并删除 tmp_path；若中途失败则删除自己刚创建的半成品目标文件。
3. 若极端文件系统连 O_CREAT | O_EXCL 均不支持（抛出非 FileExistsError 的 OSError），
   明确报错中止，绝不降级为可能覆盖已有文件的 os.replace / os.rename。
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil

from project_store.errors import PathExistsError, ProjectStoreError

_COPY_CHUNK_SIZE = 1024 * 1024  # 1 MiB


def publish_temp_file_exclusive_safe(tmp_path: Path, target_path: Path) -> None:
    """跨平台无竞态独占发布：优先原子硬链接，回退到内核原子 O_CREAT|O_EXCL 拷贝，绝不静默覆盖。"""
    if target_path.exists():
        raise PathExistsError(f"目标文件已存在，拒绝覆盖：{target_path}")

    try:
        os.link(tmp_path, target_path)
    except FileExistsError as exc:
        raise PathExistsError(f"目标文件已存在，拒绝覆盖：{target_path}") from exc
    except OSError:
        # 文件系统不支持硬链接时，严禁使用 os.replace / os.rename，改用内核原子独占创建
        _copy_exclusive_atomic(tmp_path, target_path)
    else:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _copy_exclusive_atomic(tmp_path: Path, target_path: Path) -> None:
    """使用 O_CREAT | O_EXCL（Windows 叠加 O_BINARY）原子创建目标并写入，杜绝并发覆盖。"""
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
