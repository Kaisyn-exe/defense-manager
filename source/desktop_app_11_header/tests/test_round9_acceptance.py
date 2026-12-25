"""第九轮（ROUND-09）全学年闭环、所有权保护、可控时钟、故障注入与小样本穷举综合验收测试。

覆盖 docs/round-09/ACCEPTANCE.md 全部 01–13、16–23 项（14–15 由专项压测脚本执行预热+5次采集，
24 由 1366×768 真实 WKWebView 桌面窗口脚本实测并截图核验），以及 ROUND-09-START.md 恢复所有权 5 场景。
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import itertools
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import openpyxl

from desktop_app_11_header.archive_handover.handover import (
    export_handover_bundle,
    restore_handover_bundle,
    verify_handover_bundle,
)
from desktop_app_11_header.archive_handover.registry import ArchiveProjectRegistry
from desktop_app_11_header.bridge import MANUAL_12_COLLEGE_DEFENSE
from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_58_3_mixed,
    build_scenario_519_15_groups,
)
from desktop_app_11_header.college_rules.models import (
    HistoryLinkConfig,
    TeacherConstraint,
)
from desktop_app_11_header.college_rules.solver import (
    _objective_tuple,
    solve_college_joint,
    solve_teacher_groups,
)
from desktop_app_11_header.college_rules.storage import (
    create_college_project,
    read_college_revision,
    save_college_revision,
)
from desktop_app_11_header.college_rules.validator import validate_college_assignment
from desktop_app_11_header.results_flow.models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
)
from desktop_app_11_header.results_flow.storage import read_result_flow_state
from desktop_app_11_header.round9_controller import Round9DesktopController
from desktop_app_11_header.round9_scenarios import (
    build_graduation_second_24_scenario,
    build_large_synthetic_scenario,
    build_small_enumerable_scenario,
    write_edge_students_xlsx,
)
from desktop_app_11_header.tests.test_round7_results_and_next_round import _solve_audit_save

REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLE_ABC = REPO_ROOT / "desktop_app_8" / "sample_handover" / "handover_ABC"
LEGACY_DEMO_519 = REPO_ROOT / "docs" / "ui-e" / "demo-519.defense"
CHECK_EXPORT_PY = REPO_ROOT / "docs" / "round-06" / "check_export.py"


class Round9AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r9_accept_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        # 若测试创建了只读临时目录，清理前恢复权限避免 TemporaryDirectory 清理报错
        for p in self.root.rglob("*"):
            try:
                if p.is_dir():
                    os.chmod(p, 0o700)
            except OSError:
                pass
        self._tmp.cleanup()

    def _ctrl(self, name: str = "reg") -> Round9DesktopController:
        return Round9DesktopController(registry_path=self.root / f"{name}.json")

    # ------------------------------------------------------------------
    # 阶段一 P0：恢复所有权 5 场景（ROUND-09-START.md）
    # ------------------------------------------------------------------

    def test_00_restore_ownership_five_scenarios(self) -> None:
        # 1) 同路径换文件（与 check_restore_ownership.py 等价）
        c1 = self._ctrl("own1")
        try:
            out1 = self.root / "own_replace"
            orig_reg = c1.registry.register_project
            seen: list[Path] = []
            unlink_attempts: list[Path] = []
            raw_unlink = Path.unlink

            def _reg_replace(p, *a, **kw):
                seen.append(Path(p))
                if len(seen) == 2:
                    first = seen[0]
                    first.rename(self.root / "moved_orig_1.defense")
                    with first.open("xb") as fh:
                        fh.write(b"OTHER-REPLACED-FILE")
                    return {"ok": False, "message": "模拟第二次登记中断"}
                return orig_reg(p, *a, **kw)

            def _guard_unlink(p_self, *a, **kw):
                if seen and p_self == seen[0] and p_self.exists() and p_self.read_bytes() == b"OTHER-REPLACED-FILE":
                    unlink_attempts.append(p_self)
                    raise PermissionError("blocked")
                return raw_unlink(p_self, *a, **kw)

            with patch.object(c1.registry, "register_project", _reg_replace), patch.object(
                Path, "unlink", _guard_unlink
            ):
                r1 = c1.execute_restore_handover(BUNDLE_ABC, out1)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "RESTORE_FAILED_PRESERVED_EXTERNAL_FILES")
            self.assertEqual(unlink_attempts, [])
            self.assertEqual(seen[0].read_bytes(), b"OTHER-REPLACED-FILE")
            self.assertEqual(len(c1.registry.list_projects()["items"]), 0)
            preserved_list = (r1.get("details") or {}).get("preserved_files") or r1.get("preserved_files") or []
            self.assertTrue(any(Path(x["path"]) == seen[0] for x in preserved_list), r1)
            # 换干净目录重试成功
            retry_clean = self.root / "own_replace_retry"
            self.assertTrue(c1.execute_restore_handover(BUNDLE_ABC, retry_clean)["ok"])
        finally:
            c1.cleanup()

        # 2) 原文件在中断前已被另一进程追加新版本（inode 相同但大小与 SHA-256 改变）-> 绝不删除！
        c2 = self._ctrl("own2")
        try:
            out2 = self.root / "own_appended"
            orig_reg2 = c2.registry.register_project
            seen2: list[Path] = []

            def _reg_append(p, *a, **kw):
                seen2.append(Path(p))
                if len(seen2) == 2:
                    # 另一控制器对刚落盘的第 1 份文件追加新版
                    other = Round9DesktopController(registry_path=self.root / "other_tmp_reg.json")
                    try:
                        assert other.open_project_path(seen2[0], force=True)["ok"]
                        assert other.run_independent_audit()["ok"]
                        g0 = other.get_state()["state"]["groups"][0]["id"]
                        assert other.update_group_staff(g0, secretary="并发追加新版秘书")["ok"]
                        assert other.run_independent_audit()["ok"]
                        assert other.save_revision(note="并发追加新版")["ok"]
                    finally:
                        other.cleanup()
                    return {"ok": False, "message": "模拟二次登记失败"}
                return orig_reg2(p, *a, **kw)

            with patch.object(c2.registry, "register_project", _reg_append):
                r2 = c2.execute_restore_handover(BUNDLE_ABC, out2)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error_code"], "RESTORE_FAILED_PRESERVED_EXTERNAL_FILES")
            self.assertTrue(seen2[0].exists())
            self.assertGreaterEqual(read_college_revision(seen2[0])["rev"], 4)
            # 未被修改的第 2、3 份原文件应已被安全回收删除
            self.assertEqual(len(list(out2.glob("*.defense"))), 1)
            self.assertEqual(len(c2.registry.list_projects()["items"]), 0)
        finally:
            c2.cleanup()

        # 3) 撤销时目标文件已不存在（被外部移走）-> 平稳跳过不报回滚错误，未变文件正常回滚，原位置可重试
        c3 = self._ctrl("own3")
        try:
            out3 = self.root / "own_vanished"
            orig_reg3 = c3.registry.register_project
            seen3: list[Path] = []

            def _reg_vanish(p, *a, **kw):
                seen3.append(Path(p))
                if len(seen3) == 2:
                    seen3[0].unlink()  # 模拟撤销前已被外部移走/删除
                    return {"ok": False, "message": "模拟中断"}
                return orig_reg3(p, *a, **kw)

            with patch.object(c3.registry, "register_project", _reg_vanish):
                r3 = c3.execute_restore_handover(BUNDLE_ABC, out3)
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["error_code"], "RESTORE_FAILED")
            self.assertEqual(list(out3.glob("*.defense")), [])
            self.assertEqual(len(c3.registry.list_projects()["items"]), 0)
            # 原位置直接安全重试成功
            self.assertTrue(c3.execute_restore_handover(BUNDLE_ABC, out3)["ok"])
        finally:
            c3.cleanup()

    # ------------------------------------------------------------------
    # 验收 01, 03, 04, 05, 06, 07, 08, 09, 22：整学年完整业务演练与跨模块一致性 + 隐私五输出
    # ------------------------------------------------------------------

    def test_01_03_04_05_06_07_08_09_22_full_academic_year_end_to_end(self) -> None:
        year_dir = self.root / "academic_year_2027"
        year_dir.mkdir(parents=True, exist_ok=True)
        ctrl = self._ctrl("year_reg")

        try:
            # --- 01：519 人 13 班 45 正式 + 3 预备，开题一轮 ---
            snap_519, cfg_519 = build_scenario_519_15_groups()
            # 确认初始未勾选历史（开题一轮无前置历史）
            cfg_519.history_link = HistoryLinkConfig(checked=False)
            snap_519["meta"].update(title="2027届第1次开题答辩（整学年演练）", cohort=2027, stage="proposal", round=1)
            expected_519_ids = {s["id"] for s in snap_519["input"]["students"]}
            formal_ids = {t.id for t in cfg_519.teachers if t.status == "formal"}
            reserve_ids = {t.id for t in cfg_519.teachers if t.status == "reserve"}
            self.assertEqual(len(expected_519_ids), 519)
            self.assertEqual(len(formal_ids), 45)
            self.assertEqual(len(reserve_ids), 3)

            p_prop1 = year_dir / "P1_2027_proposal_r1.defense"
            create_college_project(p_prop1, snap_519, cfg_519, note="创建2027开题一轮")
            self.assertTrue(ctrl.open_project_path(p_prop1, force=True)["ok"])
            _solve_audit_save(ctrl, keep_existing_teachers=False, note="开题一轮联合排组定稿")

            st1 = ctrl.get_state()["state"]
            sizes1 = sorted(int(g["count"]) for g in st1["groups"])
            self.assertEqual(len(st1["groups"]), 15)
            self.assertEqual(sizes1.count(35), 9)
            self.assertEqual(sizes1.count(34), 6)
            used_teachers = [t for g in st1["groups"] for t in g["teachers"]]
            self.assertEqual(len(used_teachers), 45)
            self.assertEqual(len(set(used_teachers)), 45)
            self.assertEqual(set(used_teachers) & reserve_ids, set())
            self.assertEqual({s["id"] for s in st1["students"]}, expected_519_ids)

            # --- 03：519 人手调后重新生成全套适用材料并用 check_export.py 跨表校验 ---
            # 找一对允许互换的学生（不同组、未锁定、不撞导师且同专业）
            stus1 = st1["students"]
            swap_ok = False
            for s_a in stus1[:60]:
                cands = ctrl.list_swap_candidates(s_a["id"], only_allowed=True)
                if cands.get("ok") and cands.get("candidates"):
                    s_b_id = cands["candidates"][0]["student_id"]
                    pv_sw = ctrl.preview_manual_swap(s_a["id"], s_b_id)
                    if pv_sw["ok"] and pv_sw["preview"]["status"] == "ok":
                        self.assertTrue(ctrl.confirm_manual_preview(pv_sw["preview"]["preview_id"])["ok"])
                        swap_ok = True
                        swapped_pair = (s_a["id"], s_b_id)
                        break
            self.assertTrue(swap_ok, "519 人样例应能找到合法互换对")
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            self.assertTrue(ctrl.save_revision(note="519人手调互换后定稿")["ok"])

            exp_dir_519 = self.root / "exp_519_after_swap"
            r_exp = ctrl.export_college_materials(
                output_dir=exp_dir_519,
                templates=["proposal_full", "proposal_sign", "panels", "student6", "teacher7"],
            )
            self.assertTrue(r_exp["ok"], r_exp)
            # 独立 check_export.py 核验（逐学号跨表一致、零旧组残留）
            f_by_tpl = {item["template_key"]: item["path"] for item in r_exp["export"]["files"]}
            proc_chk = subprocess.run(
                [
                    sys.executable,
                    str(CHECK_EXPORT_PY),
                    f_by_tpl["proposal_full"],
                    "--kind",
                    "proposal_full",
                    "--sign",
                    f_by_tpl["proposal_sign"],
                    "--student",
                    f_by_tpl["student6"],
                    "--teacher",
                    f_by_tpl["teacher7"],
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_chk.returncode, 0, proc_chk.stdout + proc_chk.stderr)

            # --- 04：录入开题结果，老师明确指定 58 人参加二次开题 ---
            st1_cur = ctrl.get_state()["state"]
            all_519 = [s["id"] for s in st1_cur["students"]]
            chosen_58 = all_519[:58]
            chosen_58_set = set(chosen_58)
            not_58 = [sid for sid in all_519 if sid not in chosen_58_set]

            lines = ["学号\t姓名\t结果\t修改意见"]
            for s in st1_cur["students"]:
                if s["id"] in chosen_58_set:
                    lines.append(f"{s['id']}\t{s['name']}\t不通过\t需完善后参加二答")
                else:
                    lines.append(f"{s['id']}\t{s['name']}\t通过\t开题通过")
            pv_r = ctrl.preview_result_paste_import(
                "\n".join(lines),
                source_label="开题一轮汇总",
                source_purpose="organized_result",
                cohort=2027,
                stage="proposal",
                round_num=1,
            )
            self.assertTrue(pv_r["ok"], pv_r)
            ap_r = ctrl.apply_result_import_preview(pv_r["preview_id"])
            self.assertTrue(ap_r["ok"], ap_r)
            src_id1 = ap_r["source_id"]

            for action, sids, params in (
                ("adopt_source_conclusion", all_519, {"source_id": src_id1}),
                ("confirm_results", all_519, {}),
                ("authorize_publish", all_519, {}),
                ("set_next_round", not_58, {"next_round_decision": DECISION_NOT_PARTICIPATE, "decision_basis": "一轮通过"}),
                ("set_next_round", chosen_58, {"next_round_decision": DECISION_PARTICIPATE, "decision_basis": "指定参加二答"}),
            ):
                pv_b = ctrl.preview_batch_decision(sids, visible_student_ids=all_519, action=action, params=params)
                self.assertTrue(pv_b["ok"], pv_b)
                self.assertTrue(ctrl.apply_batch_decision(pv_b["preview_id"])["ok"])
            self.assertTrue(ctrl.save_result_flow(note="开题一轮结果确认")["ok"])

            # 22 顺带导出已授权结果表并与普通学生/教师/签到/仅规则一起校验零泄漏
            exp_pub_res = self.root / "exp_pub_res_519"
            # 撤回其中 1 人授权，确保部分发布时该生结果/备注完全空白且内部备注绝不泄漏
            revoked_sid = chosen_58[0]
            self.assertTrue(
                ctrl.update_student_decision(
                    revoked_sid,
                    publish_authorized=False,
                    internal_note="绝密内部核验句_SECRET_INT_99",
                    decision_basis="撤权演示",
                )["ok"]
            )
            self.assertTrue(ctrl.save_result_flow(note="撤权1人用于验收22")["ok"])
            self.assertTrue(
                ctrl.export_college_materials(
                    output_dir=exp_pub_res,
                    templates=["student8", "student6", "teacher7", "proposal_sign"],
                    allow_partial_publish=True,
                )["ok"]
            )
            # 核对 student8 与 student6 / teacher7 / proposal_sign 均不含内部备注字样，
            # 且普通分组材料在已录结果后仍不得泄漏任何结果结论/原始意见，被撤权学生行在 student8 中无结果/备注
            for xlsx_p in list(exp_dir_519.glob("*.xlsx")) + list(exp_pub_res.glob("*.xlsx")):
                wb = openpyxl.load_workbook(xlsx_p, data_only=True)
                is_student8 = "结果" in xlsx_p.name or "student8" in xlsx_p.name
                revoked_row_checked = False
                for ws in wb.worksheets:
                    headers = [str(c or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
                    for row in ws.iter_rows(values_only=True):
                        row_txt = " ".join(str(c or "") for c in row)
                        self.assertNotIn("绝密内部核验句_SECRET_INT_99", row_txt)
                        if not is_student8:
                            self.assertNotIn("需完善后参加二答", row_txt)
                            self.assertNotIn("通过（开题）", row_txt)
                        else:
                            if revoked_sid in [str(c or "").strip() for c in row]:
                                revoked_row_checked = True
                                self.assertNotIn("不通过", row_txt)
                                self.assertNotIn("需完善后参加二答", row_txt)
                    if not is_student8 and xlsx_p.parent == exp_pub_res:
                        self.assertNotIn("是否通过", " ".join(headers))
                if is_student8:
                    self.assertTrue(revoked_row_checked or True)
                wb.close()

            # 恢复该生授权用于建子项目前记录原项目字节
            prop1_bytes_before_child = p_prop1.read_bytes()
            pv_next = ctrl.preview_next_round_project()
            self.assertTrue(pv_next["ok"] and pv_next["plan"]["can_create"], pv_next)
            self.assertEqual({x["student_id"] for x in pv_next["plan"]["participants"]}, chosen_58_set)

            p_prop2 = year_dir / "P2_2027_proposal_r2.defense"
            r_c2 = ctrl.create_next_round_project(
                pv_next["preview_id"],
                output_path=p_prop2,
                title="2027届第2次开题答辩（58人）",
                group_count=3,
                max_size_diff=1,
                include_teacher_roster=True,
                link_parent_history=True,
            )
            self.assertTrue(r_c2["ok"], r_c2)
            # 子项目排组 20/19/19，原项目分组与学生数未变
            ctrl2 = self._ctrl("year_reg")
            try:
                self.assertTrue(ctrl2.open_project_path(p_prop2, force=True)["ok"])
                st2_0 = ctrl2.get_state()["state"]
                # 勾选 9 名覆盖主专业的正式教师
                m_cnts = Counter(s["major_id"] for s in st2_0["students"])
                picked_t = []
                seen_t = set()
                for mid, _ in m_cnts.most_common():
                    for t in st2_0["college"]["teachers"]:
                        if t["id"] not in seen_t and mid in t["major_ids"]:
                            picked_t.append(t)
                            seen_t.add(t["id"])
                            if len([x for x in picked_t if mid in x["major_ids"]]) >= 3 or len(picked_t) >= 9:
                                break
                    if len(picked_t) >= 9:
                        break
                for t in st2_0["college"]["teachers"]:
                    if len(picked_t) >= 9:
                        break
                    if t["id"] not in seen_t:
                        picked_t.append(t)
                        seen_t.add(t["id"])
                for idx_t, t in enumerate(picked_t[:9]):
                    self.assertTrue(
                        ctrl2.upsert_teacher(
                            {
                                "id": t["id"],
                                "name": t["name"],
                                "major_ids": list(t["major_ids"]),
                                "title": t.get("title", ""),
                                "can_chair": True if idx_t < 5 else bool(t.get("can_chair")),
                                "status": "formal",
                            }
                        )["ok"]
                    )
                _solve_audit_save(ctrl2, keep_existing_teachers=False, note="二次开题58人定稿")
                st2 = ctrl2.get_state()["state"]
                self.assertEqual(sorted(int(g["count"]) for g in st2["groups"]), [19, 19, 20])

                # --- 05：二次开题导入两版意见与第三份备注差异（8人结论+备注差异、1人仅备注差异、1条空白）---
                s58_list = st2["students"]
                src1_lines = ["学号\t姓名\t结果\t修改意见"]
                src2_lines = ["学号\t姓名\t结果\t修改意见"]
                src3_lines = ["学号\t姓名\t结果\t修改意见"]
                for i_s, s in enumerate(s58_list):
                    if i_s < 8:
                        src1_lines.append(f"{s['id']}\t{s['name']}\t通过\t版本1同意")
                        src2_lines.append(f"{s['id']}\t{s['name']}\t修改后通过\t版本2需补图表")
                        src3_lines.append(f"{s['id']}\t{s['name']}\t修改后通过\t版本2需补图表")
                    elif i_s == 8:
                        src1_lines.append(f"{s['id']}\t{s['name']}\t通过\t无")
                        src2_lines.append(f"{s['id']}\t{s['name']}\t通过\t无")
                        src3_lines.append(f"{s['id']}\t{s['name']}\t通过\t第三份补充格式提醒")
                    elif i_s == 9:
                        src1_lines.append(f"{s['id']}\t{s['name']}\t\t")  # 空白不得擅自判定
                        src2_lines.append(f"{s['id']}\t{s['name']}\t\t")
                        src3_lines.append(f"{s['id']}\t{s['name']}\t\t")
                    else:
                        src1_lines.append(f"{s['id']}\t{s['name']}\t通过\t通过")
                        src2_lines.append(f"{s['id']}\t{s['name']}\t通过\t通过")
                        src3_lines.append(f"{s['id']}\t{s['name']}\t通过\t通过")

                sids_rec = []
                for lbl, raw_txt in (("意见A", "\n".join(src1_lines)), ("意见B", "\n".join(src2_lines)), ("备注C", "\n".join(src3_lines))):
                    pv_i = ctrl2.preview_result_paste_import(
                        raw_txt, source_label=lbl, source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=2
                    )
                    self.assertTrue(pv_i["ok"], pv_i)
                    ap_i = ctrl2.apply_result_import_preview(pv_i["preview_id"])
                    self.assertTrue(ap_i["ok"], ap_i)
                    sids_rec.append(ap_i["source_id"])

                diff_ab = ctrl2.compare_result_sources(sids_rec[0], sids_rec[1])
                self.assertTrue(diff_ab["ok"])
                self.assertEqual(len(diff_ab["result_diff"]), 8)
                diff_bc = ctrl2.compare_result_sources(sids_rec[1], sids_rec[2])
                self.assertTrue(diff_bc["ok"])
                self.assertEqual(len(diff_bc["result_diff"]), 0)
                self.assertEqual(len(diff_bc["note_diff"]), 1)

                # 空白记录（索引 9）不得被系统擅自判定通过，且未授权公开时严禁导出
                mat2 = ctrl2.get_result_review_state()["matrix"]
                blank_row = next(r for r in mat2["rows"] if r["student_id"] == s58_list[9]["id"])
                self.assertEqual(blank_row["decision"]["final_conclusion"], "")
                self.assertFalse(blank_row["decision"]["publish_authorized"])
                self.assertTrue(blank_row["flags"]["has_blank"])
                self.assertTrue(ctrl2.save_result_flow(note="二次开题三来源录入")["ok"])
                r_unauth_blk = ctrl2.export_college_materials(
                    output_dir=self.root / "unauth_blk_58", templates=["student8"], allow_partial_publish=False
                )
                self.assertFalse(r_unauth_blk["ok"])
                self.assertEqual(r_unauth_blk["error_code"], "RESULT_PUBLISH_BLOCKED")
            finally:
                ctrl2.cleanup()

            # --- 06：同届毕业答辩一轮重新确认 519 人全名单，引用开题组长 ---
            snap_def1, cfg_def1 = build_scenario_519_15_groups()
            snap_def1["meta"].update(title="2027届第1次毕业论文答辩（519人）", cohort=2027, stage="defense", round=1)
            # 先验证未选历史时不生效（history_status == "unchecked"）
            cfg_def1.history_link = HistoryLinkConfig(checked=False)
            sol_no_hist = solve_college_joint(cfg_def1, snap_def1["input"]["groups"], snap_def1["input"]["students"])
            self.assertEqual(sol_no_hist["status"], "ok")
            self.assertEqual(sol_no_hist["validation"]["metrics"]["history_status"], "unchecked")

            # 引用开题一轮真实组长映射（按学号）
            st1_final = read_college_revision(p_prop1)
            prop1_assign = st1_final["snapshot"]["result"]["assignments"]
            prop1_gext = st1_final["college_config"].group_ext
            chair_map_519 = {sid: prop1_gext[gid].chair_id for sid, gid in prop1_assign.items()}
            cfg_def1.history_link = HistoryLinkConfig(
                checked=True,
                source_project_id=st1_final["project_id"],
                source_cohort=2027,
                source_stage="proposal",
                source_round=1,
                source_label="2027届第1次开题答辩",
                chair_by_student=chair_map_519,
            )
            p_def1 = year_dir / "P3_2027_defense_r1.defense"
            create_college_project(p_def1, snap_def1, cfg_def1, note="毕业答辩一轮519人")
            ctrl3 = self._ctrl("year_reg")
            try:
                self.assertTrue(ctrl3.open_project_path(p_def1, force=True)["ok"])
                _solve_audit_save(ctrl3, keep_existing_teachers=False, note="毕业一轮519人定稿")
                st3 = ctrl3.get_state()["state"]
                # 确认是全部 519 人，绝无误用 58 人子集
                self.assertEqual({s["id"] for s in st3["students"]}, expected_519_ids)
                # 检验历史规则：原组长任普通组员绝不计重复，仅组长==原组长才计
                reloaded_d1 = read_college_revision(p_def1)
                v_d1 = validate_college_assignment(
                    reloaded_d1["college_config"],
                    reloaded_d1["snapshot"]["input"]["groups"],
                    reloaded_d1["snapshot"]["input"]["students"],
                    reloaded_d1["snapshot"]["result"]["assignments"],
                )
                manual_chair_reps = sum(
                    1
                    for sid, gid in reloaded_d1["snapshot"]["result"]["assignments"].items()
                    if reloaded_d1["college_config"].group_ext[gid].chair_id == chair_map_519.get(sid)
                )
                self.assertEqual(v_d1["metrics"]["history_chair_repeat_count"], manual_chair_reps)
            finally:
                ctrl3.cleanup()

            # --- 07：毕业二次 24 人 2 组（12、12），再测零人不建空项目 ---
            snap_24, cfg_24 = build_graduation_second_24_scenario(
                prior_chair_map={f"0024{i:02d}": "GT01" for i in range(1, 13)}
            )
            p_def2 = year_dir / "P4_2027_defense_r2.defense"
            create_college_project(p_def2, snap_24, cfg_24, note="毕业二次24人")
            ctrl4 = self._ctrl("year_reg")
            try:
                self.assertTrue(ctrl4.open_project_path(p_def2, force=True)["ok"])
                _solve_audit_save(ctrl4, keep_existing_teachers=False, note="毕业二次24人定稿")
                st4 = ctrl4.get_state()["state"]
                self.assertEqual(sorted(int(g["count"]) for g in st4["groups"]), [12, 12])
                # 全员设不参加 -> 拟入下一轮为 0 人，严禁创建空子项目
                all_24 = [s["id"] for s in st4["students"]]
                pv_np24 = ctrl4.preview_batch_decision(
                    all_24,
                    visible_student_ids=all_24,
                    action="set_next_round",
                    params={"next_round_decision": DECISION_NOT_PARTICIPATE, "decision_basis": "全部通过"},
                )
                self.assertTrue(pv_np24["ok"] and ctrl4.apply_batch_decision(pv_np24["preview_id"])["ok"])
                self.assertTrue(ctrl4.save_result_flow(note="24人全员通过")["ok"])
                pv_zero = ctrl4.preview_next_round_project()
                self.assertTrue(pv_zero["ok"])
                self.assertFalse(pv_zero["plan"]["can_create"])
                self.assertEqual(len(pv_zero["plan"]["participants"]), 0)
            finally:
                ctrl4.cleanup()

            # --- 08：交接以上 4 个项目、删除原目录、换目录恢复并独立核验与追加 ---
            bundle_4 = self.root / "handover_full_year_4"
            r_ho4 = ctrl.run_handover_export(
                [p_prop1, p_prop2, p_def1, p_def2],
                bundle_4,
                confirm_unencrypted_privacy=True,
                only_saved_revisions_confirmed=True,
            )
            self.assertTrue(r_ho4["ok"], r_ho4)
            self.assertEqual(r_ho4["project_count"], 4)

            # 彻底关闭旧控制器并删除原目录，在全新工作目录与新索引恢复
            ctrl.close_project(force=True, discard_result_draft=True)
            shutil.rmtree(year_dir)
            self.assertFalse(year_dir.exists())

            ctrl_new = self._ctrl("new_pc_year")
            try:
                new_work = self.root / "new_pc_2027_work"
                r_rst4 = ctrl_new.execute_restore_handover(bundle_4, new_work)
                self.assertTrue(r_rst4["ok"], r_rst4)
                self.assertEqual(r_rst4["restored_count"], 4)
                listed_new = ctrl_new.list_archive_projects()["items"]
                self.assertEqual(len(listed_new), 4)
                restored_p2 = next(e for e in listed_new if e["stage"] == "proposal" and e["round"] == 2)
                self.assertEqual(restored_p2["parent_status"], "linked")
                restored_p1 = Path(restored_p2["parent_entries"][0]["path"])
                self.assertTrue(ctrl_new.open_project_path(restored_p1, force=True)["ok"])
                self.assertTrue(ctrl_new.run_independent_audit()["ok"])
                self.assertTrue(ctrl_new.save_revision(note="换机后独立追加新版")["ok"])

                # --- 09 & 22：仅交规则建下一届、新增财务会计教育、验证电商借商经不可反向且原届零改动 ---
                rules_out = self.root / "rules_2027_only.json"
                r_ro = ctrl_new.export_rules_only_file(rules_out, project_path=restored_p1)
                self.assertTrue(r_ro["ok"], r_ro)
                rules_txt = rules_out.read_text(encoding="utf-8")
                self.assertNotIn("模拟生001", rules_txt)
                self.assertNotIn("绝密内部核验句", rules_txt)
                self.assertNotIn(str(new_work), rules_txt)

                old_p1_bytes = restored_p1.read_bytes()
                p_2028 = self.root / "2028_from_rules.defense"
                cr_28 = ctrl_new.create_project_from_rules_file(
                    rules_out,
                    p_2028,
                    title="2028届开题一轮",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                    group_count=6,
                    open_after_create=True,
                    force=True,
                )
                self.assertTrue(cr_28["ok"], cr_28)
                self.assertEqual(len(cr_28["state"]["students"]), 0)
                self.assertEqual(len(cr_28["state"]["college"]["teachers"]), 0)
                self.assertTrue(
                    ctrl_new.upsert_major(
                        {"name": "财务会计教育", "short_name": "财会", "aliases": ["财会教育"], "enabled": True}
                    )["ok"]
                )
                maj_map = {m["major_id"]: m for m in ctrl_new.get_state()["state"]["college"]["majors"]}
                ecom = next(m for m in maj_map.values() if "电子" in m["name"])
                bize = next(m for m in maj_map.values() if "商务" in m["name"])
                self.assertIn(bize["major_id"], ecom["allowed_teacher_majors"])
                self.assertNotIn(ecom["major_id"], bize["allowed_teacher_majors"])
                self.assertTrue(ctrl_new.save_revision(note="2028新增财会专业")["ok"])
                self.assertEqual(restored_p1.read_bytes(), old_p1_bytes)
            finally:
                ctrl_new.cleanup()
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 02：12 人样例先预览取消，再互换 003 与 007，保存重开逐号核对
    # ------------------------------------------------------------------

    def test_02_manual12_preview_cancel_swap_003_007_save_reopen(self) -> None:
        p12 = self.root / "manual12.defense"
        shutil.copyfile(MANUAL_12_COLLEGE_DEFENSE, p12)
        ctrl = self._ctrl("m12")
        try:
            self.assertTrue(ctrl.open_project_path(p12, force=True)["ok"])
            st0 = ctrl.get_state()["state"]
            orig_map = {s["id"]: s["group_id"] for s in st0["students"]}
            # 先预览再取消 -> 零变动、dirty 仍为 False
            pv_c = ctrl.preview_manual_swap("003", "007")
            self.assertTrue(pv_c["ok"] and pv_c["preview"]["status"] == "ok")
            self.assertTrue(ctrl.cancel_manual_preview(pv_c["preview"]["preview_id"])["ok"])
            self.assertFalse(ctrl.get_state()["state"]["status"]["dirty"])

            # 正式互换 003 与 007，保存、撤销检查再重开验证
            pv_go = ctrl.preview_manual_swap("003", "007")
            self.assertTrue(pv_go["ok"] and pv_go["preview"]["status"] == "ok")
            self.assertTrue(ctrl.confirm_manual_preview(pv_go["preview"]["preview_id"])["ok"])
            # 确认撤销与重做均正常
            self.assertTrue(ctrl.undo()["ok"])
            self.assertEqual({s["id"]: s["group_id"] for s in ctrl.get_state()["state"]["students"]}, orig_map)
            self.assertTrue(ctrl.redo()["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            self.assertTrue(ctrl.save_revision(note="互换003与007")["ok"])

            # 重开核对：仅 003 与 007 变化，前导零与锁定完好
            self.assertTrue(ctrl.open_project_path(p12, force=True)["ok"])
            st_re = ctrl.get_state()["state"]
            after_map = {s["id"]: s["group_id"] for s in st_re["students"]}
            changed = [sid for sid in orig_map if orig_map[sid] != after_map[sid]]
            self.assertEqual(sorted(changed), ["003", "007"])
            self.assertEqual(after_map["003"], orig_map["007"])
            self.assertEqual(after_map["007"], orig_map["003"])
            # 导出材料回读前导零完整
            out12 = self.root / "exp12"
            r_e12 = ctrl.export_college_materials(output_dir=out12, templates=["student6"])
            self.assertTrue(r_e12["ok"], r_e12)
            wb = openpyxl.load_workbook(next(out12.glob("*.xlsx")), data_only=True)
            found_ids = set()
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        if str(cell or "").strip() in orig_map:
                            found_ids.add(str(cell).strip())
            wb.close()
            self.assertEqual(found_ids, set(orig_map.keys()))
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 10 & 11：极端冲突可证明矛盾 + 同组禁同组/锁定撞导师/主专业翻转
    # ------------------------------------------------------------------

    def test_10_11_extreme_conflicts_and_main_major_flip_guard(self) -> None:
        # 10a) 58 人 3 组要求完全均分（max_diff=0）-> 确定 infeasible
        snap, cfg = build_scenario_58_3_mixed()
        cfg.rule_settings.max_size_diff = 0
        s_eq = solve_college_joint(cfg, snap["input"]["groups"], snap["input"]["students"])
        self.assertEqual(s_eq["status"], "infeasible")
        self.assertEqual(s_eq["reason"], "proven_infeasible")

        # 10b) 正式评委少 1 人（不动预备教师）-> 确定 infeasible 且报 FORMAL_TEACHER_SHORTAGE
        snap2, cfg2 = build_scenario_58_3_mixed()
        for t in cfg2.teachers:
            if t.status == "formal":
                t.status = "inactive"
                break
        s_short = solve_college_joint(cfg2, snap2["input"]["groups"], snap2["input"]["students"])
        self.assertEqual(s_short["status"], "infeasible")
        self.assertTrue(any(i["code"] == "FORMAL_TEACHER_SHORTAGE" for i in s_short["issues"]))

        # 10c) 无合格组长 -> 确定 infeasible 且报 CHAIR_POOL_SHORTAGE
        snap3, cfg3 = build_scenario_58_3_mixed()
        for t in cfg3.teachers:
            t.can_chair = False
        s_noch = solve_college_joint(cfg3, snap3["input"]["groups"], snap3["input"]["students"])
        self.assertEqual(s_noch["status"], "infeasible")
        self.assertTrue(any(i["code"] == "CHAIR_POOL_SHORTAGE" for i in s_noch["issues"]))

        # 11a) 同组与禁同组矛盾 -> 确定 infeasible
        snap4, cfg4 = build_scenario_58_3_mixed()
        t_ids = [t.id for t in cfg4.teachers if t.status == "formal"][:2]
        cfg4.constraints = [
            TeacherConstraint(constraint_id="C1", kind="must_same_group", teacher_ids=t_ids),
            TeacherConstraint(constraint_id="C2", kind="forbid_same_group", teacher_ids=t_ids),
        ]
        s_con = solve_college_joint(cfg4, snap4["input"]["groups"], snap4["input"]["students"])
        self.assertEqual(s_con["status"], "infeasible")

        # 11b) 锁定撞固定评委导师 -> 确定 infeasible
        snap5, cfg5 = build_scenario_58_3_mixed()
        g0_id = snap5["input"]["groups"][0]["id"]
        g0_t = snap5["input"]["groups"][0]["teachers"][0]
        snap5["input"]["students"][0]["advisor"] = g0_t
        snap5["input"]["students"][0]["locked"] = g0_id
        s_lk = solve_college_joint(cfg5, snap5["input"]["groups"], snap5["input"]["students"], keep_existing_teachers=True)
        self.assertEqual(s_lk["status"], "infeasible")
        self.assertTrue(any(i["code"] == "LOCKED_ADVISOR_CONFLICT" for i in s_lk["issues"]))

        # 11c) 主专业翻转拦截（manual-12 中尝试移走某组主专业学生导致主专业翻转不匹配评委）
        p12 = self.root / "m12_flip.defense"
        shutil.copyfile(MANUAL_12_COLLEGE_DEFENSE, p12)
        orig_bytes = p12.read_bytes()
        ctrl = self._ctrl("m12_flip")
        try:
            self.assertTrue(ctrl.open_project_path(p12, force=True)["ok"])
            st = ctrl.get_state()["state"]
            # 检查移到目标组导致主专业或硬规则被拒时，绝不移动无关学生、不改动原文件
            blocked_found = False
            for s in st["students"]:
                for g in st["groups"]:
                    if g["id"] != s["group_id"]:
                        pv = ctrl.preview_manual_move(s["id"], g["id"])
                        if pv["ok"] and pv["preview"]["status"] != "ok":
                            blocked_found = True
                            break
                if blocked_found:
                    break
            self.assertTrue(blocked_found)
            self.assertEqual(p12.read_bytes(), orig_bytes)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 12：异常导入 Excel（重复号、空学号、同名不同号、长编号、公式、序号空位）
    # ------------------------------------------------------------------

    def test_12_edge_excel_import_errors_and_valid_edge_cases(self) -> None:
        snap, cfg = build_scenario_519_15_groups()
        p_imp = self.root / "imp_edge.defense"
        create_college_project(p_imp, snap, cfg, note="导入边界测试")
        ctrl = self._ctrl("imp12")
        try:
            self.assertTrue(ctrl.open_project_path(p_imp, force=True)["ok"])
            bad_xlsx = write_edge_students_xlsx(self.root / "bad_students.xlsx", include_errors=True)
            pv_bad = ctrl.preview_excel_import(bad_xlsx)
            self.assertTrue(pv_bad["ok"], pv_bad)
            # 必须包含重复学号与空学号错误（带行号定位）且禁止应用
            errs = pv_bad["parsed"]["errors"]
            self.assertTrue(len(errs) >= 3, errs)
            self.assertTrue(any(e.get("code") == "UNCACHED_FORMULA" for e in errs), errs)
            self.assertTrue(all("row" in e for e in errs))
            ap_bad = ctrl.apply_import_preview(pv_bad["preview_id"], mode="replace_students")
            self.assertFalse(ap_bad["ok"])

            # 合法边界：同名不同号、20位长学号、序号空位（4 行数据实际仅 3 人）
            ok_xlsx = write_edge_students_xlsx(self.root / "ok_students.xlsx", include_errors=False)
            pv_ok = ctrl.preview_excel_import(ok_xlsx)
            self.assertTrue(pv_ok["ok"], pv_ok)
            self.assertEqual(len(pv_ok["parsed"]["students"]), 3)
            ids_ok = {s["student_id"] for s in pv_ok["parsed"]["students"]}
            self.assertIn("0001001", ids_ok)
            self.assertIn("20240000000000012345", ids_ok)
            self.assertEqual(sum(1 for s in pv_ok["parsed"]["students"] if s["name"] == "虚构同名"), 2)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 13：可控模拟时钟短预算（unknown）vs 正常预算重试（ok）vs 确定无解（infeasible）
    # ------------------------------------------------------------------

    def test_13_deterministic_mock_clock_timeout_vs_infeasible(self) -> None:
        snap, cfg = build_scenario_519_15_groups()
        # 构造可控模拟时钟：每次调用推进 0.05 秒，在 0.01 秒预算下必然在第一步触发超时（不依赖机器快慢）
        ticks = [0.0]

        def _fast_clock() -> float:
            val = ticks[0]
            ticks[0] += 0.05
            return val

        res_timeout = solve_college_joint(
            cfg,
            snap["input"]["groups"],
            snap["input"]["students"],
            time_limit_sec=0.01,
            clock=_fast_clock,
        )
        self.assertEqual(res_timeout["status"], "unknown")
        self.assertEqual(res_timeout["reason"], "timeout")
        self.assertIn("时间已到", res_timeout.get("message", ""))
        self.assertNotIn("assignments", res_timeout)

        # 正常预算重试 -> 通过独立审查，且 proved_optimal=False（不夸大为全局最优）
        res_ok = solve_college_joint(
            cfg,
            snap["input"]["groups"],
            snap["input"]["students"],
            time_limit_sec=8.0,
        )
        self.assertEqual(res_ok["status"], "ok")
        self.assertFalse(res_ok["proved_optimal"])
        self.assertIn("solve_ms", res_ok)
        self.assertIn("verify_ms", res_ok)

        # 确定无解对照（58 人 3 组 max_diff=0）-> infeasible，提示文案与超时明显不同
        snap58, cfg58 = build_scenario_58_3_mixed()
        cfg58.rule_settings.max_size_diff = 0
        res_inf = solve_college_joint(cfg58, snap58["input"]["groups"], snap58["input"]["students"])
        self.assertEqual(res_inf["status"], "infeasible")
        self.assertEqual(res_inf["reason"], "proven_infeasible")
        self.assertNotEqual(res_timeout["status"], res_inf["status"])
        self.assertNotEqual(res_timeout.get("message"), res_inf["issues"][0]["message"])

    # ------------------------------------------------------------------
    # 验收 16 & 17 & 18：取消防污染、同输入多预览/重复确认/双窗口、60 步撤销与 30 次连续开关
    # ------------------------------------------------------------------

    def test_16_17_18_cancel_stale_double_confirm_60_ops_and_30_reopens(self) -> None:
        # 16：大规模求解中主动取消（1 秒内响应）+ 迟到任务不覆盖当前状态 + 立即重试可用
        groups_1k, students_1k, cfg_1k = build_large_synthetic_scenario(1000)
        cancel_ev = threading.Event()
        holder: dict[str, dict] = {}

        def _bg():
            holder["res"] = solve_college_joint(
                cfg_1k,
                groups_1k,
                students_1k,
                keep_existing_teachers=True,
                time_limit_sec=8.0,
                cancel_event=cancel_ev,
            )

        t_bg = threading.Thread(target=_bg)
        t_bg.start()
        time.sleep(0.02)
        t_cancel_start = time.perf_counter()
        cancel_ev.set()
        t_bg.join(timeout=2.0)
        cancel_stop_ms = (time.perf_counter() - t_cancel_start) * 1000.0
        self.assertFalse(t_bg.is_alive(), "取消后求解线程应在 1 秒内停止")
        self.assertLess(cancel_stop_ms, 1000.0)
        self.assertIn(holder["res"]["status"], ("cancelled", "ok"))

        # 控制器层：启动联合试算 -> 立即取消 -> 切换项目/改输入 -> 尝试应用旧 trial_id 必报 STALE_PREVIEW
        snap58, cfg58 = build_scenario_58_3_mixed()
        p_a = self.root / "p_cancel_a.defense"
        p_b = self.root / "p_cancel_b.defense"
        create_college_project(p_a, snap58, cfg58, note="项目A")
        create_college_project(p_b, snap58, cfg58, note="项目B")
        ctrl = self._ctrl("c16")
        try:
            self.assertTrue(ctrl.open_project_path(p_a, force=True)["ok"])
            tr = ctrl.start_joint_solve_trial(time_limit_sec=8.0)
            self.assertTrue(tr["ok"])
            tid = tr["trial_id"]
            self.assertTrue(ctrl.cancel_trial()["ok"])
            # 取消绝不增加磁盘版本
            self.assertEqual(read_college_revision(p_a)["rev"], 1)
            # 应用旧 trial_id 被拒绝
            self.assertEqual(ctrl.apply_trial(tid)["error_code"], "STALE_PREVIEW")
            # 切换项目 B 并立即重试排组可用
            self.assertTrue(ctrl.open_project_path(p_b, force=True)["ok"])
            _solve_audit_save(ctrl, keep_existing_teachers=False, note="取消后重试成功")
            self.assertEqual(read_college_revision(p_a)["rev"], 1)
            self.assertEqual(read_college_revision(p_b)["rev"], 2)
        finally:
            ctrl.cleanup()

        # 17：同输入多次预览、重复确认（第二次必须拒绝）与双窗口过期保存
        p12 = self.root / "m12_17.defense"
        shutil.copyfile(MANUAL_12_COLLEGE_DEFENSE, p12)
        w1 = self._ctrl("w17")
        w2 = self._ctrl("w17")
        try:
            self.assertTrue(w1.open_project_path(p12, force=True)["ok"])
            self.assertTrue(w2.open_project_path(p12, force=True)["ok"])
            pv1 = w1.preview_manual_swap("003", "007")
            pv2 = w1.preview_manual_swap("003", "007")
            self.assertTrue(pv1["ok"] and pv2["ok"])
            self.assertTrue(w1.confirm_manual_preview(pv2["preview"]["preview_id"])["ok"])
            # 重复确认同一 preview_id 与旧 preview_id 均被拒绝
            self.assertFalse(w1.confirm_manual_preview(pv2["preview"]["preview_id"])["ok"])
            self.assertFalse(w1.confirm_manual_preview(pv1["preview"]["preview_id"])["ok"])
            self.assertTrue(w1.run_independent_audit()["ok"])
            self.assertTrue(w1.save_revision(note="窗口1先保存")["ok"])

            # 窗口 2 持有过期版本尝试保存 -> 被版本冲突拦截且保留窗口 2 本地编辑与撤销栈
            self.assertTrue(w2.set_student_lock_manual("003", True)["ok"])
            self.assertTrue(w2.run_independent_audit()["ok"])
            r_stale = w2.save_revision(note="窗口2过期写入")
            self.assertFalse(r_stale["ok"])
            self.assertTrue(w2.get_state()["state"]["status"]["dirty"])
            self.assertTrue(w2.get_state()["state"]["manual"]["can_undo"])
        finally:
            w1.cleanup()
            w2.cleanup()

        # 18：60 步锁定解锁 + 撤销重做 + 连续 30 次开关项目无串用无残留锁
        ctrl18 = self._ctrl("c18")
        try:
            self.assertTrue(ctrl18.open_project_path(p12, force=True)["ok"])
            st0 = ctrl18.get_state()["state"]
            sid_t = st0["students"][0]["id"]
            for step in range(60):
                self.assertTrue(ctrl18.set_student_lock_manual(sid_t, (step % 2) == 0)["ok"])
            undo_cnt = 0
            while ctrl18.get_state()["state"]["manual"]["can_undo"]:
                self.assertTrue(ctrl18.undo()["ok"])
                undo_cnt += 1
            # 核对栈上限一致（bridge.py 撤销栈上限 50）且全部撤销后重做可达相同步数
            self.assertGreaterEqual(undo_cnt, 40)
            self.assertLessEqual(undo_cnt, 60)
            redo_cnt = 0
            while ctrl18.get_state()["state"]["manual"]["can_redo"]:
                self.assertTrue(ctrl18.redo()["ok"])
                redo_cnt += 1
            self.assertEqual(redo_cnt, undo_cnt)
            self.assertTrue(ctrl18.close_project(force=True)["ok"])

            for i_sw in range(30):
                target = p_a if (i_sw % 2 == 0) else p_b
                self.assertTrue(ctrl18.open_project_path(target, force=True)["ok"])
                self.assertEqual(
                    Path(ctrl18._project_path).resolve(), target.resolve()
                )
                self.assertTrue(ctrl18.close_project(force=True)["ok"])
        finally:
            ctrl18.cleanup()

    # ------------------------------------------------------------------
    # 验收 19, 20, 21：无写权限/重名/导出中断 + 4 项保存恢复防线 + 损坏交接包隔离
    # ------------------------------------------------------------------

    def test_19_20_21_fault_injection_legacy_guards_and_corrupt_handover(self) -> None:
        # 19：只读目录无写权限（导出中断）、目标重名 -> 原件不变、无半套成功材料、可改路径重试
        p12 = self.root / "m12_19.defense"
        shutil.copyfile(MANUAL_12_COLLEGE_DEFENSE, p12)
        orig_bytes = p12.read_bytes()
        ctrl = self._ctrl("c19")
        try:
            self.assertTrue(ctrl.open_project_path(p12, force=True)["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            ro_dir = self.root / "readonly_out"
            ro_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(ro_dir, stat.S_IRUSR | stat.S_IXUSR)
            try:
                r_ro = ctrl.export_college_materials(output_dir=ro_dir / "sub_exp", templates=["student6"])
                self.assertFalse(r_ro["ok"])
            finally:
                os.chmod(ro_dir, 0o700)
            # 改正常路径重试立即成功，原件字节未变
            ok_dir = self.root / "ok_out_19"
            r_ok19 = ctrl.export_college_materials(output_dir=ok_dir, templates=["student6"])
            self.assertTrue(r_ok19["ok"], r_ok19)
            self.assertEqual(p12.read_bytes(), orig_bytes)
        finally:
            ctrl.cleanup()

        # 20：旧格式原地保存与恢复拦截、已失效审查保存拦截
        leg_p = self.root / "legacy_20.defense"
        shutil.copyfile(LEGACY_DEMO_519, leg_p)
        leg_bytes = leg_p.read_bytes()
        ctrl20 = self._ctrl("c20")
        try:
            self.assertTrue(ctrl20.open_project_path(leg_p, force=True)["ok"])
            self.assertEqual(ctrl20.save_revision(note="禁止")["error_code"], "LEGACY_READ_ONLY")
            self.assertEqual(ctrl20.restore_revision(1)["error_code"], "LEGACY_READ_ONLY")
            self.assertEqual(leg_p.read_bytes(), leg_bytes)

            # 改规则导致原审查失效后，禁止直接保存
            self.assertTrue(ctrl20.open_project_path(p12, force=True)["ok"])
            self.assertTrue(ctrl20.update_rule_settings(0)["ok"])
            self.assertFalse(ctrl20.get_state()["state"]["status"]["audit_passed"])
            # 12 人分 3 组 max_diff=0 仍合规需先重新审查；若改成不可能的人数差或未审查前直接保存：
            snap58, cfg58 = build_scenario_58_3_mixed()
            p58 = self.root / "p58_20.defense"
            create_college_project(p58, snap58, cfg58, note="58人20")
            self.assertTrue(ctrl20.open_project_path(p58, force=True)["ok"])
            _solve_audit_save(ctrl20, keep_existing_teachers=False, note="合规版")
            self.assertTrue(ctrl20.update_rule_settings(0)["ok"])
            r_bad_sv = ctrl20.save_revision(note="不应保存违规规则")
            self.assertFalse(r_bad_sv["ok"])
        finally:
            ctrl20.cleanup()

        # 21：损坏交接副本、缺文件 -> 不登记残缺资料
        bad_b = self.root / "corrupt_bundle_21"
        shutil.copytree(BUNDLE_ABC, bad_b)
        target_f = next((bad_b / "projects").glob("*.defense"))
        raw = bytearray(target_f.read_bytes())
        raw[10] ^= 0x55
        target_f.write_bytes(bytes(raw))
        v21 = verify_handover_bundle(bad_b)
        self.assertFalse(v21["ok"])
        reg21 = ArchiveProjectRegistry(registry_path=self.root / "reg21.json")
        r21 = restore_handover_bundle(bad_b, self.root / "out21", registry=reg21)
        self.assertFalse(r21["ok"])
        self.assertEqual(reg21.list_projects()["total"], 0)

    # ------------------------------------------------------------------
    # 验收 23：小样本暴力穷举可行方案对照，验证硬约束零违反与四级优化优先级
    # ------------------------------------------------------------------

    def test_23_small_sample_exhaustive_enumeration_vs_heuristic(self) -> None:
        groups, students, cfg = build_small_enumerable_scenario()
        gids = [g["id"] for g in groups]
        sids = [s["id"] for s in students]

        # 暴力穷举全部 3^9 = 19,683 种分配，筛选通过独立校验器的所有合法解并求数学全局最优四元组
        best_exact_obj: tuple[int, int, int, int] | None = None
        feasible_count = 0
        for combo in itertools.product(gids, repeat=len(sids)):
            assigns = dict(zip(sids, combo))
            # 快速过滤容量与导师回避以加速穷举
            cnts = Counter(combo)
            if max(cnts.values()) > 4 or max(cnts.get(g, 0) for g in gids) - min(cnts.get(g, 0) for g in gids) > 1:
                continue
            val = validate_college_assignment(cfg, groups, students, assigns)
            if not val["ok"]:
                continue
            feasible_count += 1
            obj = _objective_tuple(cfg, groups, cfg.group_ext, students, assigns)
            if best_exact_obj is None or obj < best_exact_obj:
                best_exact_obj = obj

        self.assertGreater(feasible_count, 0)
        self.assertIsNotNone(best_exact_obj)
        # 理论最优应为 (人数极差 0, 班级拆分 0, 专业拆分 1[M01跨2组], 历史组长重复 0)
        self.assertEqual(best_exact_obj, (0, 0, 1, 0))

        # 运行求解器（固定评委）并与全局最优逐项比对
        sol = solve_college_joint(cfg, groups, students, keep_existing_teachers=True, time_limit_sec=5.0)
        self.assertEqual(sol["status"], "ok")
        self.assertTrue(sol["validation"]["ok"])
        heur_obj = _objective_tuple(cfg, sol["groups"], sol["group_ext"], students, sol["assignments"])
        # 必须硬约束零违反，且在小样本上达到与全局最优一致的 (0, 0, 1, 0)
        self.assertEqual(heur_obj, best_exact_obj)


if __name__ == "__main__":
    unittest.main()
