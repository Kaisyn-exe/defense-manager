"""python -m desktop_core.demo DIR 端到端测试（中文空格路径、拒绝已存在目录、无名单统计核对）。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class TestDemoCLI(unittest.TestCase):
    """验证演示命令在 519/15 与 58/3 两套规模下的真实端到端行为。"""

    def test_demo_cli_chinese_space_path_and_refuse_existing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            dest = Path(root) / "第三轮 演示输出 中文目录"

            proc = subprocess.run(
                [sys.executable, "-m", "desktop_core.demo", str(dest)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue((dest / "summary.json").is_file())

            # 校验输出与 summary.json 绝不含学生姓名或学号明细
            summary_raw = (dest / "summary.json").read_text(encoding="utf-8")
            self.assertNotIn("模拟学生1", summary_raw)
            self.assertNotIn("000001", summary_raw)
            self.assertNotIn("模拟学生1", proc.stdout)
            self.assertNotIn("000001", proc.stdout)

            summary = json.loads(summary_raw)
            self.assertEqual(summary["status"], "ok")
            self.assertIn("验证用单表", summary["excel_notice"])

            for key, exp_n, exp_k in [("519_15", 519, 15), ("58_3", 58, 3)]:
                sc = summary["scenarios"][key]
                self.assertEqual(sc["student_count"], exp_n)
                self.assertEqual(sc["group_count"], exp_k)
                self.assertTrue(sc["rev1"]["audit_passed"])
                self.assertTrue(sc["rev1"]["excel_verified"])
                self.assertTrue(sc["rev1"]["excel_check"]["leading_zero_text_verified"])
                self.assertEqual(sc["rev1"]["excel_check"]["row_count"], exp_n)

                self.assertTrue(sc["rev2_after_teacher_swap"]["audit_passed"])
                self.assertTrue(sc["rev2_after_teacher_swap"]["excel_verified"])
                self.assertGreater(sc["rev2_after_teacher_swap"]["engine_moved_count"], 0)
                # 真实差异与引擎移动一致（非硬编码）
                self.assertEqual(
                    sc["diff_rev1_to_rev2_counts"]["moved"],
                    sc["rev2_after_teacher_swap"]["engine_moved_count"],
                )
                self.assertEqual(sc["diff_rev1_to_rev2_counts"]["teachers"], 2)

                self.assertTrue(sc["restore_rev1_to_rev3"]["matches_rev1"])
                self.assertEqual(sc["restore_rev1_to_rev3"]["history_count"], 3)
                self.assertEqual(sc["backup"]["revision_count"], 3)
                self.assertTrue(sc["backup"]["same_project_id"])
                self.assertFalse(sc["backup"]["encrypted"])

                tpl = sc["next_cohort_template"]
                self.assertTrue(tpl["distinct_project_id"])
                self.assertEqual(tpl["revision_count"], 1)
                self.assertEqual(tpl["student_count"], 0)
                self.assertEqual(tpl["group_count"], exp_k)
                self.assertFalse(tpl["has_result"])

            # 再次用同一已存在目录运行必须拒绝
            proc_again = subprocess.run(
                [sys.executable, "-m", "desktop_core.demo", str(dest)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_again.returncode, 0)
            self.assertIn("已存在", proc_again.stderr)


if __name__ == "__main__":
    unittest.main()
