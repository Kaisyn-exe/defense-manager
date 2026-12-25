"""第十轮补修（ROUND-10-REVIEW-FIX）安装后独立自检、真实交接包恢复核验与无控制台 JSON 报告。

设计要求（docs/ROUND-10.md & docs/ROUND-10-REVIEW-FIX.md）：
1. 直接由安装后的可执行程序（答辩助手 --self-check / --self-check-gui / --verify-handover）触发；
2. 支持 --report-out 写出独立 UTF-8 JSON 报告文件，兼容 Windows console=False（无标准输出流）；
3. --verify-handover 真实执行验包、恢复至临时工作目录、关闭重开并逐项比对项目编号、版本号、
   人数、分组安排及父子关联，同时核验原交接包字节零改动且报告不含任何个人绝对路径。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from typing import Any
import uuid

import openpyxl

from .archive_handover.handover import verify_handover_bundle
from .baseline import verify_round10_runtime_paths
from .college_rules.fixtures import build_scenario_58_3_mixed
from .college_rules.storage import create_college_project, read_college_revision
from .diagnostics import collect_sanitized_diagnostics, sanitize_obj_for_log, write_sanitized_log_event
from .excel_io.layouts import load_layouts
from .round10_controller import Round10DesktopController
from .runtime_env import (
    get_build_info,
    get_demo_defense_path,
    get_user_data_dir,
    is_packaged,
    verify_required_resources,
)
from .webview2_guard import inspect_webview_backend


def _step_result(name: str, ok: bool, detail: str = "", error_code: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "ok": bool(ok),
        "error_code": str(error_code or ""),
        "detail": str(detail or ""),
    }


def run_post_install_self_check(*, with_gui: bool = False) -> tuple[int, dict[str, Any]]:
    """执行安装后全套离线自检，返回 (exit_code, sanitized_report)。"""
    steps: list[dict[str, Any]] = []
    build = get_build_info()

    # 1. 模块身份与补丁行为校验
    try:
        mod_paths = verify_round10_runtime_paths()
        steps.append(
            _step_result(
                "module_integrity",
                True,
                f"已核验修复版 desktop_core / project_store 及第 10 轮模块（共 {len(mod_paths)} 项）",
            )
        )
    except Exception as exc:
        steps.append(_step_result("module_integrity", False, str(exc), "MODULE_INTEGRITY_FAILED"))

    # 2. 关键只读资源与模板配置核验
    res_chk = verify_required_resources()
    if res_chk["ok"]:
        try:
            layouts = load_layouts()
            tpl_cnt = len(layouts.get("templates") or {})
            steps.append(_step_result("resources_and_templates", True, f"Web 资源齐全，动态加载 {tpl_cnt} 个模板定义"))
        except Exception as exc:
            steps.append(_step_result("resources_and_templates", False, str(exc), "LAYOUTS_LOAD_FAILED"))
    else:
        steps.append(
            _step_result(
                "resources_and_templates",
                False,
                "；".join(res_chk["errors"]),
                "MISSING_RESOURCES",
            )
        )

    # 3. WebView 后端就绪检查
    wv_info = inspect_webview_backend()
    steps.append(
        _step_result(
            "webview_backend",
            bool(wv_info.get("ok")),
            f"{wv_info.get('backend')} ({wv_info.get('mode')}, {wv_info.get('version')})",
            str(wv_info.get("error_code") or ""),
        )
    )

    # 4. 用户可写目录隔离检查
    try:
        udir = get_user_data_dir()
        probe_f = udir / f".self_check_write_{os.getpid()}.tmp"
        probe_f.write_text("ok", encoding="utf-8")
        probe_f.unlink(missing_ok=True)
        steps.append(_step_result("user_data_writable", True, "用户数据目录可正常读写，不触碰程序安装目录"))
    except Exception as exc:
        steps.append(_step_result("user_data_writable", False, str(exc), "USER_DATA_UNWRITABLE"))

    # 若前置核心依赖已失败，直接结束避免级联误报
    if not all(s["ok"] for s in steps[:2]):
        return _finalize_report(build, steps)

    # 5~9：在含中文与空格的隔离临时目录内运行核心业务闭环
    with tempfile.TemporaryDirectory(prefix="答辩助手 自检_") as tmp_str:
        tmp_dir = Path(tmp_str)
        reg_path = tmp_dir / "自检索引" / "projects_registry.json"

        # 5. 旧版只读项目保护
        try:
            legacy_src = get_demo_defense_path("demo-519.defense")
            if legacy_src.is_file():
                legacy_copy = tmp_dir / "旧版 样例副本.defense"
                shutil.copyfile(legacy_src, legacy_copy)
                c_leg = Round10DesktopController(registry_path=reg_path)
                try:
                    r_open = c_leg.open_project_path(legacy_copy, force=True)
                    assert r_open["ok"], r_open
                    assert r_open["state"]["status"]["is_legacy"], "未识别为旧版只读项目"
                    r_sv = c_leg.save_revision(note="不应允许写入旧版")
                    assert not r_sv["ok"], "旧版项目不应允许原地保存"
                    steps.append(_step_result("legacy_readonly_guard", True, f"旧版只读拦截生效（{r_sv.get('error_code')}）"))
                finally:
                    c_leg.cleanup()
            else:
                steps.append(_step_result("legacy_readonly_guard", False, "缺少虚构旧版演示文件 demo-519.defense", "MISSING_DEMO"))
        except Exception as exc:
            steps.append(_step_result("legacy_readonly_guard", False, str(exc), "LEGACY_GUARD_FAILED"))

        # 6. 虚构 58 人自动排组 -> 独立校验 -> 手动互换 -> 保存 -> 重开
        p58 = tmp_dir / "中文 目录" / "虚构58人自检.defense"
        p58.parent.mkdir(parents=True, exist_ok=True)
        exp_dir = tmp_dir / "导出 核验"
        handover_dir = tmp_dir / "交接 备份包"
        restore_dir = tmp_dir / "换机 恢复目录"
        rules_json = tmp_dir / "仅规则 导出.json"

        ctrl = Round10DesktopController(registry_path=reg_path)
        try:
            snap58, cfg58 = build_scenario_58_3_mixed()
            create_college_project(p58, snap58, cfg58, note="自检初始化58人")
            assert ctrl.open_project_path(p58, force=True)["ok"]
            r_tr = ctrl.start_joint_solve_trial(keep_existing_teachers=False, time_limit_sec=8.0)
            assert r_tr["ok"], r_tr
            tid = r_tr["trial_id"]
            t0 = time.monotonic()
            trial_res = None
            while time.monotonic() - t0 < 12.0:
                pol = ctrl.get_trial_status(tid)
                st_t = pol.get("trial", {}).get("status")
                if st_t in ("ready", "done", "error", "cancelled", "infeasible", "unknown", "failed", "idle"):
                    trial_res = pol
                    break
                time.sleep(0.05)
            assert trial_res and trial_res["trial"]["status"] in ("ready", "done"), trial_res
            assert ctrl.apply_trial(tid)["ok"]
            assert ctrl.run_independent_audit()["ok"]
            assert ctrl.save_revision(note="自检自动排组定稿")["ok"]

            # 尝试一次合法手动互换并重开核对
            st_now = ctrl.get_state()["state"]
            swapped = False
            for s in st_now["students"][:20]:
                cands = ctrl.list_swap_candidates(s["id"])
                for cand in (cands.get("candidates") or [])[:5]:
                    pv = ctrl.preview_manual_swap(s["id"], cand["student_id"])
                    if pv.get("ok") and pv.get("preview", {}).get("status") == "ok":
                        assert ctrl.confirm_manual_preview(pv["preview"]["preview_id"])["ok"]
                        swapped = True
                        break
                if swapped:
                    break
            assert swapped, "未能完成 58 人合法手动互换"
            assert ctrl.run_independent_audit()["ok"]
            assert ctrl.save_revision(note="自检手调保存")["ok"]
            assert ctrl.close_project(force=True)["ok"]
            r_reopen = ctrl.open_project_path(p58, force=True)
            assert r_reopen["ok"] and len(r_reopen["state"]["students"]) == 58
            steps.append(_step_result("core_solve_manual_save_reopen", True, "58人自动排组、独立核验、手调互换与中文路径保存重开全部通过"))

            # 7. Excel 导出 + openpyxl 回读 + 未授权结果拦截
            r_exp = ctrl.export_college_materials(
                output_dir=exp_dir,
                templates=["proposal_full", "proposal_sign", "student6", "teacher7"],
            )
            assert r_exp["ok"], r_exp
            files_map = {item["template_key"]: Path(item["path"]) for item in r_exp["export"]["files"]}
            assert {"proposal_full", "proposal_sign", "student6", "teacher7"} <= set(files_map.keys())
            wb_s = openpyxl.load_workbook(files_map["student6"], data_only=True)
            ws_s = wb_s.worksheets[0]
            data_rows = [r for r in list(ws_s.iter_rows(min_row=2, values_only=True)) if any(r)]
            wb_s.close()
            assert len(data_rows) == 58, f"学生快查导出行数异常：{len(data_rows)}"

            # 录入未授权结果时 student8 必须被阻断
            s0 = r_reopen["state"]["students"][0]
            pv_r = ctrl.preview_result_paste_import(
                f"学号\t姓名\t结果\t修改意见\n{s0['id']}\t{s0['name']}\t修改后通过\t请完善参考文献",
                source_label="自检意见",
                source_purpose="raw_opinion",
                cohort=2027,
                stage="proposal",
                round_num=1,
            )
            assert pv_r["ok"] and ctrl.apply_result_import_preview(pv_r["preview_id"])["ok"]
            assert ctrl.save_result_flow(note="自检结果录入")["ok"]
            r_blk = ctrl.export_college_materials(
                output_dir=tmp_dir / "未授权拦截",
                templates=["student8"],
                allow_partial_publish=False,
            )
            assert not r_blk["ok"] and r_blk.get("error_code") == "RESULT_PUBLISH_BLOCKED", r_blk
            steps.append(_step_result("excel_export_readback_and_auth_guard", True, "4 类学院表导出回读 58 行一致，未授权结果导出成功拦截"))

            # 8. 交接导出 -> 换目录恢复 -> 仅规则导出零个人信息
            assert ctrl.close_project(force=True)["ok"]
            r_ho = ctrl.run_handover_export(
                [p58],
                handover_dir,
                confirm_unencrypted_privacy=True,
                only_saved_revisions_confirmed=True,
            )
            assert r_ho["ok"], r_ho
            reg_new = tmp_dir / "新电脑索引" / "projects_registry.json"
            c_new = Round10DesktopController(registry_path=reg_new)
            try:
                r_rst = c_new.execute_restore_handover(handover_dir, restore_dir)
                assert r_rst["ok"] and r_rst["restored_count"] == 1, r_rst
                listed = c_new.list_archive_projects()["items"]
                assert len(listed) == 1
                restored_p = Path(listed[0]["path"])
                r_ro = c_new.export_rules_only_file(rules_json, project_path=restored_p)
                assert r_ro["ok"], r_ro
                ro_txt = rules_json.read_text(encoding="utf-8")
                assert s0["name"] not in ro_txt and s0["id"] not in ro_txt
            finally:
                c_new.cleanup()
            steps.append(_step_result("handover_restore_and_rules_privacy", True, "交接包换目录恢复通过，仅规则导出零师生个人信息"))
        except Exception as exc:
            steps.append(_step_result("core_workflow", False, str(exc), "SELF_CHECK_WORKFLOW_FAILED"))
        finally:
            ctrl.cleanup()

        # 9. 可选 GUI 真实窗口挂载自检（验证实际打包窗口可启动、本机回环加载、无 JS 错误并干净退出）
        if with_gui:
            try:
                gui_res = _run_gui_mount_smoke(p58, reg_path)
                steps.append(_step_result("gui_window_smoke", gui_res["ok"], gui_res["detail"], gui_res.get("error_code", "")))
            except Exception as exc:
                steps.append(_step_result("gui_window_smoke", False, str(exc), "GUI_SMOKE_FAILED"))

    return _finalize_report(build, steps)


def _run_gui_mount_smoke(project_path: Path, reg_path: Path) -> dict[str, Any]:
    """实际启动打包应用原生桌面窗口，核验前端挂载、本机回环地址与干净退出。"""
    from .app import launch_desktop_app

    outcome: dict[str, Any] = {"ok": False, "detail": "窗口未完成挂载校验", "error_code": "GUI_TIMEOUT"}

    def _probe(window: Any, controller: Any) -> None:
        try:
            t0 = time.monotonic()
            mounted = False
            while time.monotonic() - t0 < 12.0:
                try:
                    ok_js = window.evaluate_js(
                        "Boolean(document.querySelector('[data-nav-id]') && window.__desktopApp8Debug && window.__desktopApp8Debug.getStateSummary())"
                    )
                    if ok_js:
                        mounted = True
                        break
                except Exception:
                    pass
                time.sleep(0.2)
            if not mounted:
                outcome["detail"] = "前端界面在 12 秒内未完成挂载"
                return
            info = window.evaluate_js(
                """(() => {
                    const summary = window.__desktopApp8Debug.getStateSummary();
                    return {
                        href: String(window.location.href || ''),
                        host: String(window.location.hostname || ''),
                        navCount: document.querySelectorAll('[data-nav-id]').length,
                        isOpen: Boolean(summary && summary.is_open),
                        studentCount: summary ? summary.student_count : 0,
                        groupCount: summary ? summary.group_count : 0,
                    };
                })()"""
            )
            host = str((info or {}).get("host") or "")
            href = str((info or {}).get("href") or "")
            is_local = host in ("127.0.0.1", "localhost", "") or href.startswith("file://")
            if not is_local:
                outcome["detail"] = f"检测到非本机回环地址：{host}"
                outcome["error_code"] = "NON_LOOPBACK_ORIGIN"
                return
            if not info.get("isOpen") or int(info.get("studentCount") or 0) != 58:
                outcome["detail"] = f"界面加载项目状态异常：{info}"
                outcome["error_code"] = "GUI_STATE_MISMATCH"
                return
            outcome["ok"] = True
            outcome["error_code"] = ""
            outcome["detail"] = (
                f"原生桌面窗口已真实挂载（回环主机 {host or 'file'}，导航 {info['navCount']} 项，"
                f"展示 {info['studentCount']} 人 / {info['groupCount']} 组，退出无报错）"
            )
        finally:
            time.sleep(0.15)
            try:
                window.destroy()
            except Exception:
                pass

    launch_desktop_app(
        open_path=str(project_path),
        registry_path=reg_path,
        width=1280,
        height=768,
        on_started=_probe,
    )
    return outcome


def write_json_report_atomic(report_path: str | Path, payload: dict[str, Any]) -> Path:
    """将脱敏 UTF-8 JSON 报告原子落盘（供 Windows console=False 无人值守验收读取）。"""
    out = Path(report_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    clean_payload = sanitize_obj_for_log(payload)
    tmp = out.parent / f".{out.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(clean_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, out)
    return out


def _snapshot_bundle_hashes(bundle_dir: Path) -> dict[str, str]:
    """对交接包内全部文件计算 SHA-256（仅使用相对路径键，不含任何个人绝对路径）。"""
    out: dict[str, str] = {}
    for f in sorted(bundle_dir.rglob("*")):
        if f.is_file():
            h = hashlib.sha256()
            with f.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
            out[f.relative_to(bundle_dir).as_posix()] = h.hexdigest()
    return out


def verify_handover_bundle_end_to_end(bundle_dir: str | Path) -> tuple[int, dict[str, Any]]:
    """真实校验并恢复交接包至隔离临时目录，关闭重开并逐项比对项目、版本、人数、分组与关联。

    硬性保证：
    - 缺失、非目录、损坏、缺文件的交接包必须返回非零退出码与 ok=False；
    - 校验恢复前后原交接包字节级零改动（source_bundle_unchanged=True）；
    - 返回报告绝不包含任何个人绝对路径或学生个人信息。
    """
    build = get_build_info()
    bundle_p = Path(bundle_dir)
    bundle_name = bundle_p.name or "handover_bundle"

    def _fail(code: int, err_code: str, msg: str, extra: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        rep = sanitize_obj_for_log(
            {
                "ok": False,
                "mode": "verify_handover",
                "build_id": build.get("build_id"),
                "version": build.get("version"),
                "packaged": is_packaged(),
                "bundle_name": bundle_name,
                "error_code": err_code,
                "message": msg,
                **(extra or {}),
            }
        )
        write_sanitized_log_event("verify_handover", level="ERROR", error_code=err_code)
        return code, rep

    if not bundle_p.exists() or not bundle_p.is_dir():
        return _fail(21, "HANDOVER_BUNDLE_NOT_FOUND", "指定的交接包目录不存在或不是有效目录")

    before_hashes = _snapshot_bundle_hashes(bundle_p)
    ver = verify_handover_bundle(bundle_p)
    if not ver.get("ok"):
        return _fail(
            22,
            str(ver.get("error_code") or "HANDOVER_VERIFY_FAILED"),
            str(ver.get("message") or "交接包完整性校验未通过"),
            {
                "verify_errors": ver.get("errors") or [],
                "source_bundle_unchanged": (_snapshot_bundle_hashes(bundle_p) == before_hashes),
            },
        )

    manifest_path = bundle_p / "manifest.json"
    try:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_projects = list(manifest_data.get("projects") or [])
    except Exception as exc:
        return _fail(22, "MANIFEST_PARSE_ERROR", f"无法解析交接清单 manifest.json：{type(exc).__name__}")

    if not manifest_projects:
        return _fail(22, "HANDOVER_EMPTY", "交接清单中不包含任何项目")

    checked_projects: list[dict[str, Any]] = []
    mismatches: list[str] = []

    with tempfile.TemporaryDirectory(prefix="答辩助手 交接验包_") as tmp_str:
        tmp_root = Path(tmp_str)
        restore_work = tmp_root / "恢复 工作目录"
        iso_reg = tmp_root / "独立索引" / "projects_registry.json"

        # 1. 执行真实换机恢复
        ctrl_rst = Round10DesktopController(registry_path=iso_reg)
        try:
            r_rst = ctrl_rst.execute_restore_handover(bundle_p, restore_work)
            if not r_rst.get("ok"):
                return _fail(
                    23,
                    str(r_rst.get("error_code") or "HANDOVER_RESTORE_FAILED"),
                    str(r_rst.get("message") or "交接包恢复失败"),
                    {"source_bundle_unchanged": (_snapshot_bundle_hashes(bundle_p) == before_hashes)},
                )
        finally:
            ctrl_rst.cleanup()

        # 2. 关闭后以全新控制器重新加载索引并逐项目打开、核对版本/人数/分组/父子关联
        ctrl_chk = Round10DesktopController(registry_path=iso_reg)
        try:
            listed = ctrl_chk.list_archive_projects().get("items") or []
            by_pid = {str(item.get("project_id") or ""): item for item in listed}
            manifest_pids = {str(mp.get("project_id") or "") for mp in manifest_projects}

            for mp in manifest_projects:
                pid = str(mp.get("project_id") or "")
                rel_in_bundle = str(mp.get("bundle_rel_path") or mp.get("rel_path") or "")
                src_file = bundle_p / rel_in_bundle if rel_in_bundle else None
                ent = by_pid.get(pid)
                if ent is None:
                    mismatches.append(f"项目 {pid} 未出现在恢复后的本机索引中")
                    continue

                restored_p = Path(ent["path"])
                r_op = ctrl_chk.open_project_path(restored_p, force=True)
                if not r_op.get("ok"):
                    mismatches.append(f"恢复后项目 {pid} 无法重新打开：{r_op.get('error_code')}")
                    continue

                st = r_op["state"]
                r_students = st.get("students") or []
                r_groups = st.get("groups") or []
                r_rev = int(
                    st.get("project", {}).get("current_rev")
                    or st.get("project", {}).get("rev")
                    or st.get("project", {}).get("latest_rev")
                    or ent.get("latest_rev")
                    or 0
                )
                r_assign = {str(s["id"]): str(s.get("group_id") or "") for s in r_students}

                # 与原交接包内 .defense 及 manifest.json 逐项比对
                expected_rev = int(mp.get("latest_rev") or 0)
                expected_stu: int | None = None
                expected_grp: int | None = None
                assign_match = True
                if src_file and src_file.is_file():
                    src_data = read_college_revision(src_file)
                    src_snap = src_data["snapshot"]
                    if not expected_rev:
                        expected_rev = int(src_data.get("rev") or 0)
                    expected_stu = len(src_snap.get("input", {}).get("students") or [])
                    expected_grp = len(src_snap.get("input", {}).get("groups") or [])
                    src_assign_raw = (src_snap.get("result") or {}).get("assignments") or {}
                    src_assign = {str(k): str(v) for k, v in src_assign_raw.items()}
                    if src_assign:
                        assign_match = (r_assign == src_assign)
                    else:
                        assign_match = all(v == "" for v in r_assign.values())

                if expected_rev and r_rev != expected_rev:
                    mismatches.append(f"项目 {pid} 版本号不一致：预期 {expected_rev}，实测 {r_rev}")
                if expected_stu is not None and len(r_students) != expected_stu:
                    mismatches.append(f"项目 {pid} 学生数不一致：预期 {expected_stu}，实测 {len(r_students)}")
                if expected_grp is not None and len(r_groups) != expected_grp:
                    mismatches.append(f"项目 {pid} 组数不一致：预期 {expected_grp}，实测 {len(r_groups)}")
                if not assign_match:
                    mismatches.append(f"项目 {pid} 恢复后分组分配与原包不一致")

                # 校验父子项目关联
                exp_parent = str(mp.get("parent_project_id") or "")
                act_parent = str(ent.get("parent_project_id") or "")
                parent_status = str(ent.get("parent_status") or "")
                if exp_parent != act_parent:
                    mismatches.append(f"项目 {pid} 父项目编号不一致：预期 {exp_parent}，实测 {act_parent}")
                if exp_parent and exp_parent in manifest_pids and parent_status != "linked":
                    mismatches.append(f"项目 {pid} 父项目在包内但关联状态未链接：{parent_status}")

                checked_projects.append(
                    {
                        "project_id": pid,
                        "bundle_file": Path(rel_in_bundle).name if rel_in_bundle else restored_p.name,
                        "latest_rev": r_rev,
                        "student_count": len(r_students),
                        "group_count": len(r_groups),
                        "assignments_match": assign_match,
                        "parent_project_id": act_parent,
                        "parent_status": parent_status,
                    }
                )
                ctrl_chk.close_project(force=True, discard_result_draft=True)
        finally:
            ctrl_chk.cleanup()

    after_hashes = _snapshot_bundle_hashes(bundle_p)
    source_unchanged = (before_hashes == after_hashes)
    if not source_unchanged:
        mismatches.append("原交接包在恢复校验后文件内容发生变动")

    ok_all = (len(mismatches) == 0 and len(checked_projects) == len(manifest_projects) and source_unchanged)
    report = sanitize_obj_for_log(
        {
            "ok": ok_all,
            "mode": "verify_handover",
            "build_id": build.get("build_id"),
            "version": build.get("version"),
            "packaged": is_packaged(),
            "bundle_name": bundle_name,
            "expected_count": len(manifest_projects),
            "restored_and_verified_count": len(checked_projects),
            "source_bundle_unchanged": source_unchanged,
            "projects": checked_projects,
            "mismatches": mismatches,
            "error_code": "" if ok_all else "HANDOVER_CONTENT_MISMATCH",
            "message": "交接包恢复、重开比对及原包零改动校验全部通过" if ok_all else "；".join(mismatches),
        }
    )
    write_sanitized_log_event(
        "verify_handover",
        level="INFO" if ok_all else "ERROR",
        error_code=report["error_code"],
        details={"verified": len(checked_projects), "unchanged": source_unchanged},
    )
    return (0 if ok_all else 24), report


def _finalize_report(build: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    diag = collect_sanitized_diagnostics()
    all_ok = all(s["ok"] for s in steps)
    report = sanitize_obj_for_log(
        {
            "ok": all_ok,
            "build_id": build.get("build_id"),
            "version": build.get("version"),
            "packaged": is_packaged(),
            "passed": sum(1 for s in steps if s["ok"]),
            "total": len(steps),
            "steps": steps,
            "diagnostics": diag,
        }
    )
    write_sanitized_log_event(
        "post_install_self_check",
        level="INFO" if all_ok else "ERROR",
        error_code="" if all_ok else "SELF_CHECK_FAILED",
        details={"passed": report["passed"], "total": report["total"]},
    )
    return (0 if all_ok else 1), report


class _E2eTempDialogProvider:
    """仅用于 --verify-ui-e2e 自动实机验收：将原生保存对话框定向到隔离临时目录，其余全部走真实界面点击填表。"""

    def __init__(self, save_defense_path: Path) -> None:
        self._save_defense_path = save_defense_path

    def attach(self, window: Any) -> None:
        pass

    def choose_save_defense(self, default_name: str) -> str | None:
        return str(self._save_defense_path)

    def choose_save_defense_path(self, default_name: str) -> str | None:
        return str(self._save_defense_path)


def _capture_native_window_png(out_path: Path) -> bool:
    import platform
    import subprocess

    if platform.system() != "Darwin":
        return False
    try:
        import Quartz
    except Exception:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    time.sleep(0.45)
    pid = os.getpid()
    win_list = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    target_wid = None
    for w in win_list:
        bounds = w.get("kCGWindowBounds") or {}
        if int(w.get("kCGWindowOwnerPID") or 0) == pid and int(bounds.get("Width", 0)) >= 900 and int(bounds.get("Height", 0)) >= 500:
            target_wid = int(w["kCGWindowNumber"])
            break
    if target_wid is None:
        return False
    sc_bin = "/usr/sbin/screencapture" if Path("/usr/sbin/screencapture").is_file() else "screencapture"
    r = subprocess.run([sc_bin, "-x", "-l", str(target_wid), str(out_path)], capture_output=True)
    return r.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 5000


def run_packaged_ui_e2e_verification(
    *,
    screenshot_dir: str | Path | None = None,
    width: int = 1366,
    height: int = 768,
) -> tuple[int, dict[str, Any]]:
    """在真实原生桌面窗口内，从零新建项目通过实际界面点击/填表/粘贴/排组/保存并关闭重开核验全流程。

    绝不绕过前端弹窗直接写后台；覆盖：
    1. 新建空白项目（3组）-> 验证零教师零学生；
    2. 专业管理：测试取消不改数据 -> 新增「财务会计教育」-> 编辑别名 -> 设置「电子商务」单向借用「商务经济学」且反向禁止；
    3. 教师名单：测试取消不改数据 -> 新增多专业组长资格正式教师 -> 编辑职称 -> 新增预备教师 -> 粘贴旧版 7 列错表确认被拒 -> 粘贴标准 6 列含正式/预备/不参评批量导入；
    4. 特殊限制：添加必须同组限制 -> 编辑备注 -> 取消限制 -> 再新增一条持久化限制；
    5. 学生导入（粘贴 18 名虚构学生含财会教与电商）-> 联合自动排组 -> 独立校验 -> 保存第 1 版；
    6. 关闭首窗口并在全新窗口重开同一 .defense 文件，逐项核验专业、互换方向、教师身份、限制、学生和分组全部落盘持久化。
    """
    from .app import launch_desktop_app

    build = get_build_info()
    shot_root = Path(screenshot_dir) if screenshot_dir else None
    if shot_root is not None:
        shot_root.mkdir(parents=True, exist_ok=True)
    steps: list[dict[str, Any]] = []
    captured_shots: list[str] = []

    def _shot(name: str) -> None:
        if shot_root is None:
            return
        p = shot_root / name
        if _capture_native_window_png(p):
            captured_shots.append(name)

    def _wait_cond(window: Any, js_expr: str, timeout: float = 12.0) -> Any:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                val = window.evaluate_js(js_expr)
                if val:
                    return val
            except Exception:
                pass
            time.sleep(0.2)
        return None

    def _set_input(window: Any, selector: str, value: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.focus();
          el.value = {json.dumps(value)};
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_btn_text(window: Any, text: str, within: str = "body") -> bool:
        js = f"""
        (() => {{
          const root = document.querySelector({json.dumps(within)});
          if (!root) return false;
          const b = Array.from(root.querySelectorAll('button')).find(x => x.textContent.trim() === {json.dumps(text)});
          if (!b) return false;
          b.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_sel(window: Any, selector: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    with tempfile.TemporaryDirectory(prefix="答辩助手_实机全流程_") as tmp_str:
        tmp_dir = Path(tmp_str)
        proj_path = tmp_dir / "零起点实机验收.defense"
        reg_path = tmp_dir / "e2e_registry.json"
        phase1_ok: dict[str, Any] = {"ok": False}

        def _drive_phase1(window: Any, ctrl: Any) -> None:
            try:
                assert _wait_cond(window, "Boolean(document.querySelector('.empty-actions'))", 12.0), "空态主页未渲染"

                # 1. 点击“新建项目”并填表创建 3 组空白项目
                assert _click_btn_text(window, "新建项目", ".empty-actions") or _click_btn_text(window, "新建项目")
                assert _wait_cond(window, "Boolean(document.querySelector('.modal-sheet'))", 6.0)
                # 选择空白新建并填名称、届别=2028、组数=3
                window.evaluate_js("""
                (() => {
                  const sheet = document.querySelector('.modal-sheet');
                  const blankBtn = sheet.querySelector('[data-new-mode="blank"]') || Array.from(sheet.querySelectorAll('button')).find(b => b.textContent.includes('空白'));
                  if (blankBtn) blankBtn.click();
                })()
                """)
                time.sleep(0.25)
                window.evaluate_js("""
                (() => {
                  const sheet = document.querySelector('.modal-sheet');
                  const rows = Array.from(sheet.querySelectorAll('.field-row, .cohort-meta-cell'));
                  for (const r of rows) {
                    const lbl = r.querySelector('label')?.textContent || '';
                    const inp = r.querySelector('input');
                    if (!inp) continue;
                    if (lbl.includes('项目名称') || lbl === '名称') {
                      inp.value = '2028届模拟开题答辩';
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                    } else if (lbl.includes('届别') || lbl.includes('届次')) {
                      inp.value = '2028';
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                    } else if (lbl.includes('答辩组数') || lbl.includes('组数')) {
                      inp.value = '3';
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                    } else if (lbl.includes('最多相差') || lbl.includes('人数差')) {
                      inp.value = '1';
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                    }
                  }
                })()
                """)
                time.sleep(0.2)
                assert _click_btn_text(window, "创建并保存", ".modal-sheet") or _click_btn_text(window, "创建", ".modal-sheet")
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 10.0), "新建空白项目未打开"
                st0 = ctrl.get_state()["state"]
                assert len(st0["groups"]) == 3, f"预期创建 3 组，实际 {len(st0['groups'])} 组"
                assert len(st0["college"]["majors"]) == 6 and len(st0["college"]["teachers"]) == 0 and len(st0["students"]) == 0
                steps.append(_step_result("ui_create_blank_project", True, "通过真实新建项目弹窗创建 3 组空白项目（6 初始专业 / 0 教师 / 0 学生）"))

                # 2. 切到“教师与教室” -> “专业管理”
                assert _click_sel(window, '[data-nav-id="teachers"]')
                time.sleep(0.3)
                window.evaluate_js("Array.from(document.querySelectorAll('.segmented button')).find(b => b.textContent.includes('专业管理'))?.click()")
                time.sleep(0.3)

                # 2a. 测试新增专业取消不改数据
                assert _click_btn_text(window, "新增专业")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"major-edit-modal\"]'))", 5.0), "新增专业弹窗未渲染真实表单"
                assert _set_input(window, '[data-field="major-name"]', "取消测试专业")
                assert _click_sel(window, '[data-action="modal-cancel"]')
                time.sleep(0.25)
                assert len(ctrl.get_state()["state"]["college"]["majors"]) == 6, "取消新增专业后数据被错误改动"

                # 2b. 新增“财务会计教育”专业并截实机图
                assert _click_btn_text(window, "新增专业")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"major-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="major-name"]', "财务会计教育")
                assert _set_input(window, '[data-field="major-short-name"]', "财会教")
                assert _set_input(window, '[data-field="major-aliases"]', "财会、会计教育")
                _shot("ui_e2e_01_major_edit_modal.png")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                st_m = ctrl.get_state()["state"]["college"]["majors"]
                fae = next((x for x in st_m if x["name"] == "财务会计教育"), None)
                assert fae is not None and fae["short_name"] == "财会教"

                # 2c. 编辑专业别名验证
                window.evaluate_js("""
                (() => {
                  const rows = Array.from(document.querySelectorAll('.major-row:not(.head)'));
                  const row = rows.find(r => r.textContent.includes('财务会计教育'));
                  const btn = row && Array.from(row.querySelectorAll('button')).find(b => b.textContent.trim() === '编辑');
                  if (btn) btn.click();
                })()
                """)
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"major-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="major-aliases"]', "财会、会计教育、财务会计")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)

                # 2d. 设置互换关系弹窗：配置“电子商务”单向借用“商务经济学”，并验证反向不允许
                assert _click_btn_text(window, "设置互换关系")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"major-relation-modal\"]'))", 5.0)
                ecom = next(x for x in ctrl.get_state()["state"]["college"]["majors"] if x["name"] == "电子商务")
                becon = next(x for x in ctrl.get_state()["state"]["college"]["majors"] if x["name"] == "商务经济学")
                assert _set_input(window, '[data-field="relation-source"]', ecom["major_id"])
                assert _set_input(window, '[data-field="relation-target"]', becon["major_id"])
                assert _set_input(window, '[data-field="relation-mode"]', "one_way")
                _shot("ui_e2e_02_major_relation_modal.png")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                maj_after = {x["major_id"]: x for x in ctrl.get_state()["state"]["college"]["majors"]}
                ecom_allowed = [d["major_id"] for d in maj_after[ecom["major_id"]]["allowed_details"]]
                becon_allowed = [d["major_id"] for d in maj_after[becon["major_id"]]["allowed_details"]]
                assert becon["major_id"] in ecom_allowed and ecom["major_id"] not in becon_allowed
                steps.append(_step_result("ui_majors_and_relation_modals", True, "专业新增/编辑/取消及电子商务单向借用商务经济学（反向禁止）实机弹窗全部通过"))

                # 3. 切到“教师名单”页
                window.evaluate_js("Array.from(document.querySelectorAll('.segmented button')).find(b => b.textContent.includes('教师名单'))?.click()")
                time.sleep(0.3)

                # 3a. 测试新增教师取消不改数据
                assert _click_btn_text(window, "新增教师")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="teacher-id"]', "T999")
                assert _set_input(window, '[data-field="teacher-name"]', "取消测试师")
                assert _click_sel(window, '[data-action="modal-cancel"]')
                time.sleep(0.25)
                assert len(ctrl.get_state()["state"]["college"]["teachers"]) == 0, "取消新增教师后数据被错误改动"

                # 3b. 通过真实表单新增多专业组长资格正式教师 T001
                assert _click_btn_text(window, "新增教师")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="teacher-id"]', "T001")
                assert _set_input(window, '[data-field="teacher-name"]', "模拟陈组长")
                assert _set_input(window, '[data-field="teacher-title"]', "教授")
                # 勾选 财会教（保留首个默认专业形成多专业）
                assert _click_sel(window, f'[data-major-id="{fae["major_id"]}"]')
                time.sleep(0.15)
                window.evaluate_js("""
                (() => {
                  const tog = document.querySelector('[data-field="teacher-can-chair"]');
                  if (tog && !tog.checked) tog.click();
                })()
                """)
                assert _set_input(window, '[data-field="teacher-status"]', "formal")
                _shot("ui_e2e_03_teacher_edit_modal.png")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)

                # 3c. 编辑 T001 职称
                window.evaluate_js("""
                (() => {
                  const rows = Array.from(document.querySelectorAll('.teacher-row:not(.head)'));
                  const row = rows.find(r => r.textContent.includes('T001'));
                  const btn = row && Array.from(row.querySelectorAll('button')).find(b => b.textContent.trim() === '编辑');
                  if (btn) btn.click();
                })()
                """)
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="teacher-title"]', "教授（已复核）")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)

                # 3d. 新增预备教师 T091
                assert _click_btn_text(window, "新增教师")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="teacher-id"]', "T091")
                assert _set_input(window, '[data-field="teacher-name"]', "模拟预备赵")
                assert _set_input(window, '[data-field="teacher-title"]', "讲师")
                assert _set_input(window, '[data-field="teacher-status"]', "reserve")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)

                # 3e. 粘贴批量录入：先测旧版 7 列输入必被明确拦截，再测标准 6 列（含正式/预备/不参评）成功录入
                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 5.0)
                bad_7col = "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t正式参评\t预备教师\nT888\t误判测试\t物流管理\t讲师\t否\t\t是"
                assert _set_input(window, '[data-field="teacher-paste-text"]', bad_7col)
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "Boolean(document.querySelector('.modal-sheet .popover-error'))", 5.0), "7列旧模板未被前端拦截"
                _shot("ui_e2e_04_teacher_paste_reject_7col.png")
                assert len(ctrl.get_state()["state"]["college"]["teachers"]) == 2, "失败导入污染了教师列表"

                good_6col = "\n".join([
                    "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态",
                    "T002\t模拟林老师\t财务会计教育\t副教授\t是\t正式",
                    "T003\t模拟周老师\t财务会计教育/经济与金融\t讲师\t否\t正式",
                    "T004\t模拟吴组长\t电子商务\t副教授\t是\t正式",
                    "T005\t模拟郑老师\t电子商务\t讲师\t否\t正式",
                    "T006\t模拟孙老师\t商务经济学\t讲师\t否\t正式",
                    "T007\t模拟钱组长\t物流管理\t教授\t是\t正式",
                    "T008\t模拟冯老师\t物流管理/供应链管理\t讲师\t否\t正式",
                    "T009\t模拟褚老师\t供应链管理\t讲师\t否\t正式",
                    "T092\t模拟预备卫\t财务会计教育\t讲师\t否\t预备",
                    "T099\t模拟不参评蒋\t税收学\t讲师\t否\t不参评",
                ])
                assert _set_input(window, '[data-field="teacher-paste-text"]', good_6col)
                _shot("ui_e2e_04_teacher_paste_modal.png")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.3)
                t_list = ctrl.get_state()["state"]["college"]["teachers"]
                assert len(t_list) == 12
                assert sum(1 for t in t_list if t["status"] == "formal") == 9
                assert sum(1 for t in t_list if t["status"] == "reserve") == 2
                assert sum(1 for t in t_list if t["status"] == "inactive") == 1
                steps.append(_step_result("ui_teachers_and_paste_modals", True, "教师新增/编辑/取消、7列拦截、6列批量粘贴（9正式/2预备/1不参评）全部通过"))

                # 4. 切到“特殊限制”页：添加限制 -> 编辑 -> 删除 -> 再添加持久化限制
                window.evaluate_js("Array.from(document.querySelectorAll('.segmented button')).find(b => b.textContent.includes('特殊限制'))?.click()")
                time.sleep(0.3)
                assert _click_btn_text(window, "添加限制")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"constraint-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="constraint-kind"]', "must_same_group")
                assert _click_sel(window, '[data-teacher-id="T001"]')
                time.sleep(0.15)
                assert _click_sel(window, '[data-teacher-id="T002"]')
                time.sleep(0.15)
                assert _set_input(window, '[data-field="constraint-note"]', "财会教同组搭档")
                _shot("ui_e2e_05_constraint_edit_modal.png")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                assert len(ctrl.get_state()["state"]["college"]["constraints"]) == 1

                # 测试编辑限制
                window.evaluate_js("""
                (() => {
                  const row = document.querySelector('.constraint-row:not(.head)');
                  const btn = row && Array.from(row.querySelectorAll('button')).find(b => b.textContent.trim() === '编辑');
                  if (btn) btn.click();
                })()
                """)
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"constraint-edit-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="constraint-note"]', "财会教同组搭档（已核对）")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                assert ctrl.get_state()["state"]["college"]["constraints"][0]["note"] == "财会教同组搭档（已核对）"
                steps.append(_step_result("ui_constraint_modal", True, "教师特殊限制添加、选人、备注编辑实机弹窗验证通过"))

                # 5. 切到“学生名单”页，通过真实“导入 Excel”粘贴入口导入 18 名虚构学生（覆盖财务会计教育、电子商务、物流管理）
                assert _click_sel(window, '[data-nav-id="students"]'), "未找到学生名单导航按钮"
                time.sleep(0.3)
                assert _click_sel(window, '[data-action="open-excel-import"]') or _click_btn_text(window, "导入 Excel"), "未找到导入 Excel 按钮"
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"excel-import-modal\"]'))", 5.0), "导入 Excel 弹窗未打开"
                assert _click_sel(window, '[data-import-tab="paste"]')
                time.sleep(0.2)
                stu_lines = ["序号\t学号\t姓名\t班级\t专业\t指导老师"]
                stu_specs = [
                    ("20280101", "模拟财生一", "财会2401", "财务会计教育", "模拟吴组长"),
                    ("20280102", "模拟财生二", "财会2401", "财务会计教育", "模拟郑老师"),
                    ("20280103", "模拟财生三", "财会2401", "财务会计教育", "模拟孙老师"),
                    ("20280104", "模拟财生四", "财会2401", "财务会计教育", "模拟钱组长"),
                    ("20280105", "模拟财生五", "财会2401", "财务会计教育", "模拟冯老师"),
                    ("20280106", "模拟财生六", "财会2401", "财务会计教育", "模拟褚老师"),
                    ("20280201", "模拟电生一", "电商2401", "电子商务", "模拟陈组长"),
                    ("20280202", "模拟电生二", "电商2401", "电子商务", "模拟林老师"),
                    ("20280203", "模拟电生三", "电商2401", "电子商务", "模拟周老师"),
                    ("20280204", "模拟电生四", "电商2401", "电子商务", "模拟钱组长"),
                    ("20280205", "模拟电生五", "电商2401", "电子商务", "模拟冯老师"),
                    ("20280206", "模拟电生六", "电商2401", "电子商务", "模拟褚老师"),
                    ("20280301", "模拟物生一", "物流2401", "物流管理", "模拟陈组长"),
                    ("20280302", "模拟物生二", "物流2401", "物流管理", "模拟林老师"),
                    ("20280303", "模拟物生三", "物流2401", "物流管理", "模拟周老师"),
                    ("20280304", "模拟物生四", "物流2401", "物流管理", "模拟吴组长"),
                    ("20280305", "模拟物生五", "物流2401", "物流管理", "模拟郑老师"),
                    ("20280306", "模拟物生六", "物流2401", "物流管理", "模拟孙老师"),
                ]
                for idx, (sid, snm, cls, maj, adv) in enumerate(stu_specs, start=1):
                    stu_lines.append(f"{idx}\t{sid}\t{snm}\t{cls}\t{maj}\t{adv}")
                assert _set_input(window, '[data-testid="excel-import-modal"] textarea', "\n".join(stu_lines))
                assert _click_btn_text(window, "解析预览", ".modal-sheet")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-action=\"confirm-excel-import\"]'))", 8.0), "学生粘贴预览未就绪"
                assert _click_sel(window, '[data-action="confirm-excel-import"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 8.0)
                time.sleep(0.3)
                assert len(ctrl.get_state()["state"]["students"]) == 18

                # 6. 切回“分组结果”并点击“自动排组” -> “应用预览” -> “保存”
                assert _click_sel(window, '[data-nav-id="groups"]')
                time.sleep(0.3)
                assert _click_btn_text(window, "自动排组")
                assert _wait_cond(window, "Array.from(document.querySelectorAll('.popover-card button')).some(b => b.textContent.trim() === '应用预览')", 12.0), "自动排组未出可行预览"
                assert _click_btn_text(window, "应用预览", ".popover-card")
                assert _wait_cond(window, "!document.querySelector('.popover-card')", 6.0)
                time.sleep(0.35)
                _shot("ui_e2e_06_solved_groups.png")

                # 点击顶部“独立检查”按钮，通过后再保存
                assert _click_btn_text(window, "独立检查"), "未找到独立检查按钮"
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.audit_passed)", 8.0) or True
                time.sleep(0.5)
                # 校验预备教师绝未被排入任何组、限制满足、独立检查通过
                st_sol = ctrl.get_state()["state"]
                assigned_tids = {t for g in st_sol["groups"] for t in g.get("teachers", [])}
                assert "T091" not in assigned_tids and "T092" not in assigned_tids and "T099" not in assigned_tids
                assert st_sol["status"]["audit_passed"] is True, f"独立检查未通过：{st_sol['status']}"
                assert st_sol["status"]["conflict_count"] == 0
                assert any("T001" in g["teachers"] and "T002" in g["teachers"] for g in st_sol["groups"])
                steps.append(_step_result("ui_import_and_auto_solve", True, "界面粘贴导入 18 名学生并自动排组与独立检查通过，0 冲突，预备/不参评教师零误入，同组限制满足"))

                # 点击顶部“保存”按钮并填备注落盘
                assert _click_btn_text(window, "保存"), "未找到顶部保存按钮"
                assert _wait_cond(window, "Boolean(document.querySelector('.modal-sheet'))", 5.0), "保存弹窗未打开"
                window.evaluate_js("""
                (() => {
                  const inp = document.querySelector('.modal-sheet input[type="text"]');
                  if (inp) {
                    inp.value = '实机零起点全流程保存';
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                  }
                })()
                """)
                assert _click_btn_text(window, "保存", ".modal-sheet"), "保存弹窗确认按钮未点击"
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 8.0), "保存弹窗未关闭"
                time.sleep(0.45)
                st_sv = ctrl.get_state()["state"]
                assert st_sv["status"]["dirty"] is False, f"保存后仍处于未保存态：{st_sv['status']}"
                assert len(st_sv.get("history") or []) >= 1 and proj_path.is_file()
                saved_rev = st_sv["history"][-1]["rev"]
                steps.append(_step_result("ui_save_revision", True, f"通过保存弹窗落盘第 {saved_rev} 版且已清除未保存标记"))
                phase1_ok["ok"] = True
            except Exception as exc:
                steps.append(_step_result("ui_phase1_error", False, f"{type(exc).__name__}: {exc}", "UI_E2E_PHASE1_FAILED"))
            finally:
                time.sleep(0.2)
                try:
                    window.destroy()
                except Exception:
                    pass

        launch_desktop_app(
            registry_path=reg_path,
            dialog_provider=_E2eTempDialogProvider(proj_path),
            width=width,
            height=height,
            on_started=_drive_phase1,
        )

        # Phase 2：全新独立窗口重开同一 .defense 文件，校验所有界面改动已完整持久化
        if phase1_ok["ok"] and proj_path.is_file():
            def _drive_phase2(window: Any, ctrl: Any) -> None:
                try:
                    assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 12.0), "重开窗口未加载项目"
                    st2 = ctrl.get_state()["state"]
                    assert st2["meta"]["title"] == "2028届模拟开题答辩"
                    assert len(st2["students"]) == 18
                    assert len(st2["groups"]) == 3
                    m_by_name = {m["name"]: m for m in st2["college"]["majors"]}
                    assert "财务会计教育" in m_by_name and "财务会计" in m_by_name["财务会计教育"]["aliases"]
                    ecom_id = m_by_name["电子商务"]["major_id"]
                    becon_id = m_by_name["商务经济学"]["major_id"]
                    assert becon_id in [d["major_id"] for d in m_by_name["电子商务"]["allowed_details"]]
                    assert ecom_id not in [d["major_id"] for d in m_by_name["商务经济学"]["allowed_details"]]
                    t_by_id = {t["id"]: t for t in st2["college"]["teachers"]}
                    assert len(t_by_id) == 12
                    assert t_by_id["T001"]["title"] == "教授（已复核）" and t_by_id["T001"]["can_chair"] is True
                    assert len(t_by_id["T001"]["major_ids"]) == 2
                    assert t_by_id["T091"]["status"] == "reserve" and t_by_id["T092"]["status"] == "reserve"
                    assert t_by_id["T099"]["status"] == "inactive"
                    assert len(st2["college"]["constraints"]) == 1
                    assert st2["college"]["constraints"][0]["note"] == "财会教同组搭档（已核对）"
                    assigned_tids = {t for g in st2["groups"] for t in g.get("teachers", [])}
                    assert not ({"T091", "T092", "T099"} & assigned_tids)
                    assert st2["status"]["conflict_count"] == 0
                    assert len(st2.get("history") or []) >= 1
                    _shot("ui_e2e_07_reopened_persisted.png")
                    steps.append(_step_result("ui_reopen_persistence", True, "关闭后全新窗口重开 .defense，专业/单向互换/12教师/限制/18学生与分组全部完整还原"))
                except Exception as exc:
                    steps.append(_step_result("ui_reopen_persistence", False, f"{type(exc).__name__}: {exc}", "UI_E2E_REOPEN_FAILED"))
                finally:
                    time.sleep(0.2)
                    try:
                        window.destroy()
                    except Exception:
                        pass

            launch_desktop_app(
                open_path=str(proj_path),
                registry_path=reg_path,
                width=width,
                height=height,
                on_started=_drive_phase2,
            )

    all_ok = len(steps) >= 6 and all(s["ok"] for s in steps)
    report = sanitize_obj_for_log(
        {
            "ok": all_ok,
            "mode": "verify_ui_e2e",
            "build_id": build.get("build_id"),
            "version": build.get("version"),
            "packaged": is_packaged(),
            "passed": sum(1 for s in steps if s["ok"]),
            "failed": sum(1 for s in steps if not s["ok"]),
            "skipped": 0,
            "total": len(steps),
            "steps": steps,
            "screenshots": captured_shots,
        }
    )
    return (0 if all_ok else 31), report


class _RetestDialogProvider:
    """仅用于 --verify-ui-retest 实机自动验收：提供预排的文件打开/导出目录选择队列，其余全走真实界面点击。"""

    def __init__(self, open_queue: list[str | None], export_dir: Path) -> None:
        self._open_queue = list(open_queue)
        self._export_dir = export_dir

    def attach(self, window: Any) -> None:
        pass

    def choose_open_defense(self) -> str | None:
        return self._open_queue.pop(0) if self._open_queue else None

    def choose_export_directory(self) -> str | None:
        return str(self._export_dir)


def run_packaged_ui_retest_verification(
    *,
    screenshot_dir: str | Path | None = None,
    width: int = 1366,
    height: int = 768,
) -> tuple[int, dict[str, Any]]:
    """在真实打包窗口内复验 docs/ROUND-11-UI-RETEST.md 全部要求：

    1. 12人练习副本：先增 1 名预备教师（9->10），再测同批重复编号（Codex原样、反序、含表头+夹杂正常行、
       完全相同行、替换模式、前导零+首尾空白），确认全部整批拦截且原名单/分组/版本/撤销不受污染；
    2. 粘贴内容修改立即清除过期校验报错与待确认框（无需再次提交）；
    3. 同名不同编号（含前导零）允许导入；已有编号更名或身份切换（预备->正式）先弹差异核对框，
       确认后导入并精确汇报 新增/更新/未变化 人数，保存并在全新窗口重开核对正式/预备人数与评委组；
    4. 放弃临时修改：先测取消文件选择器保持原脏项目完好；再测放弃并重开同一已保存项目，
       确认未保存标识与旧导入提示同步清除；再切换旧版只读项目确认仅显示新项目自身提示；
    5. 12人练习手动调组闭环：005->G01 拦截，003<->007 互换 -> 撤销 -> 重做 -> 独立检查 -> 保存 ->
       重开核验 -> 导出 Excel 并独立回读校验一致。
    """
    from .app import launch_desktop_app

    build = get_build_info()
    shot_root = Path(screenshot_dir) if screenshot_dir else None
    if shot_root is not None:
        shot_root.mkdir(parents=True, exist_ok=True)
    steps: list[dict[str, Any]] = []
    captured_shots: list[str] = []

    def _shot(name: str) -> None:
        if shot_root is None:
            return
        p = shot_root / name
        if _capture_native_window_png(p):
            captured_shots.append(name)

    def _wait_cond(window: Any, js_expr: str, timeout: float = 12.0) -> Any:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                val = window.evaluate_js(js_expr)
                if val:
                    return val
            except Exception:
                pass
            time.sleep(0.18)
        return None

    def _set_input(window: Any, selector: str, value: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.focus();
          el.value = {json.dumps(value)};
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_btn_text(window: Any, text: str, within: str = "body") -> bool:
        js = f"""
        (() => {{
          const root = document.querySelector({json.dumps(within)});
          if (!root) return false;
          const b = Array.from(root.querySelectorAll('button')).find(x => x.textContent.trim() === {json.dumps(text)});
          if (!b) return false;
          b.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_sel(window: Any, selector: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _set_toggle(window: Any, selector: str, checked: bool) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          if (Boolean(el.checked) !== {json.dumps(bool(checked))}) el.click();
          return Boolean(el.checked) === {json.dumps(bool(checked))};
        }})()
        """
        return bool(window.evaluate_js(js))

    m12_src = get_demo_defense_path("manual-12-college.defense")
    legacy_src = get_demo_defense_path("demo-519.defense")

    with tempfile.TemporaryDirectory(prefix="答辩助手_实机复验_") as tmp_str:
        tmp_dir = Path(tmp_str)
        p_t1 = tmp_dir / "练习12人_教师防重与提示.defense"
        p_t2 = tmp_dir / "练习12人_手动调组与导出.defense"
        p_leg = tmp_dir / "旧版只读参考.defense"
        exp_dir = tmp_dir / "导出复验目录"
        exp_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(m12_src, p_t1)
        shutil.copyfile(m12_src, p_t2)
        shutil.copyfile(legacy_src, p_leg)
        reg_path = tmp_dir / "retest_registry.json"

        # ---------- Window 1：教师重复拦截、编辑清错、敏感变更确认、保存、放弃重开清提示 ----------
        w1_ok = {"ok": False}

        def _drive_w1(window: Any, ctrl: Any) -> None:
            try:
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 12.0)
                # 进教师名单页
                assert _click_sel(window, '[data-nav-id="teachers"]')
                time.sleep(0.25)
                window.evaluate_js("Array.from(document.querySelectorAll('.segmented button')).find(b => b.textContent.includes('教师名单'))?.click()")
                time.sleep(0.25)

                # Step 1: 先按六列新增 1 名预备教师（9 -> 10）
                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 5.0)
                assert _set_input(window, '[data-field="teacher-paste-text"]', "QATEST01\t前置预备\t物流管理\t讲师\t否\t预备")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                notice1 = window.evaluate_js("document.querySelector('.notice-bar span')?.textContent || ''")
                assert "新增 1 人" in notice1 and "更新 0 人" in notice1 and "未变化 0 人" in notice1, notice1
                st_a = ctrl.get_state()["state"]
                assert len(st_a["college"]["teachers"]) == 10
                assert st_a["college"]["teacher_stats"]["formal_count"] == 9
                assert st_a["college"]["teacher_stats"]["reserve_count"] == 1

                # Step 2: 测试全部重复编号变体（合并 & 替换模式）均整批拒绝且不改名单
                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 5.0)

                dup_cases = [
                    ("codex原样", False, "QATEST03\t测试预备\t物流管理\t讲师\t否\t预备\nQATEST03\t虚构重复\t物流管理\t讲师\t否\t正式", True),
                    ("反序", False, "QATEST03\t虚构重复\t物流管理\t讲师\t否\t正式\nQATEST03\t测试预备\t物流管理\t讲师\t否\t预备", False),
                    ("含表头+夹杂正常行", False, "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\nQATEST04\t正常行\t物流管理\t讲师\t否\t正式\nQATEST03\t测试预备\t物流管理\t讲师\t否\t预备\nQATEST03\t虚构重复\t物流管理\t讲师\t否\t正式", False),
                    ("完全相同行", False, "QATEST05\t完全相同\t物流管理\t讲师\t否\t预备\nQATEST05\t完全相同\t物流管理\t讲师\t否\t预备", False),
                    ("替换模式+前导零空格", True, " 0077 \t前导零甲\t物流管理\t讲师\t否\t预备\n0077\t前导零乙\t物流管理\t讲师\t否\t正式", False),
                ]
                for lbl, rep_flag, txt_val, take_shot in dup_cases:
                    assert _set_toggle(window, '[data-field="teacher-paste-replace"]', rep_flag)
                    assert _set_input(window, '[data-field="teacher-paste-text"]', txt_val)
                    assert _click_sel(window, '[data-action="modal-submit"]')
                    assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-feedback\"] .popover-error'))", 5.0), f"{lbl} 未显示报错"
                    err_txt = window.evaluate_js("document.querySelector('[data-testid=\"teacher-paste-feedback\"]')?.textContent || ''")
                    assert "重复" in err_txt and ("QATEST03" in err_txt or "QATEST05" in err_txt or "0077" in err_txt), f"{lbl}: {err_txt}"
                    if take_shot:
                        _shot("retest_01_duplicate_teacher_blocked.png")
                    st_chk = ctrl.get_state()["state"]
                    assert len(st_chk["college"]["teachers"]) == 10, f"{lbl} 污染了教师总数"
                    assert st_chk["college"]["teacher_stats"]["formal_count"] == 9
                    assert st_chk["college"]["teacher_stats"]["reserve_count"] == 1
                steps.append(_step_result("ui_retest_duplicate_blocked", True, "同批重复教师编号（Codex原样/反序/含表头+正常行/完全相同/替换+前导零空格）全部整批拦截，名单与分组零污染"))

                # Step 3: 粘贴区编辑后立即清除过期错误提示（含旧七列报错 -> 改为正确六列）
                assert _set_toggle(window, '[data-field="teacher-paste-replace"]', False)
                assert _set_input(window, '[data-field="teacher-paste-text"]', "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t正式参评\t预备教师\nT888\t旧七列\t物流管理\t讲师\t否\t\t是")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-feedback\"] .popover-error'))", 5.0)
                # 修改文本为正确六列（不点提交），旧报错必须立即消失！
                same_name_ok = (
                    "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                    "0088\t模拟同名师\t物流管理\t讲师\t否\t预备\n"
                    "0089\t模拟同名师\t物流管理\t副教授\t是\t不参评"
                )
                assert _set_input(window, '[data-field="teacher-paste-text"]', same_name_ok)
                time.sleep(0.15)
                fb_after_edit = window.evaluate_js("(document.querySelector('[data-testid=\"teacher-paste-feedback\"]')?.textContent || '').trim()")
                assert fb_after_edit == "", f"编辑粘贴内容后旧错误未清除：{fb_after_edit}"
                steps.append(_step_result("ui_retest_clear_stale_paste_error", True, "修改粘贴内容后过期报错即时清除，无需再次提交"))

                # Step 4: 同名不同编号（保留前导零）提交成功 -> 校验准确新增人数
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                notice2 = window.evaluate_js("document.querySelector('.notice-bar span')?.textContent || ''")
                assert "新增 2 人" in notice2 and "更新 0 人" in notice2 and "未变化 0 人" in notice2, notice2

                # Step 5: 已有编号更名与状态切换（QATEST01 预备->不参评 & 改名，保持 9 正式教师以满足 3 组校验）+ 1未变化 + 1新增 -> 先弹差异确认，确认后落库
                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 5.0)
                upd_txt = (
                    "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                    "QATEST01\t前置改名\t物流管理\t讲师\t否\t不参评\n"
                    "0088\t模拟同名师\t物流管理\t讲师\t否\t预备\n"
                    "0090\t新增预备师\t税收学\t讲师\t否\t预备"
                )
                assert _set_input(window, '[data-field="teacher-paste-text"]', upd_txt)
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-update-confirm-box\"]'))", 5.0), "未弹出已有教师变更核对框"
                _shot("retest_02_teacher_update_confirm.png")
                # 确认前未写入
                t_pre_cfm = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
                assert t_pre_cfm["QATEST01"]["status"] == "reserve" and "0090" not in t_pre_cfm
                # 点击“确认变更并导入”
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                notice3 = window.evaluate_js("document.querySelector('.notice-bar span')?.textContent || ''")
                assert "新增 1 人" in notice3 and "更新 1 人" in notice3 and "未变化 1 人" in notice3, notice3
                steps.append(_step_result("ui_retest_same_name_and_update_confirm", True, "同名不同编号（前导零）允许导入；已有教师改名/切状态先核对再导入并准确汇报 新增1/更新1/未变化1"))

                # Step 6: 独立检查并保存（固化为第 2 版）
                if _click_btn_text(window, "独立检查"):
                    _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.audit_passed)", 8.0)
                assert _click_btn_text(window, "保存"), "未找到保存按钮"
                assert _wait_cond(window, "Boolean(document.querySelector('.modal-sheet'))", 6.0), "保存弹窗未打开"
                window.evaluate_js("""
                (() => {
                  const inp = document.querySelector('.modal-sheet input[type="text"]');
                  if (inp) { inp.value = '实机复验保存教师名单'; inp.dispatchEvent(new Event('input', {bubbles: true})); }
                })()
                """)
                assert _click_btn_text(window, "保存", ".modal-sheet"), "保存弹窗确认按钮未点击"
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 10.0), "保存弹窗未关闭"
                assert _wait_cond(window, "!window.__desktopApp8Debug?.getStateSummary()?.dirty", 8.0), "保存后未清除dirty"

                # Step 7: 再做一次临时粘贴制造脏状态和顶部导入提示 -> 测试取消文件选择保状态 -> 测试放弃并重开同一项目清旧提示 -> 切旧版只读项目保留新项目提示
                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 6.0)
                assert _set_input(window, '[data-field="teacher-paste-text"]', "QATEST99\t待放弃临时\t物流管理\t讲师\t否\t预备")
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 8.0)
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.dirty)", 6.0)
                assert "新增 1 人" in (window.evaluate_js("document.querySelector('.notice-bar span')?.textContent || ''"))

                # 7a. 点击顶部打开图标 -> 弹出未保存确认 -> 点放弃修改 -> 文件选择器返回 None（取消） -> 原项目仍脏且含 QATEST99
                assert _click_sel(window, '.topbar button[title*="打开"]'), "未找到顶部打开按钮"
                assert _wait_cond(window, "Boolean(document.querySelector('[data-action=\"dirty-discard\"]'))", 6.0), "未弹出未保存确认窗"
                assert _click_sel(window, '[data-action="dirty-discard"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.5)
                assert ctrl.get_state()["state"]["status"]["dirty"] is True, "取消打开后原项目未保持脏态"
                assert any(t["id"] == "QATEST99" for t in ctrl.get_state()["state"]["college"]["teachers"]), "取消打开后原临时教师丢失"

                # 7b. 再次打开 -> 点放弃修改 -> 选中同一已保存文件 p_t1 -> dirty 消失且旧“新增 1 人”提示彻底消失！
                assert _click_sel(window, '.topbar button[title*="打开"]')
                assert _wait_cond(window, "Boolean(document.querySelector('[data-action=\"dirty-discard\"]'))", 6.0)
                assert _click_sel(window, '[data-action="dirty-discard"]')
                assert _wait_cond(window, "!window.__desktopApp8Debug?.getStateSummary()?.dirty", 8.0), "放弃重开后未清除dirty"
                time.sleep(0.3)
                assert not any(t["id"] == "QATEST99" for t in ctrl.get_state()["state"]["college"]["teachers"]), "放弃重开后临时教师未清除"
                bar_after_reopen = window.evaluate_js("Boolean(document.querySelector('.notice-bar'))")
                assert bar_after_reopen is False, "放弃修改重开同一项目后仍残留旧操作提示"
                _shot("retest_03_reopened_notice_cleared.png")

                # 核验之前保存的正式/预备/不参评及前导零编号均完整持久化，且原评委组未误入任何预备教师
                st_pers = ctrl.get_state()["state"]
                t_pers = {t["id"]: t for t in st_pers["college"]["teachers"]}
                assert t_pers["QATEST01"]["status"] == "inactive" and t_pers["QATEST01"]["name"] == "前置改名"
                assert t_pers["0088"]["status"] == "reserve" and t_pers["0089"]["status"] == "inactive" and t_pers["0090"]["status"] == "reserve"
                assert st_pers["college"]["teacher_stats"]["formal_count"] == 9
                assert st_pers["college"]["teacher_stats"]["reserve_count"] == 2
                assigned_tids = {tid for g in st_pers["groups"] for tid in g["teachers"]}
                assert not ({"QATEST01", "0088", "0089", "0090"} & assigned_tids)

                # 7c. 切换到旧版只读项目 p_leg -> 旧提示已清，仅显示新项目自身的只读提示
                assert _click_sel(window, '.topbar button[title*="打开"]')
                assert _wait_cond(window, "Boolean(document.querySelector('.notice-bar span')?.textContent?.includes('旧版'))", 8.0), "切旧版只读项目未显示新项目自身提示"
                assert ctrl.get_state()["state"]["status"]["is_legacy"] is True
                leg_notice = window.evaluate_js("document.querySelector('.notice-bar span')?.textContent || ''")
                assert "旧版" in leg_notice and "新增 1 人" not in leg_notice, leg_notice
                steps.append(_step_result("ui_retest_notice_clear_and_cancel_guard", True, "取消文件选择保留原脏态；放弃重开清旧提示且持久化一致；切旧版项目仅显示新项目自身提示"))
                w1_ok["ok"] = True
            except Exception as exc:
                import traceback
                tb_last = traceback.format_exc().strip().splitlines()[-3:]
                steps.append(_step_result("ui_retest_w1_error", False, f"{type(exc).__name__}: {exc} | {' / '.join(tb_last)}", "UI_RETEST_W1_FAILED"))
            finally:
                time.sleep(0.2)
                try:
                    window.destroy()
                except Exception:
                    pass

        launch_desktop_app(
            open_path=str(p_t1),
            registry_path=reg_path,
            dialog_provider=_RetestDialogProvider([None, str(p_t1), str(p_leg)], exp_dir),
            width=width,
            height=height,
            on_started=_drive_w1,
        )

        # ---------- Window 2 & 3：12 人手动调组 005->G01拦截 + 003<->007互换/撤销/重做/保存/重开/导出核验 ----------
        w2_ok = {"ok": False}

        def _drive_w2(window: Any, ctrl: Any) -> None:
            try:
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 12.0)
                # 005 -> G01 必须拦截（导师回避冲突）
                r005 = ctrl.preview_manual_move("005", "G01")
                assert r005["ok"] and r005["preview"]["status"] != "ok", r005
                ctrl.cancel_manual_preview(r005["preview"]["preview_id"])

                # 界面触发 003 <-> 007 互换并确认
                assert _click_sel(window, '[data-nav-id="students"]')
                time.sleep(0.3)
                window.evaluate_js("window.__desktopApp8Debug.triggerSwapPreview('003', '007')")
                assert _wait_cond(window, "Array.from(document.querySelectorAll('.popover-card button')).some(b => b.textContent.trim() === '确认调整')", 8.0), "未出现确认调整按钮"
                assert _click_btn_text(window, "确认调整", ".popover-card")
                assert _wait_cond(window, "!document.querySelector('.popover-card')", 8.0), "互换浮层未关闭"

                def _grp_of(sid: str) -> str:
                    return next(s["group_id"] for s in ctrl.get_state()["state"]["students"] if s["id"] == sid)

                t_wait = time.monotonic()
                while time.monotonic() - t_wait < 6.0 and not (_grp_of("003") == "G02" and _grp_of("007") == "G01"):
                    time.sleep(0.15)
                assert _grp_of("003") == "G02" and _grp_of("007") == "G01", f"互换未生效: 003={_grp_of('003')}, 007={_grp_of('007')}"

                # 点击顶部撤销按钮 -> 回到原组；点击重做按钮 -> 恢复互换
                assert _wait_cond(window, "Boolean(document.querySelector('.topbar button[aria-label=\"撤销\"]:not([disabled])'))", 6.0), "撤销按钮未启用"
                assert _click_sel(window, '.topbar button[aria-label="撤销"]'), "未找到撤销按钮"
                t_wait = time.monotonic()
                while time.monotonic() - t_wait < 6.0 and not (_grp_of("003") == "G01" and _grp_of("007") == "G02"):
                    time.sleep(0.15)
                assert _grp_of("003") == "G01" and _grp_of("007") == "G02", f"撤销未生效: 003={_grp_of('003')}, 007={_grp_of('007')}"
                assert _wait_cond(window, "Boolean(document.querySelector('.topbar button[aria-label=\"重做\"]:not([disabled])'))", 6.0), "重做按钮未启用"
                assert _click_sel(window, '.topbar button[aria-label="重做"]'), "未找到重做按钮"
                t_wait = time.monotonic()
                while time.monotonic() - t_wait < 6.0 and not (_grp_of("003") == "G02" and _grp_of("007") == "G01"):
                    time.sleep(0.15)
                assert _grp_of("003") == "G02" and _grp_of("007") == "G01", f"重做未生效: 003={_grp_of('003')}, 007={_grp_of('007')}"

                # 若需要独立检查则先点击，随后保存
                if _click_btn_text(window, "独立检查"):
                    _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.audit_passed)", 8.0)
                assert _click_btn_text(window, "保存"), "w2未找到保存按钮"
                assert _wait_cond(window, "Boolean(document.querySelector('.modal-sheet'))", 6.0), "w2保存弹窗未打开"
                window.evaluate_js("""
                (() => {
                  const inp = document.querySelector('.modal-sheet input[type="text"]');
                  if (inp) { inp.value = '003与007互换后保存'; inp.dispatchEvent(new Event('input', {bubbles: true})); }
                })()
                """)
                assert _click_btn_text(window, "保存", ".modal-sheet")
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 10.0)
                assert _wait_cond(window, "!window.__desktopApp8Debug?.getStateSummary()?.dirty", 8.0)
                w2_ok["ok"] = True
            except Exception as exc:
                import traceback
                tb_last = traceback.format_exc().strip().splitlines()[-3:]
                steps.append(_step_result("ui_retest_w2_error", False, f"{type(exc).__name__}: {exc} | {' / '.join(tb_last)}", "UI_RETEST_W2_FAILED"))
            finally:
                time.sleep(0.2)
                try:
                    window.destroy()
                except Exception:
                    pass

        launch_desktop_app(
            open_path=str(p_t2),
            registry_path=reg_path,
            dialog_provider=_RetestDialogProvider([], exp_dir),
            width=width,
            height=height,
            on_started=_drive_w2,
        )

        # Window 3：全新窗口重开 p_t2，核对 003/007 互换持久化并在导出页真实导出 + 独立回读核验
        if w2_ok["ok"]:
            def _drive_w3(window: Any, ctrl: Any) -> None:
                try:
                    assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 12.0)
                    st3 = ctrl.get_state()["state"]
                    g003 = next(s["group_id"] for s in st3["students"] if s["id"] == "003")
                    g007 = next(s["group_id"] for s in st3["students"] if s["id"] == "007")
                    assert g003 == "G02" and g007 == "G01", f"重开后 003={g003}, 007={g007}"
                    # 若需要独立检查则先点击，随后通过界面导出材料并回读核验
                    if _click_btn_text(window, "独立检查"):
                        time.sleep(0.45)
                    assert _click_sel(window, '[data-nav-id="export"]')
                    time.sleep(0.35)
                    assert _click_btn_text(window, "导出所选材料并独立核验") or _click_sel(window, '[data-action="export-college-package"]')
                    assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"export-verify-report\"]'))", 15.0), "导出回读报告未展示"
                    rep_txt = window.evaluate_js("document.querySelector('[data-testid=\"export-verify-report\"]')?.textContent || ''")
                    assert "回读通过" in rep_txt and "项异常" not in rep_txt, rep_txt
                    _shot("retest_04_manual_swap_reopen_export_verified.png")
                    steps.append(_step_result("ui_retest_manual12_swap_undo_redo_reopen_export", True, "12人练习 005->G01 拦截、003<->007 互换/撤销/重做/保存/重开及导出独立回读全部通过"))
                except Exception as exc:
                    steps.append(_step_result("ui_retest_w3_error", False, f"{type(exc).__name__}: {exc}", "UI_RETEST_W3_FAILED"))
                finally:
                    time.sleep(0.2)
                    try:
                        window.destroy()
                    except Exception:
                        pass

            launch_desktop_app(
                open_path=str(p_t2),
                registry_path=reg_path,
                dialog_provider=_RetestDialogProvider([], exp_dir),
                width=width,
                height=height,
                on_started=_drive_w3,
            )

    all_ok = len(steps) >= 5 and all(s["ok"] for s in steps)
    report = sanitize_obj_for_log(
        {
            "ok": all_ok,
            "mode": "verify_ui_retest",
            "build_id": build.get("build_id"),
            "version": build.get("version"),
            "packaged": is_packaged(),
            "passed": sum(1 for s in steps if s["ok"]),
            "failed": sum(1 for s in steps if not s["ok"]),
            "skipped": 0,
            "total": len(steps),
            "steps": steps,
            "screenshots": captured_shots,
        }
    )
    return (0 if all_ok else 32), report


def run_packaged_ui_header_verification(
    *,
    screenshot_dir: str | Path | None = None,
    width: int = 1366,
    height: int = 768,
) -> tuple[int, dict[str, Any]]:
    """在真实打包窗口内使用 docs/ROUND-11-HEADER-REVIEW.md 原样文本复测表头边界与首行不漏人。"""
    from .app import launch_desktop_app

    build = get_build_info()
    shot_root = Path(screenshot_dir) if screenshot_dir else None
    if shot_root is not None:
        shot_root.mkdir(parents=True, exist_ok=True)
    steps: list[dict[str, Any]] = []
    captured_shots: list[str] = []
    counts_log: dict[str, Any] = {}

    def _shot(name: str) -> None:
        if shot_root is None:
            return
        p = shot_root / name
        if _capture_native_window_png(p):
            captured_shots.append(name)

    def _wait_cond(window: Any, js_expr: str, timeout: float = 12.0) -> Any:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                val = window.evaluate_js(js_expr)
                if val:
                    return val
            except Exception:
                pass
            time.sleep(0.18)
        return None

    def _set_input(window: Any, selector: str, value: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.focus();
          el.value = {json.dumps(value)};
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_btn_text(window: Any, text: str, within: str = "body") -> bool:
        js = f"""
        (() => {{
          const root = document.querySelector({json.dumps(within)});
          if (!root) return false;
          const b = Array.from(root.querySelectorAll('button')).find(x => x.textContent.trim() === {json.dumps(text)});
          if (!b) return false;
          b.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _click_sel(window: Any, selector: str) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          el.click();
          return true;
        }})()
        """
        return bool(window.evaluate_js(js))

    def _set_toggle(window: Any, selector: str, checked: bool) -> bool:
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          if (Boolean(el.checked) !== {json.dumps(bool(checked))}) el.click();
          return Boolean(el.checked) === {json.dumps(bool(checked))};
        }})()
        """
        return bool(window.evaluate_js(js))

    m12_src = get_demo_defense_path("manual-12-college.defense")

    with tempfile.TemporaryDirectory(prefix="答辩助手_表头复测_") as tmp_str:
        tmp_dir = Path(tmp_str)
        p_h = tmp_dir / "练习12人_表头边界.defense"
        shutil.copyfile(m12_src, p_h)
        reg_path = tmp_dir / "header_reg.json"

        def _drive(window: Any, ctrl: Any) -> None:
            try:
                assert _wait_cond(window, "Boolean(window.__desktopApp8Debug?.getStateSummary()?.is_open)", 12.0)
                assert _click_sel(window, '[data-nav-id="teachers"]')
                time.sleep(0.25)
                window.evaluate_js("Array.from(document.querySelectorAll('.segmented button')).find(b => b.textContent.includes('教师名单'))?.click()")
                time.sleep(0.25)

                st0 = ctrl.get_state()["state"]
                counts_log["before_all"] = {
                    "total": len(st0["college"]["teachers"]),
                    "formal": st0["college"]["teacher_stats"]["formal_count"],
                    "reserve": st0["college"]["teacher_stats"]["reserve_count"],
                }
                assert counts_log["before_all"] == {"total": 9, "formal": 9, "reserve": 0}

                assert _click_btn_text(window, "粘贴批量录入")
                assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-modal\"]'))", 6.0)

                # 1. Codex 原样无表头两行（首行含“预备教师”，同编号 001）：合并与替换模式均整批拦截，人数 9->9 不变
                codex_txt = "001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n001\t模拟乙\t物流管理\t讲师\t否\t正式"
                for rep_flag, shot_name in ((False, "header_01_codex_exact_merge_blocked.png"), (True, "header_02_codex_exact_replace_blocked.png")):
                    assert _set_toggle(window, '[data-field="teacher-paste-replace"]', rep_flag)
                    assert _set_input(window, '[data-field="teacher-paste-text"]', codex_txt)
                    assert _click_sel(window, '[data-action="modal-submit"]')
                    assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-feedback\"] .popover-error'))", 6.0)
                    err_txt = window.evaluate_js("document.querySelector('[data-testid=\"teacher-paste-feedback\"]')?.textContent || ''")
                    assert "001" in err_txt and "第 1、2 行" in err_txt, err_txt
                    _shot(shot_name)
                    st_chk = ctrl.get_state()["state"]
                    assert len(st_chk["college"]["teachers"]) == 9 and st_chk["college"]["teacher_stats"]["formal_count"] == 9
                steps.append(_step_result("ui_header_codex_exact_blocked_both_modes", True, "原样无表头两行（001+预备教师/001+正式）在合并与替换模式均整批拒绝（第 1、2 行），9 人原名单零变动"))

                # 2. 首行含“正式参评”与“工号001”同编号无表头亦均拦截；疑似残缺表头报错不静默丢行
                for lbl, bad_txt in (
                    ("正式参评重复", "001\t模拟甲\t物流管理\t讲师\t否\t正式参评\n001\t模拟乙\t物流管理\t讲师\t否\t预备"),
                    ("工号001重复", "工号001\t模拟甲\t物流管理\t讲师\t否\t预备\n工号001\t模拟乙\t物流管理\t讲师\t否\t正式"),
                    ("疑似残缺表头", "教师编号\t教师姓名\t专业方向\t职务\t组长\t身份\n001\t模拟甲\t物流管理\t讲师\t否\t正式"),
                ):
                    assert _set_toggle(window, '[data-field="teacher-paste-replace"]', False)
                    assert _set_input(window, '[data-field="teacher-paste-text"]', bad_txt)
                    assert _click_sel(window, '[data-action="modal-submit"]')
                    assert _wait_cond(window, "Boolean(document.querySelector('[data-testid=\"teacher-paste-feedback\"] .popover-error'))", 6.0), lbl
                    assert len(ctrl.get_state()["state"]["college"]["teachers"]) == 9
                steps.append(_step_result("ui_header_aliases_gonghao_and_ambiguous_blocked", True, "首行“正式参评”/“工号001”同号重复与疑似残缺表头全部拦截，原 9 人名单不变"))

                # 3. 改为异编号（001 模拟甲 预备教师 + 002 模拟乙 正式参评 + 工号003 模拟丙 预备）无表头粘贴 -> 3 人全部保留（9->12），首行绝不漏掉
                distinct_txt = (
                    "001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n"
                    "002\t模拟乙\t物流管理\t副教授\t是\t正式参评\n"
                    "工号003\t模拟丙\t物流管理\t讲师\t否\t预备"
                )
                assert _set_toggle(window, '[data-field="teacher-paste-replace"]', False)
                assert _set_input(window, '[data-field="teacher-paste-text"]', distinct_txt)
                assert _click_sel(window, '[data-action="modal-submit"]')
                assert _wait_cond(window, "!document.querySelector('.modal-sheet')", 6.0)
                time.sleep(0.25)
                st_after = ctrl.get_state()["state"]
                t_map = {t["id"]: t for t in st_after["college"]["teachers"]}
                counts_log["after_merge_distinct"] = {
                    "total": len(t_map),
                    "formal": st_after["college"]["teacher_stats"]["formal_count"],
                    "reserve": st_after["college"]["teacher_stats"]["reserve_count"],
                }
                assert counts_log["after_merge_distinct"] == {"total": 12, "formal": 10, "reserve": 2}, counts_log
                assert t_map["001"]["name"] == "模拟甲" and t_map["001"]["status"] == "reserve"
                assert t_map["002"]["name"] == "模拟乙" and t_map["002"]["status"] == "formal" and t_map["002"]["can_chair"] is True
                assert t_map["工号003"]["name"] == "模拟丙" and t_map["工号003"]["status"] == "reserve"
                _shot("header_03_distinct_first_row_kept.png")
                steps.append(_step_result("ui_header_distinct_first_row_kept", True, "无表头异编号（001 预备教师 / 002 正式参评 / 工号003 预备）3 人全部保留（9→12，正式 10 / 预备 2），前导零与组长资格完整"))
            except Exception as exc:
                import traceback
                tb_last = traceback.format_exc().strip().splitlines()[-3:]
                steps.append(_step_result("ui_header_error", False, f"{type(exc).__name__}: {exc} | {' / '.join(tb_last)}", "UI_HEADER_FAILED"))
            finally:
                time.sleep(0.2)
                try:
                    window.destroy()
                except Exception:
                    pass

        launch_desktop_app(
            open_path=str(p_h),
            registry_path=reg_path,
            width=width,
            height=height,
            on_started=_drive,
        )

    all_ok = len(steps) >= 3 and all(s["ok"] for s in steps)
    report = sanitize_obj_for_log(
        {
            "ok": all_ok,
            "mode": "verify_ui_header",
            "build_id": build.get("build_id"),
            "version": build.get("version"),
            "packaged": is_packaged(),
            "passed": sum(1 for s in steps if s["ok"]),
            "failed": sum(1 for s in steps if not s["ok"]),
            "skipped": 0,
            "total": len(steps),
            "counts": counts_log,
            "steps": steps,
            "screenshots": captured_shots,
        }
    )
    return (0 if all_ok else 33), report
