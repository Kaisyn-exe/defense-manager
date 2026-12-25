"""第十轮补修（ROUND-10-REVIEW-FIX）答辩助手无控制台离线安装独立验收脚本。

同时支持 Windows 离线产物（答辩助手.exe，console=False）与 macOS 离线产物（答辩助手.app/Contents/MacOS/答辩助手）。

核心修复保证（严格对齐 docs/ROUND-10-REVIEW-FIX.md）：
1. 绝不依赖 stdout（兼容 Windows PyInstaller console=False 无标准输出流场景）：每次子进程调用均分配全新临时
   `--report-out <unique.json>` 文件路径，严格核查退出码、文件非空及 JSON 结构；空报告、缺报告或旧报告一律判失败；
2. 无人值守自动验收模式设置 DEFENSE_MANAGER_NO_NATIVE_ALERT=1，缺 layouts.json 时严禁弹阻塞弹窗，核验退出码 12、
   报告中含明确文件名 layouts.json 且 native_alert_shown == False；
3. 安装目录完整性检查（snapshot_dir_integrity / compare_dir_integrity）同时比对相对路径、文件大小、mtime_ns 与
   SHA-256 摘要，可精准捕获新增、删除以及同名原地改写，并将结论明确限定在实际检查范围；
4. 传入 --handover-bundle 时调用打包程序真实执行 --verify-handover（校验、恢复至隔离目录、关闭重开逐项比对项目/
   版本/人数/分组/关联并确认原包零改动），其结果直接决定总判定；未传时明确标为 not_tested；传入不存在/损坏/缺文件
   交接包时必判失败并返回非零；报告严禁包含个人绝对路径。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
from typing import Any
import uuid


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sanitize_text(text: str) -> str:
    s = str(text or "")
    home_str = str(Path.home())
    if home_str:
        s = s.replace(home_str, "<USER_HOME>")
    s = re.sub(r"/Users/[^/\s]+/", "/Users/<USER>/", s)
    s = re.sub(r"[A-Za-z]:\\Users\\[^\\\s]+\\", r"C:\\Users\\<USER>\\", s)
    return s


def _sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _sanitize_text(obj)
    if isinstance(obj, Path):
        return _sanitize_text(str(obj))
    if isinstance(obj, dict):
        return {str(k): _sanitize_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_obj(v) for v in obj]
    return obj


def snapshot_dir_integrity(root_dir: Path) -> dict[str, dict[str, Any]]:
    """采集目录下所有常规文件的大小、mtime_ns 与 SHA-256 摘要（仅使用相对路径键）。"""
    snap: dict[str, dict[str, Any]] = {}
    for p in sorted(root_dir.rglob("*")):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            snap[p.relative_to(root_dir).as_posix()] = {
                "size": int(st.st_size),
                "mtime_ns": int(st.st_mtime_ns),
                "sha256": _sha256_file(p),
            }
    return snap


def compare_dir_integrity(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """比对目录前后完整性快照，精确识别新增、删除及同名内容/修改时间变更。"""
    before_keys = set(before.keys())
    after_keys = set(after.keys())
    added = sorted(after_keys - before_keys)
    removed = sorted(before_keys - after_keys)
    modified: list[dict[str, Any]] = []
    for k in sorted(before_keys & after_keys):
        b, a = before[k], after[k]
        if b["sha256"] != a["sha256"] or b["size"] != a["size"] or b["mtime_ns"] != a["mtime_ns"]:
            modified.append(
                {
                    "rel_path": k,
                    "content_changed": (b["sha256"] != a["sha256"] or b["size"] != a["size"]),
                    "mtime_changed": (b["mtime_ns"] != a["mtime_ns"]),
                }
            )
    return {
        "unchanged": (not added and not removed and not modified),
        "checked_scope": "app_dir_files_size_mtime_ns_sha256",
        "file_count_before": len(before),
        "file_count_after": len(after),
        "added": added,
        "removed": removed,
        "modified": modified,
    }


def _invoke_with_report(
    exe: Path,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    tmp_dir: Path,
    tag: str,
    timeout: int = 120,
) -> tuple[int, dict[str, Any] | None, str]:
    """以全新临时 --report-out 文件调用打包可执行程序，绝不依赖 stdout，并拒绝空/缺失报告。"""
    rep_file = tmp_dir / f"report_{tag}_{uuid.uuid4().hex[:10]}.json"
    if rep_file.exists():
        rep_file.unlink()

    proc = subprocess.run(
        [str(exe), *args, "--report-out", str(rep_file)],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if not rep_file.is_file():
        return proc.returncode, None, f"未生成报告文件（rc={proc.returncode}）"
    raw = rep_file.read_text(encoding="utf-8").strip()
    if not raw:
        return proc.returncode, None, f"报告文件为空（rc={proc.returncode}）"
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        return proc.returncode, None, f"报告文件 JSON 解析失败：{type(exc).__name__}"
    if not isinstance(parsed, dict):
        return proc.returncode, None, "报告文件根节点不是 JSON 对象"
    return proc.returncode, parsed, ""


def _resolve_app_root_for_integrity(exe: Path) -> Path:
    """macOS .app 返回 .app 根目录；Windows 目录包返回可执行程序所在目录。"""
    if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents" and exe.parent.parent.parent.suffix == ".app":
        return exe.parent.parent.parent
    return exe.parent


def _find_layouts_inside_copy(copy_root: Path) -> Path | None:
    candidates = [
        copy_root / "Contents" / "Resources" / "app" / "resources" / "layouts.json",
        copy_root / "resources" / "layouts.json",
        copy_root / "_internal" / "resources" / "layouts.json",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def verify_installed_exe(
    exe_path: Path,
    *,
    handover_bundle: Path | None = None,
    with_gui: bool = True,
) -> tuple[int, dict[str, Any]]:
    exe = exe_path.resolve()
    if not exe.is_file():
        raise FileNotFoundError(f"找不到可执行文件：{exe.name}")

    app_root = _resolve_app_root_for_integrity(exe)
    before_snap = snapshot_dir_integrity(app_root)

    with tempfile.TemporaryDirectory(prefix="答辩助手_离线验收_") as tmp:
        tmp_dir = Path(tmp)
        data_dir = tmp_dir / "隔离用户数据"
        env = dict(os.environ)
        env["DEFENSE_MANAGER_DATA_DIR"] = str(data_dir)
        env["DEFENSE_MANAGER_NO_NATIVE_ALERT"] = "1"
        for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            env.pop(k, None)

        # 1. 版本与脱敏诊断（纯文件 JSON 通道，不依赖 stdout）
        rc_ver, ver_info, err_ver = _invoke_with_report(exe, ["--version"], cwd=tmp_dir, env=env, tmp_dir=tmp_dir, tag="version", timeout=30)
        rc_diag, diag_info, err_diag = _invoke_with_report(exe, ["--diagnostics"], cwd=tmp_dir, env=env, tmp_dir=tmp_dir, tag="diag", timeout=30)
        ver_ok = (rc_ver == 0 and isinstance(ver_info, dict) and bool(ver_info.get("ok")) and bool(ver_info.get("build_id")))
        diag_ok = (rc_diag == 0 and isinstance(diag_info, dict) and bool(diag_info.get("ok")))

        # 2. 安装后独立自检（含或不含 GUI）
        flag = "--self-check-gui" if with_gui else "--self-check"
        rc_chk, chk_info, err_chk = _invoke_with_report(exe, [flag], cwd=tmp_dir, env=env, tmp_dir=tmp_dir, tag="selfcheck", timeout=120)
        chk_ok = (
            rc_chk == 0
            and isinstance(chk_info, dict)
            and bool(chk_info.get("ok"))
            and int(chk_info.get("passed") or 0) == int(chk_info.get("total") or -1)
            and int(chk_info.get("total") or 0) >= 8
        )

        # 3. 交接包真实恢复核验（未传标 not_tested；传入必须真实执行并计入总判定）
        if handover_bundle is None:
            handover_res: dict[str, Any] = {
                "status": "not_tested",
                "ok": None,
                "reason": "未提供 --handover-bundle 参数，跨平台交接恢复标记为未测",
            }
            handover_passed = True
        else:
            rc_ho, ho_info, err_ho = _invoke_with_report(
                exe,
                ["--verify-handover", str(Path(handover_bundle))],
                cwd=tmp_dir,
                env=env,
                tmp_dir=tmp_dir,
                tag="handover",
                timeout=120,
            )
            ho_ok = (
                rc_ho == 0
                and isinstance(ho_info, dict)
                and bool(ho_info.get("ok"))
                and bool(ho_info.get("source_bundle_unchanged"))
                and int(ho_info.get("restored_and_verified_count") or 0) >= 1
            )
            handover_res = {
                "status": "passed" if ho_ok else "failed",
                "ok": ho_ok,
                "exit_code": rc_ho,
                "error": err_ho or ("" if ho_ok else str((ho_info or {}).get("message") or "交接包恢复核验失败")),
                "details": ho_info,
            }
            handover_passed = ho_ok

        # 4. 安装目录完整性前后比对（size + mtime_ns + SHA-256，防止同名改写）
        after_snap = snapshot_dir_integrity(app_root)
        dir_integrity = compare_dir_integrity(before_snap, after_snap)

        # 5. 缺关键资源反例（独立副本删除 layouts.json，核验不弹窗、返回码 12、报告明确点名 layouts.json）
        copy_root = tmp_dir / "缺资源副本"
        shutil.copytree(app_root, copy_root, symlinks=True)
        # 若原安装目录为只读，需先为临时测试副本恢复当前用户写权限以便删除 layouts.json 及退出清理（绝不改动原安装目录）
        for dirpath, dirnames, filenames in os.walk(copy_root):
            try:
                os.chmod(dirpath, os.stat(dirpath).st_mode | 0o700)
            except OSError:
                pass
            for fn in filenames:
                fp = Path(dirpath) / fn
                if not fp.is_symlink():
                    try:
                        os.chmod(fp, fp.stat().st_mode | 0o600)
                    except OSError:
                        pass
        copy_exe = copy_root / exe.relative_to(app_root)
        lay = _find_layouts_inside_copy(copy_root)
        missing_guard: dict[str, Any] = {"ok": False, "exit_code": None, "error": "未找到副本内 layouts.json"}
        if lay is not None:
            lay.unlink()
            rc_miss, miss_info, err_miss = _invoke_with_report(
                copy_exe,
                [],
                cwd=tmp_dir,
                env=env,
                tmp_dir=tmp_dir,
                tag="missing_layout",
                timeout=30,
            )
            miss_list = list((miss_info or {}).get("missing") or [])
            miss_msg = str((miss_info or {}).get("message") or "")
            no_alert = (miss_info is not None and miss_info.get("native_alert_shown") is False)
            guard_ok = (
                rc_miss == 12
                and isinstance(miss_info, dict)
                and miss_info.get("ok") is False
                and ("layouts.json" in miss_list or "layouts.json" in miss_msg)
                and no_alert
            )
            missing_guard = {
                "ok": guard_ok,
                "exit_code": rc_miss,
                "native_alert_shown": (miss_info or {}).get("native_alert_shown"),
                "missing": miss_list,
                "error_code": (miss_info or {}).get("error_code"),
                "error": err_miss,
            }

        overall_ok = bool(ver_ok and diag_ok and chk_ok and handover_passed and dir_integrity["unchanged"] and missing_guard["ok"])
        report = _sanitize_obj(
            {
                "ok": overall_ok,
                "platform": platform.platform(),
                "channel": "report_file_json_no_stdout_dependency",
                "version_check": {"ok": ver_ok, "exit_code": rc_ver, "error": err_ver, "build_id": (ver_info or {}).get("build_id"), "app_name": (ver_info or {}).get("app_name")},
                "diagnostics_check": {"ok": diag_ok, "exit_code": rc_diag, "error": err_diag, "webview": (diag_info or {}).get("webview")},
                "self_check": {
                    "ok": chk_ok,
                    "exit_code": rc_chk,
                    "error": err_chk,
                    "passed": (chk_info or {}).get("passed"),
                    "total": (chk_info or {}).get("total"),
                },
                "handover_verification": handover_res,
                "install_dir_integrity": dir_integrity,
                "missing_resource_guard": missing_guard,
            }
        )
        return (0 if overall_ok else 1), report


def main() -> int:
    parser = argparse.ArgumentParser(description="答辩助手离线安装产物无人值守独立验收脚本")
    parser.add_argument("--exe", required=True, help="答辩助手可执行文件路径（Windows 答辩助手.exe 或 macOS 答辩助手）")
    parser.add_argument("--handover-bundle", help="可选：待真实恢复校验的跨平台交接包目录")
    parser.add_argument("--no-gui", action="store_true", help="跳过真实 GUI 窗口挂载，仅跑 --self-check")
    parser.add_argument("--report-out", help="可选：将总验收报告写入独立 UTF-8 JSON 文件")
    args = parser.parse_args()

    code, rep = verify_installed_exe(
        Path(args.exe),
        handover_bundle=Path(args.handover_bundle) if args.handover_bundle else None,
        with_gui=not args.no_gui,
    )
    txt = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.report_out:
        out_p = Path(args.report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(txt, encoding="utf-8")
    print(txt)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
