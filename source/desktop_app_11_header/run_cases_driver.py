"""第五轮 15 条预设手动换组用例独立执行驱动。

严格遵守 docs/ROUND-05.md 与 docs/ROUND-05-START.md：
- 绝不导入 docs/round-05/verify_cases.py；
- 绝不读取用例的 expected 字段；
- 每条用例均从 docs/round-05/manual-12-college.defense 的全新临时副本打开；
- 真实调用 Round5DesktopController.preview_manual_move / preview_manual_swap 及 confirm_manual_preview；
- 写出标准 actual.json（每条含 status 与 12 人完整 assignments 映射）供 verify_cases.py 独立核对。
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

from desktop_app_11_header.bridge import MANUAL_12_COLLEGE_DEFENSE
from desktop_app_11_header.round9_controller import Round9DesktopController

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES_JSON = REPO_ROOT / "docs" / "round-05" / "cases.json"


def run_all_cases(output_json_path: str | Path) -> dict[str, Any]:
    raw_cases = json.loads(CASES_JSON.read_text(encoding="utf-8"))
    actual: dict[str, dict[str, Any]] = {}

    for item in raw_cases:
        cid = str(item["id"])
        op = str(item["op"])
        student = str(item["student"])
        target = str(item["target"])

        with tempfile.TemporaryDirectory(prefix=f"r5_case_{cid}_") as tmp:
            copy_path = Path(tmp) / "manual-12-college.defense"
            shutil.copy2(MANUAL_12_COLLEGE_DEFENSE, copy_path)

            ctrl = Round9DesktopController()
            try:
                opened = ctrl.open_project_path(copy_path, force=True)
                assert opened["ok"], f"{cid} 打开样例失败：{opened}"

                if op == "move":
                    p_res = ctrl.preview_manual_move(student, target)
                elif op == "swap":
                    p_res = ctrl.preview_manual_swap(student, target)
                else:
                    raise ValueError(f"未知操作类型：{op}")

                assert p_res["ok"], f"{cid} 预检调用异常：{p_res}"
                preview = p_res["preview"]
                status = str(preview["status"])

                if status == "ok":
                    c_res = ctrl.confirm_manual_preview(preview["preview_id"])
                    assert c_res["ok"], f"{cid} 确认失败：{c_res}"
                    # 确认后额外跑一次完整学院规则校验确保无隐蔽问题
                    aud = ctrl.run_independent_audit()
                    assert aud["ok"], f"{cid} 确认后独立校验失败：{aud}"

                st = ctrl.get_state()["state"]
                assigns = {s["id"]: s["group_id"] for s in st["students"]}
                actual[cid] = {
                    "status": status,
                    "assignments": assigns,
                }
            finally:
                ctrl.cleanup()

    out_path = Path(output_json_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(actual, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return actual


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("用法：python -m desktop_app_11_header.run_cases_driver <output_actual.json>")
        raise SystemExit(2)
    run_all_cases(sys.argv[1])
    print("已写出 15 条实测结果到:", sys.argv[1])
