"""第七轮（ROUND-07）全链路验收自动化测试套件。

严格对齐 docs/ROUND-07.md、docs/round-07/ACCEPTANCE.md 与 docs/round-07/check.py：
- 覆盖 check.py 双独立样本（first 519 人 + second_sources 58 人），真实生成 actual.json 并调用
  `python3 docs/round-07/check.py verify actual.json` 独立验收；
- 逐项覆盖 ACCEPTANCE.md 必测操作 01–12；
- 100% 虚构数据，零修改旧副本与 Codex 脚本。
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import openpyxl

from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_58_3_mixed,
    build_scenario_519_15_groups,
)
from desktop_app_11_header.college_rules.models import (
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    MajorDef,
    RuleSettings,
    StudentExtDef,
    TeacherDef,
    create_default_majors,
)
from desktop_app_11_header.college_rules.storage import (
    create_college_project,
    read_college_revision,
    verify_college_project,
)
from desktop_app_11_header.college_rules.validator import validate_college_assignment
from desktop_app_11_header.excel_io.layouts import write_safe_text_cell
from desktop_app_11_header.results_flow.models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
    DECISION_PENDING,
)
from desktop_app_11_header.results_flow.next_round import inspect_child_parent_diff
from desktop_app_11_header.results_flow.storage import read_result_flow_state
from desktop_app_11_header.round7_controller import Round7DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK_PY = REPO_ROOT / "docs" / "round-07" / "check.py"
CHECK_EXPORT_PY = REPO_ROOT / "docs" / "round-06" / "check_export.py"
LEGACY_DEMO_519 = REPO_ROOT / "docs" / "ui-e" / "demo-519.defense"


def _solve_audit_save(ctrl: Round7DesktopController, *, keep_existing_teachers: bool = False, note: str = "自动排组保存") -> None:
    tr = ctrl.start_joint_solve_trial(keep_existing_teachers=keep_existing_teachers)
    assert tr["ok"], tr
    tid = tr["trial_id"]
    deadline = time.time() + 40.0
    while time.time() < deadline:
        poll = ctrl.get_trial_status(tid)
        assert poll["ok"], poll
        st = poll["trial"]["status"]
        if st == "ready":
            break
        if st in ("failed", "cancelled"):
            raise AssertionError(f"求解失败：{poll}")
        time.sleep(0.05)
    ap = ctrl.apply_trial(tid)
    assert ap["ok"], ap
    au = ctrl.run_independent_audit()
    assert au["ok"], au
    sv = ctrl.save_revision(note=note)
    assert sv["ok"], sv
    au2 = ctrl.run_independent_audit()
    assert au2["ok"], au2


def _write_result_xlsx(
    path: Path,
    rows: list[dict],
    *,
    sheet_name: str = "结果表",
    headers: list[str] | None = None,
) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    hdr = headers or ["学号", "姓名", "答辩结果", "修改意见"]
    for c_i, h in enumerate(hdr, start=1):
        write_safe_text_cell(ws, 1, c_i, h, plain=True)
    for r_i, item in enumerate(rows, start=2):
        write_safe_text_cell(ws, r_i, 1, item["id"], plain=True)
        write_safe_text_cell(ws, r_i, 2, item.get("name", ""), plain=True)
        # 严格保留 None 空单元格 vs 空字符串 ""
        c_val = item.get("conclusion")
        if c_val is not None:
            write_safe_text_cell(ws, r_i, 3, c_val, plain=True)
        n_val = item.get("note")
        if n_val is not None:
            write_safe_text_cell(ws, r_i, 4, n_val, plain=True)
        if len(hdr) >= 5 and "score" in item and item["score"] is not None:
            write_safe_text_cell(ws, r_i, 5, item["score"], plain=True)
    wb.save(path)
    wb.close()
    return path


def _collect_workbook_all_texts(xlsx_path: Path) -> list[str]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=False, keep_links=False)
    texts: list[str] = []
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    if cell.value is not None and str(cell.value).strip():
                        texts.append(str(cell.value))
                    if cell.comment is not None and cell.comment.text:
                        texts.append(str(cell.comment.text))
    finally:
        wb.close()
    return texts


def _build_519_from_check_cases(first_rows: list[dict], *, stage: str = "proposal") -> tuple[dict, CollegeRulesConfig]:
    """根据 check.py 的 first 样本构造单一专业、导师与评委完全分离的 519 人 15 组项目。"""
    majors = [
        MajorDef(
            major_id="M01",
            name="经济与金融",
            short_name="经金",
            enabled=True,
            allowed_teacher_majors=["M01"],
            aliases=["经金"],
        )
    ]
    # 45 位正式评委：T01..T15 为组长（与 cases['first'] 的 chair 编号一致），T16..T45 为组员
    teachers: list[TeacherDef] = []
    for i in range(1, 16):
        teachers.append(
            TeacherDef(
                id=f"T{i:02d}",
                name=f"评委组长{i:02d}",
                major_ids=["M01"],
                title="副教授",
                can_chair=True,
                status="formal",
            )
        )
    for i in range(16, 46):
        teachers.append(
            TeacherDef(
                id=f"T{i:02d}",
                name=f"评委教师{i:02d}",
                major_ids=["M01"],
                title="讲师",
                can_chair=False,
                status="formal",
            )
        )
    # 独立校内导师（与评委完全分离，不参与评委排组）
    for i in range(1, 21):
        teachers.append(
            TeacherDef(
                id=f"ADV{i:02d}",
                name=f"指导导师{i:02d}",
                major_ids=["M01"],
                title="讲师",
                can_chair=False,
                status="inactive",
            )
        )

    groups = []
    group_ext = {}
    chair_to_gid = {}
    for g_idx in range(1, 16):
        gid = f"G{g_idx:02d}"
        cid = f"T{g_idx:02d}"
        m1 = f"T{15 + (g_idx - 1) * 2 + 1:02d}"
        m2 = f"T{15 + (g_idx - 1) * 2 + 2:02d}"
        chair_to_gid[cid] = gid
        groups.append(
            {
                "id": gid,
                "room": f"教{100 + g_idx}",
                "capacity": 36,
                "teachers": [cid, m1, m2],
            }
        )
        group_ext[gid] = GroupExtDef(
            group_id=gid,
            chair_id=cid,
            member_ids=[m1, m2],
            secretary=f"秘书{g_idx:02d}",
            assistant=f"助理{g_idx:02d}",
        )

    students = []
    student_ext = {}
    assignments = {}
    for idx, item in enumerate(first_rows):
        sid = str(item["id"])
        adv_id = f"ADV{(idx % 20) + 1:02d}"
        students.append({"id": sid, "name": str(item["name"]), "advisor": adv_id})
        student_ext[sid] = StudentExtDef(
            student_id=sid,
            class_name=f"2024经济与金融{(idx % 13) + 1}班",
            major_id="M01",
        )
        assignments[sid] = chair_to_gid[str(item["chair"])]

    snap = {
        "schema": 1,
        "meta": {
            "title": "2027届第1次开题答辩" if stage == "proposal" else "2027届第1次毕业论文答辩",
            "cohort": 2027,
            "stage": stage,
            "round": 1,
        },
        "input": {"groups": groups, "students": students},
        "result": {
            "status": "ok",
            "assignments": assignments,
            "moved": [],
            "issues": [],
        },
    }
    cfg = CollegeRulesConfig(
        majors=majors,
        teachers=teachers,
        constraints=[],
        group_ext=group_ext,
        student_ext=student_ext,
        rule_settings=RuleSettings(max_size_diff=1),
        history_link=HistoryLinkConfig(checked=False),
    )
    return snap, cfg


class Round7AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r7_accept_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # 核心门禁：docs/round-07/check.py 双独立样本端到端实测
    # ------------------------------------------------------------------

    def test_01_codex_check_py_dual_samples_end_to_end(self) -> None:
        cases_json = self.tmp_dir / "cases.json"
        gen = subprocess.run(
            [sys.executable, str(CHECK_PY), "generate", str(cases_json)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(gen.returncode, 0)
        data = json.loads(cases_json.read_text(encoding="utf-8"))

        # === 样本 A：519 人第一次答辩 -> 确认决策 -> 导出获准材料 -> 生成 58 人 3 组子项目 -> 重开联合求解回读 ===
        snap_519, cfg_519 = _build_519_from_check_cases(data["first"], stage="proposal")
        p1_path = self.tmp_dir / "first_519_r1.defense"
        create_college_project(p1_path, snap_519, cfg_519, note="519人一轮初始分组")
        p1_bytes_before = p1_path.read_bytes()

        ctrl = Round7DesktopController()
        public_texts: list[str] = []
        children_readback: list[dict] = []
        try:
            self.assertTrue(ctrl.open_project_path(p1_path)["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])

            # 通过真实确认接口逐人应用 decision、reason、conclusion、internal
            for item in data["first"]:
                sid = str(item["id"])
                dec_map = {"参加": DECISION_PARTICIPATE, "不参加": DECISION_NOT_PARTICIPATE}
                r_upd = ctrl.update_student_decision(
                    sid,
                    final_conclusion=str(item["conclusion"]),
                    public_note="已核对",
                    internal_note=str(item["internal"]),
                    result_confirmed=True,
                    publish_authorized=True,
                    next_round_decision=dec_map[item["decision"]],
                    decision_basis=str(item["reason"]),
                    include_state=False,
                )
                self.assertTrue(r_upd["ok"], r_upd)

            sv_rf = ctrl.save_result_flow(note="519人一轮最终结果与去向确认")
            self.assertTrue(sv_rf["ok"], sv_rf)

            # 导出对外结果表（student8 / advisor7 / advisor8）与分组表（student6），回读并确认绝无 PRIVATE-
            exp_dir = self.tmp_dir / "exp_519_public"
            exp = ctrl.export_college_materials(
                output_dir=exp_dir,
                templates=["student6", "student8", "advisor7", "advisor8"],
            )
            self.assertTrue(exp["ok"], exp)
            self.assertTrue(exp["verification"]["ok"], exp["verification"])
            for f_item in exp["export"]["files"]:
                public_texts.extend(_collect_workbook_all_texts(Path(f_item["path"])))

            # 预览并创建 58 人下一轮子项目（3 组，差值至多 1，9 位合规正式评委 + 3 位组长候选，与导师完全分离）
            pv_next = ctrl.preview_next_round_project()
            self.assertTrue(pv_next["ok"], pv_next)
            self.assertTrue(pv_next["plan"]["can_create"])
            self.assertEqual(pv_next["plan"]["counts"]["participate"], 58)

            # 选择 9 位合规正式评委（T01..T03 有组长资格，T16..T21 组员，均与 ADV01..ADV20 分离）
            child_path = self.tmp_dir / "child_58_r2.defense"
            cr_next = ctrl.create_next_round_project(
                pv_next["preview_id"],
                output_path=child_path,
                title="2027届第2次开题答辩",
                group_count=3,
                max_size_diff=1,
                include_teacher_roster=True,
                formal_teacher_ids=["T01", "T02", "T03", "T16", "T17", "T18", "T19", "T20", "T21"],
                chair_eligible_ids=["T01", "T02", "T03"],
                link_parent_history=True,
            )
            self.assertTrue(cr_next["ok"], cr_next)
            self.assertEqual(cr_next["student_count"], 58)
            self.assertEqual(cr_next["history_linked_count"], 58)
            # 父项目原分组版本与结果批次完全保持不变
            self.assertEqual(read_college_revision(p1_path)["rev"], 1)

            # 关闭父项目，重新打开子项目，配置教室，真实联合求解 + 独立校验 + 保存 + 再重开回读
            self.assertTrue(ctrl.close_project()["ok"])
            self.assertTrue(ctrl.open_project_path(child_path)["ok"])
            for idx_g, g in enumerate(ctrl._snapshot["input"]["groups"], start=1):
                g["room"] = f"二答教{200 + idx_g}"
            _solve_audit_save(ctrl, keep_existing_teachers=False, note="二次开题58人自动排组")

            # 关闭后再重新打开磁盘回读
            self.assertTrue(ctrl.close_project()["ok"])
            reloaded = read_college_revision(child_path)
            r_snap = reloaded["snapshot"]
            r_cfg = reloaded["college_config"]
            r_assigns = r_snap["result"]["assignments"]
            r_hl = r_cfg.history_link.chair_by_student
            for stu in r_snap["input"]["students"]:
                sid = str(stu["id"])
                children_readback.append(
                    {
                        "id": sid,
                        "prior_chair": str(r_hl.get(sid) or ""),
                        "group": str(r_assigns.get(sid) or ""),
                    }
                )
            # 收集子项目整包序列化文本与导出文件文本，确保无任何 PRIVATE- 残留
            public_texts.append(json.dumps(r_snap, ensure_ascii=False))
            public_texts.append(json.dumps(r_cfg.to_dict(), ensure_ascii=False))

            # 同时导出子项目对外分组/签到表并回读
            self.assertTrue(ctrl.open_project_path(child_path)["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            exp_child = ctrl.export_college_materials(
                output_dir=self.tmp_dir / "exp_child_58",
                templates=["proposal_second", "sign_second", "student6", "teacher7"],
            )
            self.assertTrue(exp_child["ok"], exp_child)
            self.assertTrue(exp_child["verification"]["ok"], exp_child["verification"])
            for f_item in exp_child["export"]["files"]:
                public_texts.extend(_collect_workbook_all_texts(Path(f_item["path"])))
            self.assertTrue(ctrl.close_project()["ok"])

            # === 样本 B：独立 58 人二次开题三来源比较（不与 first 关联） ===
            snap_58, cfg_58 = build_scenario_58_3_mixed()
            snap_58["meta"].update(cohort=2027, stage="proposal", round=2, title="独立58人二次开题来源核对")
            # 把 58 人学号映射为 000001..000058（保留前导零），与 second_sources 对齐
            new_sext = {}
            for i_s, stu in enumerate(snap_58["input"]["students"], start=1):
                old_id = stu["id"]
                new_id = f"{i_s:06d}"
                stu["id"] = new_id
                se = cfg_58.student_ext[old_id]
                new_sext[new_id] = StudentExtDef(student_id=new_id, class_name=se.class_name, major_id=se.major_id)
            cfg_58.student_ext = new_sext
            p2_path = self.tmp_dir / "second_sources_58.defense"
            create_college_project(p2_path, snap_58, cfg_58, note="独立58人二次开题")

            self.assertTrue(ctrl.open_project_path(p2_path)["ok"])
            _solve_audit_save(ctrl, note="58人分组通过")

            name_by_id = {s["id"]: s["name"] for s in ctrl._snapshot["input"]["students"]}
            src_paths = {}
            src_ids = {}
            for k in ("F21", "F12", "F17"):
                rows_k = [
                    {**r, "name": name_by_id[r["id"]]}
                    for r in data["second_sources"][k]
                ]
                xp = _write_result_xlsx(self.tmp_dir / f"{k}.xlsx", rows_k, sheet_name=k)
                src_paths[k] = xp
                purpose = "raw_opinion" if k == "F21" else "organized_result"
                pv_k = ctrl.preview_result_excel_import(
                    xp,
                    source_label=k,
                    source_purpose=purpose,
                    cohort=2027,
                    stage="proposal",
                    round_num=2,
                )
                self.assertTrue(pv_k["ok"] and pv_k["can_apply"], pv_k)
                ap_k = ctrl.apply_result_import_preview(pv_k["preview_id"])
                self.assertTrue(ap_k["ok"] and not ap_k["idempotent_noop"], ap_k)
                src_ids[k] = ap_k["source_id"]

            # 重复导入完全相同的 F12 -> 必须幂等，不新增来源、不新增冲突
            pv_dup = ctrl.preview_result_excel_import(
                src_paths["F12"],
                source_label="F12",
                source_purpose="organized_result",
                cohort=2027,
                stage="proposal",
                round_num=2,
            )
            self.assertTrue(pv_dup["ok"] and pv_dup["idempotent_match_id"] == src_ids["F12"])
            ap_dup = ctrl.apply_result_import_preview(pv_dup["preview_id"])
            self.assertTrue(ap_dup["ok"] and ap_dup["idempotent_noop"])
            self.assertEqual(len(ctrl._result_state.sources), 3)

            # 校验分来源统计：F21 49 通过 / 8 修改后通过 / 1 空白；F12 57 通过 / 1 空白
            rev_st = ctrl.get_result_review_state()
            by_label = {s["source_label"]: s for s in rev_st["matrix"]["sources"]}
            self.assertEqual(by_label["F21"]["conclusion_counts"], {"修改后通过": 8, "通过": 49})
            self.assertEqual(by_label["F21"]["blank_count"], 1)
            self.assertEqual(by_label["F12"]["conclusion_counts"], {"通过": 57})
            self.assertEqual(by_label["F12"]["blank_count"], 1)

            cmp_21_12 = ctrl.compare_result_sources(src_ids["F21"], src_ids["F12"])
            cmp_17_12 = ctrl.compare_result_sources(src_ids["F17"], src_ids["F12"])
            self.assertTrue(cmp_21_12["ok"] and cmp_17_12["ok"])

            actual = {
                "result_diff": cmp_21_12["result_diff"],
                "note_diff": cmp_21_12["note_diff"],
                "extra_note_diff": cmp_17_12["note_diff"],
                "blank": cmp_21_12["blank_b"],  # F12 空结论
                "children": children_readback,
                "public_text": public_texts,
            }
            actual_json = self.tmp_dir / "actual.json"
            actual_json.write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")

            ver = subprocess.run(
                [sys.executable, str(CHECK_PY), "verify", str(actual_json)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ver.returncode, 0, f"check.py verify 失败：{ver.stdout}\n{ver.stderr}")
            self.assertIn("检查通过", ver.stdout)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 必测 01 & 02：交换导入顺序重启一致；同号异人/缺号/陌生号/重复号/无缓存公式/签到表(F24)/F20成绩列
    # ------------------------------------------------------------------

    def test_02_order_invariance_restart_and_import_error_isolation(self) -> None:
        cases_json = self.tmp_dir / "cases2.json"
        subprocess.run([sys.executable, str(CHECK_PY), "generate", str(cases_json)], check=True)
        sources_data = json.loads(cases_json.read_text(encoding="utf-8"))["second_sources"]

        snap_58, cfg_58 = build_scenario_58_3_mixed()
        snap_58["meta"].update(cohort=2027, stage="proposal", round=2)
        new_sext = {}
        for i_s, stu in enumerate(snap_58["input"]["students"], start=1):
            old_id = stu["id"]
            new_id = f"{i_s:06d}"
            stu["id"] = new_id
            se = cfg_58.student_ext[old_id]
            new_sext[new_id] = StudentExtDef(student_id=new_id, class_name=se.class_name, major_id=se.major_id)
        cfg_58.student_ext = new_sext
        db = self.tmp_dir / "order_and_err.defense"
        create_college_project(db, snap_58, cfg_58)

        ctrl = Round7DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            _solve_audit_save(ctrl, note="排组")
            name_by_id = {s["id"]: s["name"] for s in ctrl._snapshot["input"]["students"]}

            # 必测 01：故意按逆序 F17 -> F12 -> F21 导入，保存并关闭重启再核对
            src_ids = {}
            for k in ("F17", "F12", "F21"):
                xp = _write_result_xlsx(
                    self.tmp_dir / f"rev_{k}.xlsx",
                    [{**r, "name": name_by_id[r["id"]]} for r in sources_data[k]],
                    sheet_name=k,
                )
                pv = ctrl.preview_result_excel_import(
                    xp,
                    source_label=k,
                    source_purpose="raw_opinion" if k == "F21" else "organized_result",
                    cohort=2027,
                    stage="proposal",
                    round_num=2,
                )
                self.assertTrue(pv["ok"] and pv["can_apply"])
                ap = ctrl.apply_result_import_preview(pv["preview_id"])
                self.assertTrue(ap["ok"])
                src_ids[k] = ap["source_id"]

            self.assertTrue(ctrl.save_result_flow(note="逆序导入保存")["ok"])
            self.assertTrue(ctrl.close_project()["ok"])
            self.assertTrue(ctrl.open_project_path(db)["ok"])

            # 重启后重查来源与差异
            by_label_id = {s.source_label: s.source_id for s in ctrl._result_state.sources}
            c_21_12 = ctrl.compare_result_sources(by_label_id["F21"], by_label_id["F12"])
            c_17_12 = ctrl.compare_result_sources(by_label_id["F17"], by_label_id["F12"])
            self.assertEqual(len(c_21_12["result_diff"]), 8)
            self.assertEqual(len(c_21_12["note_diff"]), 8)
            self.assertEqual(c_17_12["note_diff"], ["000001"])
            self.assertEqual(c_21_12["blank_b"], ["000058"])

            # 原始意见绝不会自动成为可公开备注
            for sid in c_21_12["note_diff"]:
                self.assertEqual(ctrl._result_state.decisions[sid].public_note, "")

            # 必测 02：各类异常表格必须定位到表/行/列并拦截，原数据不变
            rf_before = deepcopy(ctrl._result_state.to_dict())

            # (a) F24 名称含“打分-评分”但实际只有签到栏
            sign_xlsx = self.tmp_dir / "F24_答辩签到表-打分表.xlsx"
            wb_s = openpyxl.Workbook()
            ws_s = wb_s.active
            ws_s.title = "评分表"
            ws_s.append(["序号", "学号", "学生姓名", "签到"])
            ws_s.append(["1", "000001", name_by_id["000001"], ""])
            wb_s.save(sign_xlsx)
            wb_s.close()
            r_sign = ctrl.preview_result_excel_import(
                sign_xlsx, source_label="F24", source_purpose="score_sheet", cohort=2027, stage="proposal", round_num=2
            )
            self.assertFalse(r_sign["ok"])
            self.assertEqual(r_sign["error_code"], "SIGN_SHEET_NOT_RESULT")

            # (b) 混合错误表：同号异人 + 缺号 + 陌生号 + 重复号 + 无缓存公式
            bad_xlsx = self.tmp_dir / "bad_cells.xlsx"
            wb_b = openpyxl.Workbook()
            ws_b = wb_b.active
            ws_b.title = "异常页"
            ws_b.append(["学号", "姓名", "答辩结果", "修改意见"])
            ws_b.append(["000001", "冒名顶替者", "通过", ""])  # 第2行：同号异人
            ws_b.append(["", name_by_id["000002"], "通过", ""])  # 第3行：缺学号
            ws_b.append(["999999", "陌生学生", "通过", ""])  # 第4行：陌生学号
            ws_b.append(["000003", name_by_id["000003"], "通过", ""])  # 第5行：正常
            ws_b.append(["000003", name_by_id["000003"], "不通过", ""])  # 第6行：重复学号
            ws_b.append(["000004", name_by_id["000004"], "=IF(A7>0,\"通过\",\"不通过\")", ""])  # 第7行：无缓存公式
            wb_b.save(bad_xlsx)
            wb_b.close()

            pv_bad = ctrl.preview_result_excel_import(
                bad_xlsx, source_label="异常表", source_purpose="organized_result", cohort=2027, stage="proposal", round_num=2
            )
            self.assertTrue(pv_bad["ok"])
            self.assertFalse(pv_bad["can_apply"])
            err_codes = {e["code"] for e in pv_bad["errors"]}
            self.assertTrue(
                {"IDENTITY_MISMATCH", "MISSING_STUDENT_ID", "UNKNOWN_STUDENT_ID", "DUPLICATE_STUDENT_ID", "UNCACHED_FORMULA_ERROR"}.issubset(err_codes),
                err_codes,
            )
            for e in pv_bad["errors"]:
                self.assertEqual(e["sheet"], "异常页")
                self.assertIsInstance(e["row"], int)
                self.assertIsInstance(e["col"], int)
            ap_bad = ctrl.apply_result_import_preview(pv_bad["preview_id"])
            self.assertFalse(ap_bad["ok"])
            self.assertEqual(ap_bad["error_code"], "RESULT_IMPORT_HAS_ERRORS")
            self.assertEqual(ctrl._result_state.to_dict(), rf_before)

            # (c) F20 含实有成绩列：只按原文读取成绩，绝不自动推算通过线
            f20_xlsx = self.tmp_dir / "F20_scores.xlsx"
            _write_result_xlsx(
                f20_xlsx,
                [
                    {"id": "000001", "name": name_by_id["000001"], "conclusion": None, "note": None, "score": "88"},
                    {"id": "000002", "name": name_by_id["000002"], "conclusion": None, "note": None, "score": "55"},
                ],
                sheet_name="成绩表",
                headers=["学号", "姓名", "答辩结果", "修改意见", "答辩成绩"],
            )
            pv_f20 = ctrl.preview_result_excel_import(
                f20_xlsx, source_label="F20成绩", source_purpose="score_sheet", cohort=2027, stage="proposal", round_num=2
            )
            self.assertTrue(pv_f20["ok"] and pv_f20["can_apply"])
            ap_f20 = ctrl.apply_result_import_preview(pv_f20["preview_id"])
            self.assertTrue(ap_f20["ok"])
            f20_src = ctrl._result_state.get_source(ap_f20["source_id"])
            self.assertEqual(f20_src.entries["000001"].raw_score, "88")
            self.assertIsNone(f20_src.entries["000001"].raw_conclusion)
            self.assertEqual(f20_src.entries["000002"].raw_score, "55")
            self.assertIsNone(f20_src.entries["000002"].raw_conclusion)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 必测 03、04、05：待定拦截、防隐藏项批量误改、空结果有理由建项、只确认未授权禁发、0/1/全员参加
    # ------------------------------------------------------------------

    def test_03_pending_batch_hidden_guard_blank_with_reason_and_zero_one_all_participants(self) -> None:
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"].update(cohort=2027, stage="proposal", round=1)
        db = self.tmp_dir / "batch_and_counts.defense"
        create_college_project(db, snap, cfg)
        ctrl = Round7DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            _solve_audit_save(ctrl, note="排组")
            sids = [s["id"] for s in ctrl._snapshot["input"]["students"]]

            # 必测 03a：批量操作含隐藏行 -> 必须拦截 HIDDEN_ROWS_IN_BATCH
            r_hid = ctrl.preview_batch_decision(
                student_ids=[sids[0], sids[1], sids[2]],
                visible_student_ids=[sids[0], sids[1]],
                action="set_next_round",
                params={"next_round_decision": DECISION_NOT_PARTICIPATE, "decision_basis": "批处理"},
            )
            self.assertFalse(r_hid["ok"])
            self.assertEqual(r_hid["error_code"], "HIDDEN_ROWS_IN_BATCH")
            self.assertEqual(ctrl._result_state.decisions[sids[2]].next_round_decision, DECISION_PENDING)

            # 必测 04：空结论不填理由不能设去向；填写理由后可设参加，但严禁确认空白结果或公开授权
            r_no_rsn = ctrl.update_student_decision(sids[0], next_round_decision=DECISION_PARTICIPATE)
            self.assertFalse(r_no_rsn["ok"])
            self.assertEqual(r_no_rsn["error_code"], "MISSING_DECISION_BASIS_FOR_BLANK")

            r_blank_conf = ctrl.update_student_decision(sids[0], result_confirmed=True)
            self.assertFalse(r_blank_conf["ok"])
            self.assertEqual(r_blank_conf["error_code"], "CANNOT_CONFIRM_BLANK_RESULT")

            self.assertTrue(
                ctrl.update_student_decision(
                    sids[0],
                    next_round_decision=DECISION_PARTICIPATE,
                    decision_basis="因病缓答，经学院审批直接进入二次开题",
                )["ok"]
            )
            # 确认但未授权公开的学生 -> 导出结果材料必须被拦截
            for sid in sids[1:]:
                self.assertTrue(
                    ctrl.update_student_decision(
                        sid,
                        final_conclusion="通过",
                        result_confirmed=True,
                        publish_authorized=False,
                        next_round_decision=DECISION_NOT_PARTICIPATE,
                        decision_basis="已通过",
                    )["ok"]
                )
            # 先留 sids[-1] 待定测试必测 03b
            self.assertTrue(
                ctrl.update_student_decision(sids[-1], next_round_decision=DECISION_PENDING)["ok"]
            )
            self.assertTrue(ctrl.save_result_flow(note="留一人待定")["ok"])

            pv_pend = ctrl.preview_next_round_project()
            self.assertTrue(pv_pend["ok"])
            self.assertFalse(pv_pend["plan"]["can_create"])
            self.assertEqual(pv_pend["plan"]["counts"]["pending"], 1)
            cr_pend = ctrl.create_next_round_project(
                pv_pend["preview_id"], output_path=self.tmp_dir / "should_not_exist.defense"
            )
            self.assertFalse(cr_pend["ok"])
            self.assertEqual(cr_pend["error_code"], "PENDING_DECISIONS_EXIST")
            self.assertFalse((self.tmp_dir / "should_not_exist.defense").exists())

            # 未授权公开 -> 导出 student8 拦截
            exp_unauth = ctrl.export_college_materials(
                output_dir=self.tmp_dir / "unauth_exp",
                templates=["student8"],
            )
            self.assertFalse(exp_unauth["ok"])
            self.assertEqual(exp_unauth["error_code"], "RESULT_PUBLISH_BLOCKED")

            # 必测 05a：单人参加（仅 sids[0]，空白结论但有明确理由）-> 允许建 1 人 1 组子项目
            self.assertTrue(
                ctrl.update_student_decision(
                    sids[-1],
                    next_round_decision=DECISION_NOT_PARTICIPATE,
                    decision_basis="确认不参加",
                )["ok"]
            )
            self.assertTrue(ctrl.save_result_flow(note="仅1人参加")["ok"])
            pv_one = ctrl.preview_next_round_project()
            self.assertTrue(pv_one["ok"] and pv_one["plan"]["can_create"])
            self.assertEqual(pv_one["plan"]["counts"]["participate"], 1)
            self.assertEqual(pv_one["plan"]["counts"]["blank_conclusion_with_reason"], 1)
            one_path = self.tmp_dir / "one_student_r2.defense"
            cr_one = ctrl.create_next_round_project(
                pv_one["preview_id"],
                output_path=one_path,
                group_count=1,
                max_size_diff=0,
            )
            self.assertTrue(cr_one["ok"], cr_one)
            self.assertEqual(cr_one["student_count"], 1)

            # 必测 05b：零人参加 -> 仅显示统计，严禁创建空项目
            self.assertTrue(
                ctrl.update_student_decision(
                    sids[0],
                    next_round_decision=DECISION_NOT_PARTICIPATE,
                    decision_basis="改定不参加",
                )["ok"]
            )
            self.assertTrue(ctrl.save_result_flow(note="零人参加")["ok"])
            pv_zero = ctrl.preview_next_round_project()
            self.assertTrue(pv_zero["ok"] and not pv_zero["plan"]["can_create"])
            self.assertEqual(pv_zero["plan"]["counts"]["participate"], 0)
            cr_zero = ctrl.create_next_round_project(
                pv_zero["preview_id"], output_path=self.tmp_dir / "zero_empty.defense"
            )
            self.assertFalse(cr_zero["ok"])
            self.assertEqual(cr_zero["error_code"], "ZERO_PARTICIPANTS")
            self.assertFalse((self.tmp_dir / "zero_empty.defense").exists())

            # 必测 05c：全员 58 人参加（通过合法可见批量预览与提交）-> 正常创建 58 人子项目
            pv_batch = ctrl.preview_batch_decision(
                student_ids=sids,
                visible_student_ids=sids,
                action="set_next_round",
                params={"next_round_decision": DECISION_PARTICIPATE, "decision_basis": "全员重答"},
            )
            self.assertTrue(pv_batch["ok"] and pv_batch["affected_count"] == 58)
            self.assertTrue(ctrl.apply_batch_decision(pv_batch["preview_id"])["ok"])
            # 测试撤销再重做批量
            self.assertTrue(ctrl.undo_result_draft()["ok"])
            self.assertEqual(ctrl._result_state.decisions[sids[0]].next_round_decision, DECISION_NOT_PARTICIPATE)
            pv_batch2 = ctrl.preview_batch_decision(
                student_ids=sids,
                visible_student_ids=sids,
                action="set_next_round",
                params={"next_round_decision": DECISION_PARTICIPATE, "decision_basis": "全员重答"},
            )
            self.assertTrue(ctrl.apply_batch_decision(pv_batch2["preview_id"])["ok"])
            self.assertTrue(ctrl.save_result_flow(note="全员参加")["ok"])
            pv_all = ctrl.preview_next_round_project()
            self.assertTrue(pv_all["ok"] and pv_all["plan"]["can_create"])
            self.assertEqual(pv_all["plan"]["counts"]["participate"], 58)
            all_path = self.tmp_dir / "all_58_r2.defense"
            cr_all = ctrl.create_next_round_project(pv_all["preview_id"], output_path=all_path, group_count=3, max_size_diff=1)
            self.assertTrue(cr_all["ok"] and cr_all["student_count"] == 58)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 必测 06 & 07：原组长改组员无罚、缺历史不猜、唯一可行组长重复软冲突、专业规则(含新增/停用财务会计教育)
    # ------------------------------------------------------------------

    def test_04_history_member_no_penalty_missing_chair_and_college_rule_guards(self) -> None:
        # 1. 构造 6 人 1 组极简场景测试原组长任组员无罚 vs 唯一组长重复软冲突 vs 缺失历史标未核对
        majors = create_default_majors()
        # 新增财务会计教育专业（不配置任何替代专业）
        majors.append(
            MajorDef(
                major_id="M07",
                name="财务会计教育",
                short_name="财教",
                enabled=True,
                allowed_teacher_majors=["M07"],
                aliases=["财教"],
            )
        )
        teachers = [
            TeacherDef(id="T01", name="张组长", major_ids=["M01"], can_chair=True, status="formal"),
            TeacherDef(id="T02", name="李评委", major_ids=["M01"], can_chair=True, status="formal"),
            TeacherDef(id="T03", name="王评委", major_ids=["M01"], can_chair=False, status="formal"),
            TeacherDef(id="T04", name="赵预备", major_ids=["M01"], can_chair=False, status="reserve"),
            TeacherDef(id="T05", name="电商师", major_ids=["M06"], can_chair=False, status="formal"),
            TeacherDef(id="T06", name="财教师", major_ids=["M07"], can_chair=False, status="formal"),
        ]
        groups = [{"id": "G01", "room": "A101", "capacity": 6, "teachers": ["T02", "T01", "T03"]}]
        students = [
            {"id": "000001", "name": "同名生", "advisor": "EXT01"},
            {"id": "000002", "name": "同名生", "advisor": "EXT02"},
        ]
        student_ext = {
            "000001": StudentExtDef(student_id="000001", class_name="2024经金1班", major_id="M01"),
            "000002": StudentExtDef(student_id="000002", class_name="2024经金1班", major_id="M01"),
        }
        # 000001 原组长为 T01（本轮改任普通组员），000002 缺少历史组长
        cfg = CollegeRulesConfig(
            majors=majors,
            teachers=teachers[:4],
            group_ext={"G01": GroupExtDef(group_id="G01", chair_id="T02", member_ids=["T01", "T03"])},
            student_ext=student_ext,
            rule_settings=RuleSettings(max_size_diff=0),
            history_link=HistoryLinkConfig(
                checked=True,
                source_cohort=2027,
                source_stage="proposal",
                source_round=1,
                source_label="2027届第1次开题",
                chair_by_student={"000001": "T01"},
            ),
        )
        assigns = {"000001": "G01", "000002": "G01"}
        v_mem = validate_college_assignment(cfg, groups, students, assigns)
        self.assertTrue(v_mem["ok"])
        self.assertEqual(v_mem["metrics"]["history_chair_repeat_count"], 0, "原组长改任组员不计历史冲突")
        self.assertEqual(v_mem["metrics"]["history_checked_students"], 1)
        self.assertEqual(v_mem["metrics"]["history_unchecked_students"], 1, "缺历史组长必须标未核对而非猜测")

        # 唯一可行组长重复：把 T02 设为 000001 原组长 -> 仍合规（ok=True），但记录 1 条可解释软冲突
        cfg.history_link.chair_by_student["000001"] = "T02"
        v_rep = validate_college_assignment(cfg, groups, students, assigns)
        self.assertTrue(v_rep["ok"])
        self.assertEqual(v_rep["metrics"]["history_chair_repeat_count"], 1)

        # 必测 07a：第 3 位教师违规（商务经济学反向借调电子商务教师 T05）-> 必须拦截
        cfg_rev = deepcopy(cfg)
        cfg_rev.teachers = [
            TeacherDef(id="T01", name="商经师1", major_ids=["M02"], can_chair=True, status="formal"),
            TeacherDef(id="T02", name="商经师2", major_ids=["M02"], can_chair=False, status="formal"),
            TeacherDef(id="T05", name="电商师", major_ids=["M06"], can_chair=False, status="formal"),
        ]
        cfg_rev.student_ext["000001"].major_id = "M02"
        cfg_rev.student_ext["000002"].major_id = "M02"
        cfg_rev.group_ext["G01"] = GroupExtDef(group_id="G01", chair_id="T01", member_ids=["T02", "T05"])
        g_rev = [{"id": "G01", "room": "A101", "capacity": 6, "teachers": ["T01", "T02", "T05"]}]
        v_bad_rev = validate_college_assignment(cfg_rev, g_rev, students, assigns)
        self.assertFalse(v_bad_rev["ok"], "商务经济学绝对禁止反向借调电子商务教师")

        # 必测 07b：导师冲突与预备教师违规编组拦截
        students_adv_hit = [{"id": "000001", "name": "同名生", "advisor": "T02"}, {"id": "000002", "name": "同名生", "advisor": "EXT02"}]
        v_adv = validate_college_assignment(cfg, groups, students_adv_hit, assigns)
        self.assertFalse(v_adv["ok"])
        cfg_res = deepcopy(cfg)
        cfg_res.group_ext["G01"] = GroupExtDef(group_id="G01", chair_id="T02", member_ids=["T01", "T04"])
        g_res = [{"id": "G01", "room": "A101", "capacity": 6, "teachers": ["T02", "T01", "T04"]}]
        v_res = validate_college_assignment(cfg_res, g_res, students, assigns)
        self.assertFalse(v_res["ok"], "预备教师未转正式前不能违规编组")

        # 必测 07c：新增财务会计教育后停用 -> 仍被该专业学生使用时校验报错，不影响旧版可读
        cfg_m7 = deepcopy(cfg)
        for m in cfg_m7.majors:
            if m.major_id == "M07":
                m.enabled = False
        cfg_m7.student_ext["000001"].major_id = "M07"
        cfg_m7.student_ext["000002"].major_id = "M07"
        v_m7 = validate_college_assignment(cfg_m7, groups, students, assigns)
        self.assertFalse(v_m7["ok"])

    # ------------------------------------------------------------------
    # 必测 08、09、10、11、12：过期预览、双击、同名文件、事务回滚、更正撤权、版本恢复、子项目独立、跨阶段、旧版只读
    # ------------------------------------------------------------------

    def test_05_stale_double_click_rollback_correction_restore_cross_stage_and_legacy(self) -> None:
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"].update(cohort=2027, stage="proposal", round=1)
        db = self.tmp_dir / "lifecycle_58.defense"
        create_college_project(db, snap, cfg)

        ctrl = Round7DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            _solve_audit_save(ctrl, note="第2版分组")
            sids = [s["id"] for s in ctrl._snapshot["input"]["students"]]

            # 必测 08a：事务写入失败完整回滚不留半成品
            self.assertTrue(
                ctrl.update_student_decision(
                    sids[0],
                    final_conclusion="通过",
                    public_note="同意开题",
                    internal_note="PRIVATE-INTERNAL-ONLY",
                    result_confirmed=True,
                    publish_authorized=True,
                    next_round_decision=DECISION_PARTICIPATE,
                    decision_basis="测试",
                )["ok"]
            )
            for sid in sids[1:]:
                self.assertTrue(
                    ctrl.update_student_decision(
                        sid,
                        final_conclusion="通过",
                        result_confirmed=True,
                        publish_authorized=True,
                        next_round_decision=DECISION_NOT_PARTICIPATE,
                        decision_basis="通过",
                    )["ok"]
                )

            def _boom() -> None:
                raise RuntimeError("模拟磁盘写入中断")

            fail_sv = ctrl.save_result_flow(note="模拟中断", _before_commit_hook=_boom)
            self.assertFalse(fail_sv["ok"])
            self.assertEqual(fail_sv["error_code"], "RESULT_SAVE_FAILED")
            self.assertEqual(read_result_flow_state(db)["latest_batch_rev"], 0, "回滚后磁盘必须 0 批次，不留半成品")

            # 正常保存第 1 批
            ok_sv = ctrl.save_result_flow(note="第1批正式保存")
            self.assertTrue(ok_sv["ok"])
            self.assertEqual(ok_sv["saved"]["batch_rev"], 1)

            # 必测 08b：旧预览提交拦截、双击防重、同名文件拒覆盖、父项目字节不变
            pv_next = ctrl.preview_next_round_project()
            self.assertTrue(pv_next["ok"])
            old_pid = pv_next["preview_id"]

            # 必测 11：禁止跨阶段（开题直接创建毕业答辩）
            r_cross = ctrl.preview_next_round_project(target_stage="defense")
            self.assertFalse(r_cross["ok"])
            self.assertEqual(r_cross["error_code"], "CROSS_STAGE_NEXT_ROUND_FORBIDDEN")

            # 修改决定导致旧预览失效 -> STALE_PREVIEW
            self.assertTrue(
                ctrl.update_student_decision(
                    sids[1],
                    next_round_decision=DECISION_PARTICIPATE,
                    decision_basis="新增1人参加",
                )["ok"]
            )
            self.assertTrue(ctrl.save_result_flow(note="第2批保存")["ok"])
            r_stale = ctrl.create_next_round_project(old_pid, output_path=self.tmp_dir / "stale_child.defense")
            self.assertFalse(r_stale["ok"])
            self.assertIn(r_stale["error_code"], ("PREVIEW_NOT_FOUND", "STALE_PREVIEW"))

            # 生成新预览并测试同名文件拒绝覆盖
            pv_next2 = ctrl.preview_next_round_project()
            self.assertTrue(pv_next2["ok"])
            existing_file = self.tmp_dir / "occupied.defense"
            existing_file.write_text("occupied", encoding="utf-8")
            r_exist = ctrl.create_next_round_project(pv_next2["preview_id"], output_path=existing_file)
            self.assertFalse(r_exist["ok"])
            self.assertEqual(r_exist["error_code"], "PATH_EXISTS")

            # 正式创建子项目，对比建项前后父项目磁盘 SHA-256 完全一致
            parent_sha_before = hashlib.sha256(db.read_bytes()).hexdigest()
            child_db = self.tmp_dir / "child_2stu_r2.defense"
            cr_ok = ctrl.create_next_round_project(
                pv_next2["preview_id"],
                output_path=child_db,
                group_count=1,
                max_size_diff=0,
            )
            self.assertTrue(cr_ok["ok"], cr_ok)
            self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(), parent_sha_before, "建项前后父项目磁盘内容必须完全不变")

            # 双击重复提交同一 preview_id -> 必须拦截
            r_dbl = ctrl.create_next_round_project(pv_next2["preview_id"], output_path=self.tmp_dir / "child_dup.defense")
            self.assertFalse(r_dbl["ok"])
            self.assertEqual(r_dbl["error_code"], "PREVIEW_NOT_FOUND")
            self.assertFalse((self.tmp_dir / "child_dup.defense").exists())

            # 必测 09：更正已确认结论 -> 自动留痕并撤回公开授权；子项目不随父项目改变且能检测版本差异
            child_sha_before = hashlib.sha256(child_db.read_bytes()).hexdigest()
            r_corr = ctrl.update_student_decision(
                sids[0],
                final_conclusion="修改后通过",
                decision_basis="复核更正",
            )
            self.assertTrue(r_corr["ok"] and r_corr["content_corrected"])
            self.assertFalse(r_corr["decision"]["publish_authorized"], "更正已确认结果必须自动撤回原公开授权")
            self.assertEqual(len(r_corr["decision"]["revision_log"]), 1)
            self.assertTrue(ctrl.save_result_flow(note="第3批更正保存")["ok"])

            # 验证子项目文件完全没被父项目连带修改，同时只读检测到父项目版本差异
            self.assertEqual(hashlib.sha256(child_db.read_bytes()).hexdigest(), child_sha_before)
            diff_info = inspect_child_parent_diff(child_db)
            self.assertTrue(diff_info["has_lineage"] and diff_info["has_parent_diff"])
            self.assertEqual(diff_info["parent_result_batch_at_creation"], 2)
            self.assertEqual(diff_info["parent_result_batch_latest"], 3)

            # 必测 10：重新授权 sids[0] 并保存，分别导出分组/签到/学生结果/导师结果并回读 + check_export.py
            self.assertTrue(ctrl.update_student_decision(sids[0], publish_authorized=True)["ok"])
            self.assertTrue(ctrl.save_result_flow(note="重新核对公开授权")["ok"])
            exp_full_dir = self.tmp_dir / "exp_all_types"
            exp_res = ctrl.export_college_materials(
                output_dir=exp_full_dir,
                templates=["proposal_full", "proposal_sign", "assistant_sign", "student6", "teacher7", "student8", "advisor7", "advisor8"],
            )
            self.assertTrue(exp_res["ok"], exp_res)
            self.assertTrue(exp_res["verification"]["ok"], exp_res["verification"])
            # 确认所有对外工作簿零 PRIVATE- 内部标记
            for f_item in exp_res["export"]["files"]:
                txts = _collect_workbook_all_texts(Path(f_item["path"]))
                self.assertNotIn("PRIVATE-INTERNAL-ONLY", "\n".join(txts))
            # 独立运行第六轮 check_export.py 跨表校验
            files_by_tpl = {f["template_key"]: f["path"] for f in exp_res["export"]["files"]}
            ce = subprocess.run(
                [
                    sys.executable,
                    str(CHECK_EXPORT_PY),
                    files_by_tpl["proposal_full"],
                    "--sign",
                    files_by_tpl["proposal_sign"],
                    "--student",
                    files_by_tpl["student6"],
                    "--teacher",
                    files_by_tpl["teacher7"],
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ce.returncode, 0, f"check_export.py 失败：{ce.stdout}\n{ce.stderr}")

            # 必测 09b：恢复旧分组版本（第 2 版）后验证分组与结果版本各自一致
            self.assertTrue(ctrl.restore_revision(2, force=True)["ok"])
            self.assertTrue(verify_college_project(db)["has_result_flow"])

            # 必测 11b：毕业论文答辩 1 -> 2 同样递增且完整闭环
            snap_def, cfg_def = build_scenario_58_3_mixed()
            snap_def["meta"].update(cohort=2027, stage="defense", round=1, title="2027届第1次毕业论文答辩")
            def_db = self.tmp_dir / "defense_r1.defense"
            create_college_project(def_db, snap_def, cfg_def)
            self.assertTrue(ctrl.open_project_path(def_db, force=True)["ok"])
            _solve_audit_save(ctrl, note="毕业一轮排组")
            def_sids = [s["id"] for s in ctrl._snapshot["input"]["students"]]
            for i_d, sid in enumerate(def_sids):
                self.assertTrue(
                    ctrl.update_student_decision(
                        sid,
                        final_conclusion="通过" if i_d >= 5 else "暂缓通过",
                        result_confirmed=True,
                        publish_authorized=True,
                        next_round_decision=DECISION_PARTICIPATE if i_d < 5 else DECISION_NOT_PARTICIPATE,
                        decision_basis="一轮毕业结论",
                    )["ok"]
                )
            self.assertTrue(ctrl.save_result_flow(note="毕业一轮确认")["ok"])
            pv_def2 = ctrl.preview_next_round_project()
            self.assertTrue(pv_def2["ok"] and pv_def2["plan"]["target_stage"] == "defense" and pv_def2["plan"]["target_round"] == 2)
            def_r2_db = self.tmp_dir / "defense_r2.defense"
            cr_def2 = ctrl.create_next_round_project(pv_def2["preview_id"], output_path=def_r2_db, group_count=1, max_size_diff=0)
            self.assertTrue(cr_def2["ok"] and cr_def2["stage"] == "defense" and cr_def2["round"] == 2 and cr_def2["student_count"] == 5)

            # 必测 12：旧版项目（demo-519.defense 副本）只读打开、禁止结果写入且原文件字节 100% 不变
            if LEGACY_DEMO_519.is_file():
                leg_copy = self.tmp_dir / "legacy_519.defense"
                shutil.copy2(LEGACY_DEMO_519, leg_copy)
                leg_sha = hashlib.sha256(leg_copy.read_bytes()).hexdigest()
                self.assertTrue(ctrl.open_project_path(leg_copy, force=True)["ok"])
                self.assertTrue(ctrl._is_legacy)
                self.assertIsNone(ctrl.get_state()["state"]["round7"])
                r_leg_blk = ctrl.save_result_flow(note="旧版禁写")
                self.assertFalse(r_leg_blk["ok"])
                self.assertEqual(hashlib.sha256(leg_copy.read_bytes()).hexdigest(), leg_sha)
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
