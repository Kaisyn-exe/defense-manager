"""文件保护隔离复现测试：验证 project_store/db.py 并发误覆盖窗口与独立候选修复方案。

严格遵守 docs/ROUND-03.md 要求：
1. 本轮不修改 project_store/db.py，原模块并发覆盖窗口仍属已知未修复问题；
2. 复现测试用 mock 模拟 os.link 失败 + 另一进程抢先创建目标文件，并拦截实际 os.replace 禁止真正覆盖；
3. 同步验证 desktop_core/file_protection_candidate.py 的跨平台 O_CREAT|O_EXCL 候选方案
   在完全相同的竞态下能够 100% 拒绝覆盖、保护抢先创建的目标文件一字节不变，
   且当底层连原子独占创建也无法保证时明确报错，绝不静默降级覆盖。
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from project_store import db as orig_db
from project_store.errors import PathExistsError, ProjectStoreError

from desktop_core.file_protection_candidate import publish_temp_file_exclusive_safe


class TestFileProtectionReproAndCandidate(unittest.TestCase):
    """隔离复现 project_store/db.py 的 TOCTOU 覆盖窗口，并验证候选修复方案。"""

    def test_reproduce_project_store_toctou_without_actual_overwrite(self) -> None:
        """隔离基线已应用补丁后的正向防回归验证：竞态下原子抛出 PathExistsError，绝不调用 os.replace。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tmp_file = root / "source.tmp"
            target_file = root / "target.defense"
            tmp_file.write_bytes(b"NEW_TEMP_DATA")

            replace_called = False

            def fake_link_with_race(_src: object, _dst: object) -> None:
                # 模拟：os.link 不支持硬链接的同时，另一进程抢先落盘 target_file
                target_file.write_bytes(b"OTHER_PROCESS_CREATED_FIRST")
                raise OSError(errno.ENOTSUP, "硬链接不被当前文件系统支持（模拟 U 盘 exFAT/FAT32）")

            def forbid_replace(_src: object, _dst: object) -> None:
                nonlocal replace_called
                replace_called = True
                raise AssertionError("修复后的 publish_temp_file_exclusive 绝不应调用 os.replace")

            with (
                mock.patch.object(orig_db.os, "link", side_effect=fake_link_with_race),
                mock.patch.object(orig_db.os, "replace", side_effect=forbid_replace),
            ):
                with self.assertRaises(PathExistsError):
                    orig_db.publish_temp_file_exclusive(tmp_file, target_file)

            self.assertFalse(replace_called)
            self.assertEqual(target_file.read_bytes(), b"OTHER_PROCESS_CREATED_FIRST")
            self.assertTrue(tmp_file.exists())

    def test_candidate_fix_blocks_race_atomically_with_o_excl(self) -> None:
        """在完全相同的竞态场景下，候选方案通过 O_CREAT|O_EXCL 原子拒绝覆盖，原文件纹丝不动。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tmp_file = root / "source.tmp"
            target_file = root / "target.defense"
            tmp_file.write_bytes(b"NEW_TEMP_DATA")

            def fake_link_with_race(_src: object, _dst: object) -> None:
                # 模拟：os.link 刚报错不支持硬链接的同时，另一进程抢先创建了目标文件！
                target_file.write_bytes(b"OTHER_PROCESS_CREATED_FIRST")
                raise OSError(errno.ENOTSUP, "Operation not supported")

            with mock.patch("desktop_core.file_protection_candidate.os.link", side_effect=fake_link_with_race):
                with self.assertRaises(PathExistsError):
                    publish_temp_file_exclusive_safe(tmp_file, target_file)

            # 另一进程抢先创建的文件 100% 完好无损
            self.assertEqual(target_file.read_bytes(), b"OTHER_PROCESS_CREATED_FIRST")
            self.assertTrue(tmp_file.exists())

    def test_candidate_fix_succeeds_when_link_unsupported_and_target_absent(self) -> None:
        """当硬链接不支持且目标确实不存在时，候选方案安全完成二进制拷贝并清理临时文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tmp_file = root / "source.tmp"
            target_file = root / "target.defense"
            # 包含二进制字节与换行符，验证二进制模式不损坏内容
            payload = b"SQLite format 3\x00\x01\r\n\n\xff\x00PAYLOAD"
            tmp_file.write_bytes(payload)

            def fake_link(_src: object, _dst: object) -> None:
                raise OSError(errno.ENOTSUP, "Operation not supported")

            with mock.patch("desktop_core.file_protection_candidate.os.link", side_effect=fake_link):
                publish_temp_file_exclusive_safe(tmp_file, target_file)

            self.assertEqual(target_file.read_bytes(), payload)
            self.assertFalse(tmp_file.exists())

    def test_candidate_fix_explicitly_errors_when_atomic_create_unavailable(self) -> None:
        """当底层文件系统连 O_CREAT|O_EXCL 都无法保证时，明确报错中止，绝不降级到 os.replace。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tmp_file = root / "source.tmp"
            target_file = root / "target.defense"
            tmp_file.write_bytes(b"DATA")

            def fake_link(_src: object, _dst: object) -> None:
                raise OSError(errno.ENOTSUP, "no link")

            def fake_open(*_args: object, **_kwargs: object) -> int:
                raise OSError(errno.EOPNOTSUPP, "O_EXCL unsupported")

            with (
                mock.patch("desktop_core.file_protection_candidate.os.link", side_effect=fake_link),
                mock.patch("desktop_core.file_protection_candidate.os.open", side_effect=fake_open),
            ):
                with self.assertRaises(ProjectStoreError) as ctx:
                    publish_temp_file_exclusive_safe(tmp_file, target_file)
                self.assertIn("不支持原子防覆盖发布", str(ctx.exception))
            self.assertFalse(target_file.exists())


if __name__ == "__main__":
    unittest.main()
