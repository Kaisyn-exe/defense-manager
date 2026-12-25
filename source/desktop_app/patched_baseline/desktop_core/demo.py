"""第三轮端到端演示入口：python -m desktop_core.demo DIR

要求（docs/ROUND-03.md）：
1. DIR 必须是不存在的新路径，支持中文和空格，已存在时直接拒绝。
2. 从 project_history.samples.versions 获取 519 人 15 组及 58 人 3 组模拟输入，
   清掉答案后再由 DefenseWorkspaceService 真实调用 engine、audit、project_store、project_history。
3. 跑通完整业务流程：创建草稿 -> 排组预览 -> 独立审查 -> 明确保存第 1 版 -> 导出并回读验证用 Excel
   -> 设为 previous 并修改评委安排 -> 重新求解 -> 独立审查 -> 保存第 2 版 -> 导出并回读验证用 Excel
   -> 真实历史比较 -> 关闭重开 -> 恢复第 1 版为第 3 版 -> 一致性备份并独立打开 -> 跨届 0 人空模板。
4. 在 DIR 下生成只含统计量的 summary.json（绝不写入学生姓名或学号明细）。
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import sqlite3
import sys
import time
from typing import Any, Sequence

from openpyxl import load_workbook
from project_history.samples import versions as sample_versions

from .errors import ErrorCode, ServiceError
from .service import EXCEL_VERIFICATION_NOTICE, DefenseWorkspaceService


def _verify_excel_leading_zeros_and_groups(
    xlsx_path: Path,
    expected_rows: int,
    expected_group_ids: set[str],
    expected_first_sid: str,
) -> dict[str, Any]:
    """用 openpyxl 再次抽查确认 Excel 学号前导零、总行数和组别集合（仅输出统计量）。"""
    wb = load_workbook(str(xlsx_path), data_only=False)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows())
    data_rows = rows[1:]
    if len(data_rows) != expected_rows:
        raise ServiceError(
            ErrorCode.EXCEL_VERIFY_FAILED,
            f"Excel 数据行数不匹配：期望 {expected_rows}，实际 {len(data_rows)}",
        )
    first_cell = data_rows[0][0]
    if first_cell.data_type != "s" or first_cell.value != expected_first_sid:
        raise ServiceError(
            ErrorCode.EXCEL_VERIFY_FAILED,
            f"Excel 首行学号前导零校验失败：类型={first_cell.data_type}, 值={first_cell.value!r}",
        )
    leading_zero_preserved = all(
        row[0].data_type == "s" and isinstance(row[0].value, str) and len(row[0].value) == 6
        for row in data_rows
    )
    if not leading_zero_preserved:
        raise ServiceError(
            ErrorCode.EXCEL_VERIFY_FAILED,
            "Excel 存在学号前导零丢失或非文本单元格",
        )
    excel_groups = {str(row[3].value) for row in data_rows}
    if not excel_groups.issubset(expected_group_ids):
        raise ServiceError(
            ErrorCode.EXCEL_VERIFY_FAILED,
            "Excel 中出现未知组别",
        )
    return {
        "row_count": len(data_rows),
        "group_count_in_excel": len(excel_groups),
        "leading_zero_text_verified": True,
        "sheet_title": ws.title,
    }


def _run_scale_workflow(
    base_dir: Path,
    *,
    label: str,
    n_students: int,
    n_groups: int,
) -> dict[str, Any]:
    """针对指定规模（519/15 或 58/3）执行完整的端到端业务流程，仅返回统计量。"""
    t_total_start = time.perf_counter()
    scale_dir = base_dir / f"{label}_{n_students}人_{n_groups}组"
    scale_dir.mkdir(parents=True, exist_ok=False)

    # 1. 从 project_history.samples.versions 获取模拟输入，彻底清掉其预置答案
    sample_v1, _ = sample_versions(n=n_students, k=n_groups)
    clean_groups = deepcopy(sample_v1["input"]["groups"])
    clean_students = deepcopy(sample_v1["input"]["students"])
    expected_group_ids = {g["id"] for g in clean_groups}
    expected_first_sid = clean_students[0]["id"]

    svc = DefenseWorkspaceService()
    svc.create_draft(
        title=f"模拟学院2027届开题（{n_students}人{n_groups}组）",
        cohort=2027,
        stage="proposal",
        round_num=1,
        groups=clean_groups,
        students=clean_students,
        previous=None,
    )
    assert svc.get_status().has_result is False
    assert svc.get_status().dirty is True

    # 2. 第一版：排组预览 -> 独立审查 -> 明确保存 -> 导出并回读验证用单表 Excel
    preview1 = svc.preview_solve()
    audit1 = svc.check_current(require_optimal=True)
    proj_path = scale_dir / f"原项目 {n_students}人.defense"
    save1 = svc.save_new_revision(note="首排并独立审查通过", target_path=proj_path)
    assert svc.get_status().dirty is False

    xlsx1_path = scale_dir / f"核对表_第1版_{n_students}人.xlsx"
    excel1 = svc.export_verification_excel(xlsx1_path)
    excel1_extra = _verify_excel_leading_zeros_and_groups(
        xlsx1_path,
        expected_rows=n_students,
        expected_group_ids=expected_group_ids,
        expected_first_sid=expected_first_sid,
    )

    # 3. 将第一版结果设为 previous，修改一项评委安排（互换 G01 与 G02 的第 2 位评委，必然触发真实回避修复）
    svc.set_previous_from_current_result()
    g1_teacher = clean_groups[0]["teachers"][1]
    g2_teacher = clean_groups[1]["teachers"][1]
    svc.swap_group_teachers("G01", g1_teacher, "G02", g2_teacher)
    assert svc.get_status().has_result is False
    assert svc.get_status().audit_passed is False

    # 4. 第二版：重新求解 -> 独立审查 -> 保存第 2 版 -> 导出并回读验证用单表 Excel
    preview2 = svc.preview_solve()
    audit2 = svc.check_current(require_optimal=True)
    save2 = svc.save_new_revision(note="互换G01与G02一位评委后局部修复")

    xlsx2_path = scale_dir / f"核对表_第2版_{n_students}人.xlsx"
    excel2 = svc.export_verification_excel(xlsx2_path)
    excel2_extra = _verify_excel_leading_zeros_and_groups(
        xlsx2_path,
        expected_rows=n_students,
        expected_group_ids=expected_group_ids,
        expected_first_sid=expected_first_sid,
    )

    # 5. 比较第 1 版与第 2 版真实差异（绝不硬编码换组人数）
    cmp_1_2 = svc.compare_revisions(1, 2)
    diff_counts = cmp_1_2["summary"]["counts"]

    # 6. 关闭重开验证
    svc.close_workspace()
    reopened_status = svc.open_project(proj_path)
    assert reopened_status.loaded_rev == 2
    assert reopened_status.base_rev == 2
    assert reopened_status.dirty is False

    # 7. 恢复第 1 版为第 3 版，验证历史为 3 版且第 3 版与第 1 版无差异
    restore_info = svc.restore_to_new_revision(1, note="演练恢复第1版")
    cmp_1_3 = svc.compare_revisions(1, 3)
    assert cmp_1_3["summary"]["counts"]["moved"] == 0
    assert cmp_1_3["summary"]["counts"]["teachers"] == 0
    history_after_restore = svc.get_history()
    assert len(history_after_restore) == 3

    # 8. 一致性备份到新目录，关闭原项目并独立打开备份验证
    backup_dir = scale_dir / "交接备份 副本目录"
    backup_dir.mkdir(parents=True, exist_ok=False)
    backup_path = backup_dir / f"交接副本 {n_students}人.defense"
    backup_info = svc.backup_current_project(backup_path)

    svc.close_workspace()
    backup_svc = DefenseWorkspaceService()
    backup_status = backup_svc.open_project(backup_path)
    backup_history = backup_svc.get_history()
    assert len(backup_history) == 3
    assert backup_status.project_id == save1["project_id"]

    # 9. 基于第 2 版创建跨届 0 人空模板项目，验证独立 ID、1 版、0 人、原组数、无结果
    next_cohort_path = scale_dir / f"下一届2028开题空模板_{n_groups}组.defense"
    tpl_info = backup_svc.create_next_cohort_template_project(
        next_cohort_path,
        source_rev=2,
        title=f"模拟学院2028届开题空模板（{n_groups}组）",
        cohort=2028,
        stage="proposal",
        round_num=1,
    )
    backup_svc.close_workspace()

    next_svc = DefenseWorkspaceService()
    next_status = next_svc.open_project(next_cohort_path)
    next_history = next_svc.get_history()
    assert next_status.project_id != save1["project_id"]
    assert len(next_history) == 1
    assert next_status.student_count == 0
    assert next_status.group_count == n_groups
    assert next_status.has_result is False
    next_svc.close_workspace()

    total_ms = (time.perf_counter() - t_total_start) * 1000.0
    return {
        "scale": f"{n_students}人/{n_groups}组",
        "student_count": n_students,
        "group_count": n_groups,
        "project_file": proj_path.name,
        "project_id": save1["project_id"],
        "rev1": {
            "rev": save1["rev"],
            "solve_ms": round(preview1.elapsed_ms, 2),
            "span": preview1.span,
            "audit_passed": audit1.passed,
            "excel_file": xlsx1_path.name,
            "excel_verified": excel1.verified,
            "excel_check": excel1_extra,
        },
        "rev2_after_teacher_swap": {
            "rev": save2["rev"],
            "swapped_groups": ["G01", "G02"],
            "solve_ms": round(preview2.elapsed_ms, 2),
            "engine_moved_count": preview2.moved_count,
            "span": preview2.span,
            "audit_passed": audit2.passed,
            "excel_file": xlsx2_path.name,
            "excel_verified": excel2.verified,
            "excel_check": excel2_extra,
        },
        "diff_rev1_to_rev2_counts": diff_counts,
        "restore_rev1_to_rev3": {
            "new_rev": restore_info["rev"],
            "history_count": len(history_after_restore),
            "matches_rev1": cmp_1_3["summary"]["counts"]["moved"] == 0
            and cmp_1_3["summary"]["counts"]["teachers"] == 0,
        },
        "backup": {
            "backup_file": str(backup_path.relative_to(scale_dir)),
            "revision_count": len(backup_history),
            "same_project_id": backup_status.project_id == save1["project_id"],
            "includes_full_history": backup_info["includes_full_history"],
            "encrypted": backup_info["encrypted"],
        },
        "next_cohort_template": {
            "template_file": next_cohort_path.name,
            "distinct_project_id": next_status.project_id != save1["project_id"],
            "revision_count": len(next_history),
            "student_count": next_status.student_count,
            "group_count": next_status.group_count,
            "has_result": next_status.has_result,
        },
        "total_elapsed_ms": round(total_ms, 2),
    }


def run_demo(output_dir: str | Path) -> dict[str, Any]:
    """在全新的 output_dir 中运行 519/15 与 58/3 两套完整流程并写出 summary.json。"""
    dest = Path(output_dir)
    if dest.exists():
        raise ServiceError(
            ErrorCode.FILE_EXISTS,
            f"演示输出目录已存在，按规范拒绝使用已有路径：{dest}",
        )
    dest.mkdir(parents=True, exist_ok=False)

    t0 = time.perf_counter()
    s519 = _run_scale_workflow(dest, label="场景A", n_students=519, n_groups=15)
    s58 = _run_scale_workflow(dest, label="场景B", n_students=58, n_groups=3)
    elapsed_total_ms = (time.perf_counter() - t0) * 1000.0

    summary = {
        "status": "ok",
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
        },
        "excel_notice": EXCEL_VERIFICATION_NOTICE,
        "privacy_notice": "本摘要仅包含统计量与校验结论，不含任何学生姓名或学号明细",
        "scenarios": {
            "519_15": s519,
            "58_3": s58,
        },
        "total_elapsed_ms": round(elapsed_total_ms, 2),
    }

    summary_path = dest / "summary.json"
    if summary_path.exists():
        raise ServiceError(ErrorCode.FILE_EXISTS, f"汇总文件已存在，拒绝覆盖：{summary_path}")
    payload = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    with summary_path.open("x", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m desktop_core.demo",
        description="答辩管理系统桌面核心服务全流程演示（519人15组 + 58人3组，仅统计输出）",
    )
    parser.add_argument(
        "output_dir",
        help="全新的演示输出目录路径（必须尚不存在，支持中文和空格）",
    )
    args = parser.parse_args(argv)

    try:
        summary = run_demo(args.output_dir)
    except ServiceError as exc:
        print(f"错误 [{exc.code.value}]：{exc.message}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"错误 [IO_ERROR]：{exc}", file=sys.stderr)
        return 2

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
