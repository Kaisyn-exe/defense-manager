"""第九轮（ROUND-09）离线性能基准测试与一键回归入口。

遵循 docs/ROUND-09.md 与 docs/round-09/ACCEPTANCE.md（项 14、15、16）：
1. 明确区分“固定评委”与“教师学生联合排组”；
2. 每档执行 1 次预热 + 5 次正式运行，统计中位数（median）与最大值（max）；
3. 记录硬件与环境参数、求解耗时、独立校验耗时、保存/重开耗时及 tracemalloc 峰值内存；
4. 实测 2000 人联合排组中途取消响应时间（5 次中位数/最大值，目标 < 1 秒）；
5. 支持 --regression 运行第九轮全量离线回归。
"""

from __future__ import annotations

import argparse
import copy
import gc
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop_app_11_header.baseline import verify_round9_runtime_paths
from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_519_15_groups,
    build_scenario_58_3_mixed,
)
from desktop_app_11_header.college_rules.solver import solve_college_joint
from desktop_app_11_header.college_rules.storage import create_college_project
from desktop_app_11_header.college_rules.validator import validate_college_assignment
from desktop_app_11_header.round9_controller import Round9DesktopController
from desktop_app_11_header.round9_scenarios import ROUND9_SEED, build_large_synthetic_scenario


def _collect_hardware_env() -> dict[str, Any]:
    cpu_brand = platform.processor() or platform.machine()
    ram_bytes = None
    try:
        r_cpu = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r_cpu.returncode == 0 and r_cpu.stdout.strip():
            cpu_brand = r_cpu.stdout.strip()
        r_ram = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r_ram.returncode == 0 and r_ram.stdout.strip().isdigit():
            ram_bytes = int(r_ram.stdout.strip())
    except Exception:
        pass
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpu": cpu_brand,
        "cpu_count": os.cpu_count(),
        "ram_gb": round(ram_bytes / (1024**3), 2) if ram_bytes else None,
        "python": sys.version.split()[0],
        "seed": ROUND9_SEED,
        "runtime_paths": verify_round9_runtime_paths(),
    }


def _build_scale_spec(case_name: str) -> dict[str, Any]:
    if case_name == "58_joint":
        snap, cfg = build_scenario_58_3_mixed()
        return {
            "name": case_name,
            "label": "58人 / 3组（联合排组）",
            "mode": "joint",
            "n_students": len(snap["input"]["students"]),
            "n_groups": len(snap["input"]["groups"]),
            "budget_s": 8.0,
            "config": cfg,
            "groups": snap["input"]["groups"],
            "students": snap["input"]["students"],
            "keep_existing_teachers": False,
        }
    if case_name == "519_joint":
        snap, cfg = build_scenario_519_15_groups()
        return {
            "name": case_name,
            "label": "519人 / 15组（联合排组）",
            "mode": "joint",
            "n_students": len(snap["input"]["students"]),
            "n_groups": len(snap["input"]["groups"]),
            "budget_s": 8.0,
            "config": cfg,
            "groups": snap["input"]["groups"],
            "students": snap["input"]["students"],
            "keep_existing_teachers": False,
        }
    if case_name == "1000_fixed":
        groups, students, cfg = build_large_synthetic_scenario(1000, seed=ROUND9_SEED)
        return {
            "name": case_name,
            "label": "1000人 / 30组（固定评委）",
            "mode": "fixed_panel",
            "n_students": len(students),
            "n_groups": len(groups),
            "budget_s": 8.0,
            "config": cfg,
            "groups": groups,
            "students": students,
            "keep_existing_teachers": True,
        }
    if case_name == "1000_joint":
        groups, students, cfg = build_large_synthetic_scenario(1000, seed=ROUND9_SEED)
        return {
            "name": case_name,
            "label": "1000人 / 30组（联合排组）",
            "mode": "joint",
            "n_students": len(students),
            "n_groups": len(groups),
            "budget_s": 8.0,
            "config": cfg,
            "groups": groups,
            "students": students,
            "keep_existing_teachers": False,
        }
    if case_name == "2000_fixed":
        groups, students, cfg = build_large_synthetic_scenario(2000, seed=ROUND9_SEED)
        return {
            "name": case_name,
            "label": "2000人 / 60组（固定评委）",
            "mode": "fixed_panel",
            "n_students": len(students),
            "n_groups": len(groups),
            "budget_s": 8.0,
            "config": cfg,
            "groups": groups,
            "students": students,
            "keep_existing_teachers": True,
        }
    if case_name == "2000_joint":
        groups, students, cfg = build_large_synthetic_scenario(2000, seed=ROUND9_SEED)
        return {
            "name": case_name,
            "label": "2000人 / 60组（联合排组，探索压测）",
            "mode": "joint",
            "n_students": len(students),
            "n_groups": len(groups),
            "budget_s": 8.0,
            "config": cfg,
            "groups": groups,
            "students": students,
            "keep_existing_teachers": False,
        }
    raise ValueError(f"Unknown benchmark case: {case_name}")


def _measure_save_reopen_ms(spec: dict[str, Any], res: dict[str, Any] | None) -> float | None:
    if not res or res.get("status") != "ok":
        return None
    with tempfile.TemporaryDirectory(prefix="r9_bench_save_") as tmp:
        tmp_path = Path(tmp)
        pfile = tmp_path / f"{spec['name']}.defense"
        reg = tmp_path / "reg.json"
        cfg_copy = copy.deepcopy(spec["config"])
        # 使用求解后的评委配置
        if res.get("group_ext"):
            cfg_copy.group_ext = res["group_ext"]
        groups_out = copy.deepcopy(res.get("groups") or spec["groups"])
        snap = {
            "schema": 1,
            "meta": {
                "title": spec["label"],
                "cohort": 2027,
                "stage": "proposal",
                "round": 1,
            },
            "input": {
                "groups": groups_out,
                "students": copy.deepcopy(spec["students"]),
                "previous": {},
            },
            "result": None,
        }
        create_college_project(pfile, snap, cfg_copy, note=f"init_{spec['name']}")
        ctrl = Round9DesktopController(registry_path=reg)
        try:
            assert ctrl.open_project_path(pfile, force=True)["ok"]
            ctrl._snapshot["result"] = {
                "status": "ok",
                "assignments": dict(res["assignments"]),
                "issues": [],
                "moved": [],
            }
            ctrl._college_validation_stale = True
            t0 = time.perf_counter()
            r_aud = ctrl.run_independent_audit()
            assert r_aud["ok"], r_aud
            r_sv = ctrl.save_revision(note=f"bench_{spec['name']}")
            assert r_sv["ok"], r_sv
            assert ctrl.close_project(force=True)["ok"]
            r_op = ctrl.open_project_path(pfile, force=True)
            assert r_op["ok"], r_op
            return round((time.perf_counter() - t0) * 1000.0, 2)
        finally:
            ctrl.cleanup()


def run_benchmark(cases: list[str], repeats: int = 5) -> dict[str, Any]:
    env = _collect_hardware_env()
    results: list[dict[str, Any]] = []

    for cname in cases:
        spec = _build_scale_spec(cname)
        # 1 次预热
        gc.collect()
        _ = solve_college_joint(
            copy.deepcopy(spec["config"]),
            copy.deepcopy(spec["groups"]),
            copy.deepcopy(spec["students"]),
            keep_existing_teachers=spec["keep_existing_teachers"],
            time_limit_sec=spec["budget_s"],
        )

        runs: list[dict[str, Any]] = []
        last_res: dict[str, Any] | None = None
        for idx in range(repeats):
            gc.collect()
            t0 = time.perf_counter()
            res = solve_college_joint(
                copy.deepcopy(spec["config"]),
                copy.deepcopy(spec["groups"]),
                copy.deepcopy(spec["students"]),
                keep_existing_teachers=spec["keep_existing_teachers"],
                time_limit_sec=spec["budget_s"],
            )
            t1 = time.perf_counter()
            verify_ms = 0.0
            valid_ok: bool | None = None
            size_diff = None
            class_splits = None
            hist_reps = None
            if res.get("status") == "ok":
                cfg_v = copy.deepcopy(spec["config"])
                if res.get("group_ext"):
                    cfg_v.group_ext = res["group_ext"]
                vt0 = time.perf_counter()
                rep = validate_college_assignment(
                    cfg_v,
                    res.get("groups") or spec["groups"],
                    spec["students"],
                    res["assignments"],
                )
                verify_ms = round((time.perf_counter() - vt0) * 1000.0, 2)
                valid_ok = bool(rep["ok"])
                if not rep["ok"]:
                    raise AssertionError(f"{cname} independent verify failed: {rep['hard_errors'][:3]}")
                m = rep.get("metrics") or {}
                size_diff = m.get("size_diff")
                class_splits = m.get("class_split_count")
                hist_reps = m.get("history_chair_repeat_count")

            wall_ms = round((t1 - t0) * 1000.0, 2)
            runs.append(
                {
                    "run": idx + 1,
                    "status": res.get("status"),
                    "reason": res.get("reason"),
                    "wall_ms": wall_ms,
                    "solve_ms": round(float(res.get("solve_ms") or wall_ms), 2),
                    "verify_ms": verify_ms,
                    "valid_ok": valid_ok,
                    "size_diff": size_diff,
                    "class_splits": class_splits,
                    "hist_chair_repeats": hist_reps,
                }
            )
            last_res = res

        # 独立内存峰值测量（不在计时循环内开 tracemalloc，避免 Python 分配钩子 5~10x 拖慢计时）
        gc.collect()
        tracemalloc.start()
        _ = solve_college_joint(
            copy.deepcopy(spec["config"]),
            copy.deepcopy(spec["groups"]),
            copy.deepcopy(spec["students"]),
            keep_existing_teachers=spec["keep_existing_teachers"],
            time_limit_sec=spec["budget_s"],
        )
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peak_mem_mb = round(peak_bytes / (1024 * 1024), 2)

        save_reopen_ms = _measure_save_reopen_ms(spec, last_res)
        wall_vals = [r["wall_ms"] for r in runs]
        solve_vals = [r["solve_ms"] for r in runs]
        verify_vals = [r["verify_ms"] for r in runs]
        statuses = [r["status"] for r in runs]
        summary = {
            "name": spec["name"],
            "label": spec["label"],
            "mode": spec["mode"],
            "n_students": spec["n_students"],
            "n_groups": spec["n_groups"],
            "budget_s": spec["budget_s"],
            "warmup": 1,
            "repeats": repeats,
            "statuses": statuses,
            "wall_ms_median": round(statistics.median(wall_vals), 2),
            "wall_ms_max": round(max(wall_vals), 2),
            "solve_ms_median": round(statistics.median(solve_vals), 2),
            "solve_ms_max": round(max(solve_vals), 2),
            "verify_ms_median": round(statistics.median(verify_vals), 2),
            "verify_ms_max": round(max(verify_vals), 2),
            "save_reopen_ms": save_reopen_ms,
            "peak_mem_mb": peak_mem_mb,
            "runs": runs,
        }
        results.append(summary)
        print(
            f"[BENCH] {spec['name']:11s} | status={set(statuses)} "
            f"| wall med={summary['wall_ms_median']}ms max={summary['wall_ms_max']}ms "
            f"| verify med={summary['verify_ms_median']}ms "
            f"| save+reopen={save_reopen_ms}ms | peak_mem={summary['peak_mem_mb']}MB",
            flush=True,
        )

    # 取消响应耗时基准（2000人联合排组，启动 120ms 后发起取消，重复 5 次）
    spec_2k = _build_scale_spec("2000_joint")
    cancel_latencies: list[float] = []
    cancel_statuses: list[str] = []
    for _ in range(repeats):
        ev = threading.Event()
        cancel_sent_at: list[float] = []
        done_at: list[float] = []
        holder: dict[str, Any] = {}

        def _worker() -> None:
            holder["res"] = solve_college_joint(
                copy.deepcopy(spec_2k["config"]),
                copy.deepcopy(spec_2k["groups"]),
                copy.deepcopy(spec_2k["students"]),
                keep_existing_teachers=False,
                time_limit_sec=8.0,
                cancel_event=ev,
            )
            done_at.append(time.perf_counter())

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        time.sleep(0.12)
        cancel_sent_at.append(time.perf_counter())
        ev.set()
        th.join(timeout=5.0)
        assert not th.is_alive(), "cancel worker failed to stop within 5s"
        lat_ms = round((done_at[0] - cancel_sent_at[0]) * 1000.0, 2)
        cancel_latencies.append(lat_ms)
        cancel_statuses.append(str(holder["res"].get("status")))

    cancel_bench = {
        "target": "2000_joint_cancel_after_120ms",
        "repeats": repeats,
        "statuses": cancel_statuses,
        "cancel_response_ms_median": round(statistics.median(cancel_latencies), 2),
        "cancel_response_ms_max": round(max(cancel_latencies), 2),
        "samples_ms": cancel_latencies,
        "under_1s": max(cancel_latencies) < 1000.0,
    }
    print(
        f"[CANCEL] 2000_joint cancel_response med={cancel_bench['cancel_response_ms_median']}ms "
        f"max={cancel_bench['cancel_response_ms_max']}ms statuses={set(cancel_statuses)}",
        flush=True,
    )

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "environment": env,
        "benchmarks": results,
        "cancel_benchmark": cancel_bench,
    }


def run_offline_regression() -> int:
    """第九轮离线一键回归入口（可被人工或 Codex 一键复现）。"""
    py = sys.executable
    cmds = [
        ("R9 Restore Ownership", [py, "docs/round-09/check_restore_ownership.py", "9"]),
        ("R9 Stress Main", [py, "docs/round-09/stress.py", "--app", "desktop_app_11_header", "--cases", "58", "519", "1000", "2000", "short", "impossible"]),
        ("R9 Stress Short/Impossible Repeat", [py, "docs/round-09/stress.py", "--app", "desktop_app_11_header", "--cases", "short", "impossible", "--repeat", "3"]),
        ("R8 Check Base on R9", [py, "docs/round-08/check_base.py", "desktop_app_11_header"]),
        ("R9 Unit & Acceptance Suite", [py, "-m", "unittest", "discover", "-s", "desktop_app_11_header/tests", "-v"]),
        ("Prior Baseline Suites (11)", [py, "-m", "desktop_app_11_header.baseline"]),
    ]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    failed: list[str] = []
    for name, cmd in cmds:
        print(f"\n=== [{name}] {' '.join(cmd)} ===", flush=True)
        p = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env)
        if p.returncode != 0:
            failed.append(name)
            print(f"[FAIL] {name} exited with {p.returncode}", flush=True)
    # 15 条手动调组独立验收
    with tempfile.TemporaryDirectory(prefix="r9_cases_") as tmp:
        out_json = Path(tmp) / "cases_actual.json"
        p1 = subprocess.run([py, "-m", "desktop_app_11_header.run_cases_driver", str(out_json)], cwd=str(REPO_ROOT), env=env)
        p2 = subprocess.run([py, "docs/round-05/verify_cases.py", str(out_json)], cwd=str(REPO_ROOT), env=env)
        if p1.returncode != 0 or p2.returncode != 0:
            failed.append("R5 15 Manual Cases")
    print("\n=== REGRESSION SUMMARY ===", flush=True)
    if failed:
        print("FAILED:", failed, flush=True)
        return 1
    print("ALL OFFLINE REGRESSION CHECKS PASSED", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="第九轮性能基准与一键离线回归入口")
    parser.add_argument(
        "--cases",
        nargs="+",
        default=["58_joint", "519_joint", "1000_fixed", "1000_joint", "2000_fixed", "2000_joint"],
    )
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "desktop_app_11_header" / "benchmark_results.json"),
    )
    parser.add_argument("--regression", action="store_true", help="运行第九轮全量离线回归")
    args = parser.parse_args()

    if args.regression:
        return run_offline_regression()

    data = run_benchmark(args.cases, repeats=args.repeats)
    out_p = Path(args.output)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Benchmark saved to: {out_p}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
