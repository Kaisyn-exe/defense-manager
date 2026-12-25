"""合成数据规模实测脚本（覆盖 519/15、372/15、321/15、58/3 及 519/15 调换评委局部修复）。

运行方式（在项目根目录）：
    python -m engine.tests.benchmark_519
"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import random
import tempfile
import time

from engine.__main__ import main as cli_main
from engine.solver import solve_from_dict


def verify_hard_constraints(case: dict, assignments: dict[str, str], moved: list[str]) -> None:
    """对求解结果做独立硬约束复核。"""
    groups = {g["id"]: g for g in case["groups"]}
    students = {s["id"]: s for s in case["students"]}
    previous = case.get("previous") or {}
    assert set(assignments.keys()) == set(students.keys())
    counts: Counter[str] = Counter()
    for sid, gid in assignments.items():
        stu = students[sid]
        grp = groups[gid]
        assert stu["advisor"] not in grp["teachers"], f"回避违规：{sid}"
        if stu.get("locked") is not None:
            assert gid == stu["locked"], f"锁定违规：{sid}"
        counts[gid] += 1
    for gid, grp in groups.items():
        assert counts[gid] <= grp["capacity"], f"超容量：{gid}"
    expected_moved = sorted(
        sid for sid, old_gid in previous.items() if assignments[sid] != old_gid
    )
    assert moved == expected_moved, "moved 不一致"


def build_synthetic_case(
    num_students: int,
    num_groups: int,
    teachers_per_group: int = 3,
    extra_external_advisors: int = 10,
    locked_count: int = 0,
    seed: int = 2026,
) -> dict:
    """构造完全虚构的答辩排组合成用例（学号带前导零）。"""
    rng = random.Random(seed)
    base_cap = (num_students + num_groups - 1) // num_groups + 2
    groups = []
    panel_teachers = []
    t_counter = 1
    for g_idx in range(1, num_groups + 1):
        t_list = []
        for _ in range(teachers_per_group):
            tid = f"T{t_counter:03d}"
            t_counter += 1
            t_list.append(tid)
            panel_teachers.append(tid)
        groups.append(
            {
                "id": f"G{g_idx:02d}",
                "room": f"R{100 + g_idx}",
                "teachers": t_list,
                "capacity": base_cap,
            }
        )

    external_teachers = [f"EXT{i:03d}" for i in range(1, extra_external_advisors + 1)]
    all_advisors = panel_teachers + external_teachers
    group_map = {g["id"]: set(g["teachers"]) for g in groups}
    group_ids = [g["id"] for g in groups]

    students = []
    for s_idx in range(1, num_students + 1):
        advisor = rng.choice(all_advisors)
        student: dict[str, object] = {
            "id": f"{s_idx:04d}",
            "name": f"模拟生{s_idx:04d}",
            "advisor": advisor,
        }
        if s_idx <= locked_count:
            valid_gids = [gid for gid in group_ids if advisor not in group_map[gid]]
            student["locked"] = rng.choice(valid_gids)
        students.append(student)

    return {"groups": groups, "students": students}


def run_benchmark() -> None:
    scenarios = [
        ("519人 15组（首排，含15人锁定）", 519, 15, 15, 202601),
        ("372人 15组（首排）", 372, 15, 0, 202602),
        ("321人 15组（首排）", 321, 15, 0, 202603),
        ("58人 3组（首排）", 58, 3, 2, 202604),
    ]

    saved_519_case: dict | None = None
    saved_519_assignments: dict[str, str] | None = None

    for title, n_stu, n_grp, n_lock, seed in scenarios:
        case = build_synthetic_case(
            num_students=n_stu,
            num_groups=n_grp,
            teachers_per_group=3,
            extra_external_advisors=12,
            locked_count=n_lock,
            seed=seed,
        )
        t0 = time.perf_counter()
        result = solve_from_dict(case)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert result.status == "ok", f"{title} 求解失败：{result.issues}"
        verify_hard_constraints(case, result.assignments, result.moved)
        counts = Counter(result.assignments.values())
        dist = [counts[g["id"]] for g in case["groups"]]
        diff = max(dist) - min(dist)

        print(f"=== {title} ===")
        print(
            f"状态: {result.status} | 硬约束复核: 通过 | 耗时: {elapsed_ms:.2f} ms | 极差(max-min): {diff}"
        )
        print(f"各组人数分布: {dist} (合计 {sum(dist)} 人)")
        print()

        if n_stu == 519 and n_grp == 15:
            saved_519_case = case
            saved_519_assignments = result.assignments

    # 额外实测：519人 15组 端到端 CLI（含 JSON 读写与严格解析）
    assert saved_519_case is not None and saved_519_assignments is not None
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = Path(tmpdir) / "input_519.json"
        out_path = Path(tmpdir) / "result_519.json"
        in_path.write_text(json.dumps(saved_519_case, ensure_ascii=False), encoding="utf-8")
        t_cli0 = time.perf_counter()
        rc = cli_main([str(in_path), str(out_path)])
        cli_ms = (time.perf_counter() - t_cli0) * 1000.0
        assert rc == 0
        cli_out = json.loads(out_path.read_text(encoding="utf-8"))
        assert cli_out["status"] == "ok"
        verify_hard_constraints(saved_519_case, cli_out["assignments"], cli_out["moved"])
        print("=== 519人 15组（CLI 端到端：含 JSON 读写与严格校验） ===")
        print(f"退出码: {rc} | 状态: {cli_out['status']} | 端到端耗时: {cli_ms:.2f} ms")
        print()
    swapped_groups = [
        {
            "id": g["id"],
            "room": g["room"],
            "teachers": list(g["teachers"]),
            "capacity": g["capacity"],
        }
        for g in saved_519_case["groups"]
    ]
    # 调换 G01 与 G02 的首位评委，同时调换 G08 与 G09 的首位评委
    swapped_groups[0]["teachers"][0], swapped_groups[1]["teachers"][0] = (
        swapped_groups[1]["teachers"][0],
        swapped_groups[0]["teachers"][0],
    )
    swapped_groups[7]["teachers"][0], swapped_groups[8]["teachers"][0] = (
        swapped_groups[8]["teachers"][0],
        swapped_groups[7]["teachers"][0],
    )
    # 取消可能会因调换评委而直接与锁定冲突的演示锁定，仅保留无冲突锁定
    swapped_map = {g["id"]: set(g["teachers"]) for g in swapped_groups}
    repair_students = []
    for stu in saved_519_case["students"]:
        copy_stu = dict(stu)
        if copy_stu.get("locked") and copy_stu["advisor"] in swapped_map[copy_stu["locked"]]:
            copy_stu.pop("locked", None)
        repair_students.append(copy_stu)

    direct_conflicts = sum(
        1
        for stu in repair_students
        if stu["advisor"] in swapped_map[saved_519_assignments[stu["id"]]]
    )
    repair_case = {
        "groups": swapped_groups,
        "students": repair_students,
        "previous": saved_519_assignments,
    }
    t0 = time.perf_counter()
    repair_res = solve_from_dict(repair_case)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert repair_res.status == "ok", f"局部修复失败：{repair_res.issues}"
    verify_hard_constraints(repair_case, repair_res.assignments, repair_res.moved)
    counts = Counter(repair_res.assignments.values())
    dist = [counts[g["id"]] for g in swapped_groups]
    diff = max(dist) - min(dist)

    print("=== 519人 15组（调换4名评委后局部修复，带 previous） ===")
    print(
        f"状态: {repair_res.status} | 硬约束复核: 通过 | 耗时: {elapsed_ms:.2f} ms | "
        f"直接冲突人数: {direct_conflicts} | 实际移动人数: {len(repair_res.moved)} | 极差(max-min): {diff}"
    )
    print(f"各组人数分布: {dist} (合计 {sum(dist)} 人)")


if __name__ == "__main__":
    run_benchmark()
