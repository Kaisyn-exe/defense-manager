"""P1 性能与体积实测脚本：519 人 15 组连续保存 30 版。

运行方式（在项目根目录）：
    python -m project_store.tests.benchmark_30revs
"""

from __future__ import annotations

import platform
from pathlib import Path
import sqlite3
import tempfile
import time

from project_store.store import (
    backup_project,
    create_project,
    export_revision,
    list_history,
    save_revision,
    verify_project,
)
from project_store.tests.test_store import make_519_snapshot


def run_benchmark() -> None:
    print("=== 实测环境 ===")
    print(f"操作系统: {platform.platform()} ({platform.machine()})")
    print(f"Python 版本: {platform.python_version()}")
    print(f"SQLite 版本: {sqlite3.sqlite_version}")
    print()

    base_v1 = make_519_snapshot(title="模拟学院2027届毕业答辩-第1版", swap_pair=False)

    with tempfile.TemporaryDirectory() as root:
        d = Path(root)
        proj = d / "bench_519_30revs.defense"
        bak = d / "bench_519_30revs_backup.defense"
        exp = d / "bench_519_rev30.json"

        t0 = time.perf_counter()
        create_project(proj, base_v1, note="第1版初始排组")
        create_ms = (time.perf_counter() - t0) * 1000.0
        size_rev1 = proj.stat().st_size

        save_times_ms: list[float] = []
        t_saves_start = time.perf_counter()
        for rev in range(2, 31):
            snap = make_519_snapshot(
                title=f"模拟学院2027届毕业答辩-第{rev}版",
                swap_pair=(rev % 2 == 0),
            )
            ts0 = time.perf_counter()
            save_revision(proj, snap, base_rev=rev - 1, note=f"连续压测保存第{rev}版")
            save_times_ms.append((time.perf_counter() - ts0) * 1000.0)
        total_saves_ms = (time.perf_counter() - t_saves_start) * 1000.0

        size_rev30 = proj.stat().st_size

        t_hist0 = time.perf_counter()
        hist = list_history(proj)
        hist_ms = (time.perf_counter() - t_hist0) * 1000.0
        assert len(hist) == 30

        t_exp0 = time.perf_counter()
        export_revision(proj, 30, exp)
        exp_ms = (time.perf_counter() - t_exp0) * 1000.0

        t_bak0 = time.perf_counter()
        backup_project(proj, bak)
        bak_ms = (time.perf_counter() - t_bak0) * 1000.0

        t_ver0 = time.perf_counter()
        ver_info = verify_project(bak)
        ver_ms = (time.perf_counter() - t_ver0) * 1000.0
        assert ver_info["revision_count"] == 30

        print("=== 519人 15组 连续保存 30 版实测结果 ===")
        print(f"创建第 1 版耗时: {create_ms:.2f} ms | 第 1 版文件大小: {size_rev1:,} 字节 ({size_rev1 / 1024:.1f} KB)")
        print(
            f"连续保存第 2~30 版（共 29 次）总耗时: {total_saves_ms:.2f} ms | "
            f"单次平均: {sum(save_times_ms) / len(save_times_ms):.2f} ms | "
            f"最小: {min(save_times_ms):.2f} ms | 最大: {max(save_times_ms):.2f} ms"
        )
        print(
            f"第 30 版 .defense 文件大小: {size_rev30:,} 字节 "
            f"({size_rev30 / 1024:.1f} KB / {size_rev30 / (1024 * 1024):.2f} MB)"
        )
        print(f"查询 30 版 history 耗时: {hist_ms:.2f} ms")
        print(f"精确导出第 30 版 JSON 耗时: {exp_ms:.2f} ms")
        print(f"SQLite 在线一致性 backup（含全量自检）耗时: {bak_ms:.2f} ms")
        print(f"备份副本全量 verify（30版 SHA-256 + 语义校验）耗时: {ver_ms:.2f} ms")


if __name__ == "__main__":
    run_benchmark()
