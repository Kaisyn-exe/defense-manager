"""按 manifest.json 批量运行审计样例，核对期望退出码：
python -m audit.selftest [样例目录，默认 audit/samples]
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time

from .__main__ import main as audit_main


def run_manifest(root, verbose=False):
    with open(os.path.join(root, "manifest.json"), encoding="utf-8") as fh:
        cases = json.load(fh)["cases"]
    failures = []
    for c in cases:
        argv = [os.path.join(root, c["input"]), os.path.join(root, c["result"])] + c["args"]
        buf = io.StringIO()
        t0 = time.perf_counter()
        with contextlib.redirect_stdout(buf):
            code = audit_main(argv)
        dt = time.perf_counter() - t0
        ok = code == c["expected_exit"]
        if verbose or not ok:
            print(f"{'通过' if ok else '失败'}  {c['case']:<40} 期望 {c['expected_exit']} 实际 {code}  {dt:.2f}s  {c['description']}")
        if not ok:
            failures.append((c, buf.getvalue()))
    return cases, failures


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    root = argv[0] if argv else os.path.join("audit", "samples")
    cases, failures = run_manifest(root, verbose=True)
    print(f"\n共 {len(cases)} 个样例，通过 {len(cases) - len(failures)}，失败 {len(failures)}")
    for c, out in failures:
        print(f"\n===== {c['case']} 审计输出 =====\n{out}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
