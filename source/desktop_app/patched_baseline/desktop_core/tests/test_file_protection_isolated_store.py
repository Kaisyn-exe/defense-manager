"""文件保护候选补丁隔离副本完整存储流程测试。

严格遵守 docs/ROUND-03-REVIEW.md：
1. 不修改仓库内原 project_store/db.py；
2. 将 project_store/ 整体复制到临时隔离目录并应用 desktop_core/patches/project_store_db_publish.patch；
3. 在隔离修复版 project_store 上完整测试：
   - 无硬链接文件系统（模拟 U 盘 FAT32/exFAT）下的 create / save / restore / backup / verify / export 全流程；
   - 独占创建失败（另一进程抢先创建目标文件 -> PathExistsError，原文件零改动）；
   - 底层不支持 O_CREAT|O_EXCL 原子独占创建 -> 明确报错 ProjectStoreError，绝不降级覆盖；
   - 同名文件拒绝覆盖；
   - 复制中途 I/O 中断 -> 残留半成品目标文件与临时文件彻底清理，绝不遗留坏库。
"""

from __future__ import annotations

import errno
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


def _sample_snapshot(title: str = "文件保护隔离测试") -> dict:
    return {
        "schema": 1,
        "meta": {"title": title, "cohort": 2027, "stage": "proposal", "round": 1},
        "input": {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
            ],
            "students": [
                {"id": "000001", "name": "模拟甲", "advisor": "T1"},
                {"id": "000002", "name": "模拟乙", "advisor": "T2", "locked": "G1"},
            ],
        },
        "result": {
            "status": "ok",
            "assignments": {"000001": "G2", "000002": "G1"},
            "moved": [],
            "issues": [],
        },
    }


def _load_isolated_patched_project_store(tmp_root: Path):
    """在已打补丁的第四轮隔离基线中，直接拷贝基线 project_store 并以独立命名空间导入。"""
    baseline_root = Path(__file__).resolve().parents[2]
    iso_parent = tmp_root / "iso_env"
    iso_pkg = iso_parent / "iso_project_store"
    shutil.copytree(
        baseline_root / "project_store",
        iso_pkg,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"),
    )

    sys.path.insert(0, str(iso_parent))
    try:
        pkg = importlib.import_module("iso_project_store")
        db_mod = importlib.import_module("iso_project_store.db")
        err_mod = importlib.import_module("iso_project_store.errors")
        return pkg, db_mod, err_mod
    finally:
        if str(iso_parent) in sys.path:
            sys.path.remove(str(iso_parent))


def _unload_isolated_pkg() -> None:
    for key in list(sys.modules.keys()):
        if key == "iso_project_store" or key.startswith("iso_project_store."):
            del sys.modules[key]


class TestIsolatedPatchedProjectStore(unittest.TestCase):
    """在隔离副本中验证应用文件保护候选补丁后的完整 project_store 行为。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _unload_isolated_pkg()
        self.pkg, self.db_mod, self.err_mod = _load_isolated_patched_project_store(self.root)

    def tearDown(self) -> None:
        _unload_isolated_pkg()
        self._tmp.cleanup()

    def test_full_storage_workflow_without_hardlinks(self) -> None:
        """模拟无硬链接文件系统（U 盘 exFAT/FAT32）：完整 create/save/restore/backup/verify/export 全部成功。"""
        work = self.root / "无硬链接 模拟目录"
        work.mkdir()
        proj = work / "项目.defense"
        bak = work / "副本.defense"
        exp = work / "v2.json"

        def no_link(_src: object, _dst: object) -> None:
            raise OSError(errno.ENOTSUP, "Operation not supported")

        with mock.patch.object(self.db_mod.os, "link", side_effect=no_link):
            c1 = self.pkg.create_project(proj, _sample_snapshot("v1"))
            self.assertEqual(c1["rev"], 1)

            s2 = self.pkg.save_revision(proj, _sample_snapshot("v2"), base_rev=1, note="改标题")
            self.assertEqual(s2["rev"], 2)

            r3 = self.pkg.restore_revision(proj, 1, base_rev=2)
            self.assertEqual(r3["rev"], 3)

            b_info = self.pkg.backup_project(proj, bak)
            self.assertEqual(b_info["revision_count"], 3)

        # 验证备份完整、历史为 3 版、导出精确且无残留临时文件
        self.assertEqual(self.pkg.verify_project(bak)["revision_count"], 3)
        self.pkg.export_revision(bak, 2, exp)
        self.assertEqual(json.loads(exp.read_text(encoding="utf-8"))["meta"]["title"], "v2")
        leftovers = [p.name for p in work.iterdir() if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_exclusive_create_race_and_same_name_rejected_without_leftovers(self) -> None:
        """测试同名文件拒绝及并发抢先创建目标：原文件一字节不变，且临时文件自动清理。"""
        work = self.root / "race_dir"
        work.mkdir()
        proj = work / "origin.defense"
        self.pkg.create_project(proj, _sample_snapshot("origin"))

        # 1) 常规同名文件拒绝
        existing = work / "already.defense"
        existing.write_bytes(b"KEEP_ME")
        with self.assertRaises(self.err_mod.PathExistsError):
            self.pkg.create_project(existing, _sample_snapshot("new"))
        with self.assertRaises(self.err_mod.PathExistsError):
            self.pkg.backup_project(proj, existing)
        self.assertEqual(existing.read_bytes(), b"KEEP_ME")

        # 2) 无硬链接 + 并发另一进程在 os.link 失败瞬间抢先落盘 target
        raced_target = work / "raced_backup.defense"

        def link_fail_with_concurrent_winner(_src: object, dst: object) -> None:
            Path(dst).write_bytes(b"WINNER_FROM_OTHER_PROCESS")
            raise OSError(errno.ENOTSUP, "no link")

        with mock.patch.object(self.db_mod.os, "link", side_effect=link_fail_with_concurrent_winner):
            with self.assertRaises(self.err_mod.PathExistsError):
                self.pkg.backup_project(proj, raced_target)

        self.assertEqual(raced_target.read_bytes(), b"WINNER_FROM_OTHER_PROCESS")
        leftovers = [p.name for p in work.iterdir() if ".tmp" in p.name]
        self.assertEqual(leftovers, [], f"失败后不应残留临时文件：{leftovers}")

    def test_atomic_exclusive_open_unsupported_raises_explicit_error(self) -> None:
        """底层连 O_CREAT|O_EXCL 都无法保证时，明确报错中止，绝不降级覆盖且不留垃圾文件。"""
        work = self.root / "no_oexcl"
        work.mkdir()
        target = work / "target.defense"

        def no_link(_src: object, _dst: object) -> None:
            raise OSError(errno.ENOTSUP, "no link")

        real_open = self.db_mod.os.open

        def no_oexcl(path_arg: object, *args: object, **kwargs: object) -> int:
            if Path(str(path_arg)) == target:
                raise OSError(errno.EOPNOTSUPP, "O_EXCL not supported")
            return real_open(path_arg, *args, **kwargs)

        with (
            mock.patch.object(self.db_mod.os, "link", side_effect=no_link),
            mock.patch.object(self.db_mod.os, "open", side_effect=no_oexcl),
        ):
            with self.assertRaises(self.err_mod.ProjectStoreError) as ctx:
                self.pkg.create_project(target, _sample_snapshot("v1"))
            self.assertIn("不支持原子防覆盖发布", str(ctx.exception))

        self.assertFalse(target.exists())
        self.assertEqual(list(work.iterdir()), [])

    def test_copy_interruption_cleans_up_partial_target_and_temp_files(self) -> None:
        """复制中途发生磁盘中断时，必须彻底清理刚创建的半成品目标文件与临时文件。"""
        work = self.root / "interrupt_dir"
        work.mkdir()
        target = work / "interrupted.defense"

        def no_link(_src: object, _dst: object) -> None:
            raise OSError(errno.ENOTSUP, "no link")

        def interrupted_copy(src_fh, dst_fh, length=None) -> None:
            # 模拟先写入了一部分半成品字节，然后磁盘/U盘拔出报错
            dst_fh.write(src_fh.read(64))
            dst_fh.flush()
            raise OSError(errno.EIO, "模拟复制中途 I/O 中断")

        with (
            mock.patch.object(self.db_mod.os, "link", side_effect=no_link),
            mock.patch.object(self.db_mod.shutil, "copyfileobj", side_effect=interrupted_copy),
        ):
            with self.assertRaises(OSError):
                self.pkg.create_project(target, _sample_snapshot("interrupted"))

        # 目标半成品文件和同目录临时文件必须全部清理干净
        self.assertFalse(target.exists(), "复制中断后不得残留半成品目标文件")
        self.assertEqual(list(work.iterdir()), [], f"复制中断后目录应无任何残留：{list(work.iterdir())}")


if __name__ == "__main__":
    unittest.main()
