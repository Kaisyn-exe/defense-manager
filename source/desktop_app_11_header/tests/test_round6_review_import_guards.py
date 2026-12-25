"""第六轮补充修复（ROUND-06-REVIEW）导入安全门禁与正向全链路回归测试。

覆盖：
1. 来源表型 × 目标模式白名单强校验 + 精确错误码 + 写入中保护 + 隔离候选原子性；
2. 空白导师、同名多候选导师、校外导师显式确认、无导师列保留已核准导师 + 正例（指定编号回避生效且重开一致）；
3. 历史答辩组长导入：无评委拦截、未确认组长拦截、同名组长编号确认、零匹配拦截、部分匹配保留既有历史、
   切换来源显式确认、开题导入毕业答辩、同阶段第一次导入第二次、仅改历史不动学生/分组/锁且使原审查失效、取消零改动；
4. 预览 A 后修改粘贴文本成 B 直接确认（旧预览立即失效）+ 新预览自动作废旧 preview_id。
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import shutil
import tempfile
import time
import unittest

import openpyxl

from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_519_15_groups,
    build_scenario_58_3_mixed,
)
from desktop_app_11_header.college_rules.storage import (
    create_college_project,
    read_college_revision,
)
from desktop_app_11_header.excel_io.layouts import group_id_to_cn, write_safe_text_cell
from desktop_app_11_header.round6_controller import Round6DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_EXPORTS_PROP_519 = REPO_ROOT / "desktop_app_6" / "sample_exports" / "proposal_519_v1"
SAMPLE_EXPORTS_DEF_519 = REPO_ROOT / "desktop_app_6" / "sample_exports" / "defense_519_v1"
SAMPLES_DIR = REPO_ROOT / "desktop_app_6" / "samples"


def _solve_and_audit(ctrl: Round6DesktopController) -> None:
    tr = ctrl.start_joint_solve_trial(keep_existing_teachers=False)
    assert tr["ok"], tr
    tid = tr["trial_id"]
    deadline = time.time() + 35.0
    while time.time() < deadline:
        poll = ctrl.get_trial_status(tid)
        assert poll["ok"], poll
        st = poll["trial"]["status"]
        if st == "ready":
            assert ctrl.apply_trial(tid)["ok"]
            break
        if st == "failed":
            raise AssertionError(poll["trial"].get("message"))
        time.sleep(0.05)
    assert ctrl.run_independent_audit()["ok"]


def _make_block_history_xlsx(
    path: Path,
    groups_rows: list[dict[str, object]],
    *,
    mark_chair: bool = False,
) -> None:
    headers = ["序号", "答辩教师", "答辩教室", "答辩秘书", "指导老师", "学生姓名", "学号", "专业班级", "是否通过", "备注"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "分组表最终版"
    cur = 1
    for idx_g, g in enumerate(groups_rows):
        if idx_g > 0:
            cur += 1
        write_safe_text_cell(ws, cur, 1, "经济与工商管理学院2026届毕业论文第一次开题答辩分组表", plain=True)
        ws.merge_cells(start_row=cur, start_column=1, end_row=cur, end_column=len(headers))
        cur += 1
        for c_i, h in enumerate(headers, start=1):
            write_safe_text_cell(ws, cur, c_i, h, plain=True)
        cur += 1
        start_r = cur
        rows = g["students"]
        for s_i, stu in enumerate(rows, start=1):
            vals = [str(s_i), "", "", "", stu["advisor"], stu["name"], stu["id"], stu["class_name"], "", ""]
            for c_i, v in enumerate(vals, start=1):
                write_safe_text_cell(ws, cur, c_i, v, plain=True)
            cur += 1
        end_r = cur - 1
        t_names = list(g["teachers"])
        if mark_chair and t_names:
            t_names[0] = f"{t_names[0]}（组长）"
        write_safe_text_cell(ws, start_r, 2, "\n".join(t_names), plain=True)
        write_safe_text_cell(ws, start_r, 3, f"{g['group_label']}\n{g['room']}", plain=True)
        write_safe_text_cell(ws, start_r, 4, g.get("secretary", ""), plain=True)
        if end_r > start_r:
            ws.merge_cells(start_row=start_r, start_column=2, end_row=end_r, end_column=2)
            ws.merge_cells(start_row=start_r, start_column=3, end_row=end_r, end_column=3)
            ws.merge_cells(start_row=start_r, start_column=4, end_row=end_r, end_column=4)
    wb.save(path)


class TestRound6ReviewImportGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="r6_rev_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. 来源表型 × 目标模式白名单、未知模式、写入中保护与正向 panels 导入
    # ------------------------------------------------------------------

    def test_01_mode_matrix_guards_and_positive_panels_import(self) -> None:
        db = self.tmp_dir / "p519.defense"
        snap, cfg = build_scenario_519_15_groups()
        create_college_project(db, snap, cfg)

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            fp0 = ctrl.get_state()["state"]["manual"]["state_fingerprint"]

            # 教师快查表走 replace_students -> IMPORT_MODE_MISMATCH，原 519 人零改动
            t7_path = next(SAMPLE_EXPORTS_PROP_519.glob("*教师快查*.xlsx"))
            pv_t7 = ctrl.preview_excel_import(t7_path)
            self.assertTrue(pv_t7["ok"])
            self.assertEqual(pv_t7["allowed_modes"], ["import_panels"])
            r_bad1 = ctrl.apply_import_preview(pv_t7["preview_id"], mode="replace_students")
            self.assertFalse(r_bad1["ok"])
            self.assertEqual(r_bad1["error_code"], "IMPORT_MODE_MISMATCH")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)
            self.assertEqual(len(ctrl.get_state()["state"]["students"]), 519)

            # 未知模式 -> INVALID_IMPORT_MODE
            r_bad_mode = ctrl.apply_import_preview(pv_t7["preview_id"], mode="wipe_all")
            self.assertFalse(r_bad_mode["ok"])
            self.assertEqual(r_bad_mode["error_code"], "INVALID_IMPORT_MODE")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)

            # 学生粘贴走 import_panels -> IMPORT_MODE_MISMATCH
            adv_name = cfg.teachers[0].name
            pv_stu = ctrl.preview_paste_import(
                f"序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t模拟人\t000001\t2024经济与金融1班\t{adv_name}"
            )
            self.assertTrue(pv_stu["ok"])
            r_bad2 = ctrl.apply_import_preview(pv_stu["preview_id"], mode="import_panels")
            self.assertFalse(r_bad2["ok"])
            self.assertEqual(r_bad2["error_code"], "IMPORT_MODE_MISMATCH")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)

            # 写入中状态保护 -> WRITE_IN_PROGRESS
            ctrl._write_in_progress = True
            try:
                r_busy = ctrl.apply_import_preview(pv_stu["preview_id"], mode="replace_students")
                self.assertFalse(r_busy["ok"])
                self.assertEqual(r_busy["error_code"], "WRITE_IN_PROGRESS")
            finally:
                ctrl._write_in_progress = False

            # 正例：教师分组总览表（panels）走 import_panels 正常生效
            panels_xlsx = SAMPLES_DIR / "sample_04_panels_45_plus_3.xlsx"
            pv_pan = ctrl.preview_excel_import(panels_xlsx)
            self.assertTrue(pv_pan["ok"])
            self.assertEqual(pv_pan["allowed_modes"], ["import_panels"])
            r_ok = ctrl.apply_import_preview(pv_pan["preview_id"], mode="import_panels")
            self.assertTrue(r_ok["ok"], r_ok.get("message"))
            self.assertEqual(r_ok["updated_groups"], 15)
            self.assertGreaterEqual(r_ok["added_reserve_teachers"], 1)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 2. 导师为空、同名导师编号选择、真实校外导师、无导师列保留 + 正例回避与重开验证
    # ------------------------------------------------------------------

    def test_02_advisor_guards_duplicate_resolution_external_and_reopen_avoidance(self) -> None:
        db = self.tmp_dir / "p58_adv.defense"
        snap, cfg = build_scenario_58_3_mixed()
        # 故意制造同名两位教师（T001 与 T002 同名）
        dup_name = cfg.teachers[0].name
        t1_id = cfg.teachers[0].id
        t2_id = cfg.teachers[1].id
        cfg.teachers[1].name = dup_name
        create_college_project(db, snap, cfg)

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            fp0 = ctrl.get_state()["state"]["manual"]["state_fingerprint"]

            # 2a. 空白导师必须被 BLANK_ADVISOR 拦截，严禁写入 EXT-ADVISOR
            pv_blank = ctrl.preview_paste_import(
                "序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t补录生\t009001\t2024经济与金融1班\t"
            )
            self.assertTrue(pv_blank["ok"])
            self.assertEqual(len(pv_blank["advisor_analysis"]["missing_advisors"]), 1)
            r_blank = ctrl.apply_import_preview(pv_blank["preview_id"], mode="merge_students")
            self.assertFalse(r_blank["ok"])
            self.assertEqual(r_blank["error_code"], "BLANK_ADVISOR")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)

            # 2b. 同名导师未选编号必须被 AMBIGUOUS_ADVISOR 拦截并列出双候选（选用现有学生 1 名，保持 58 人可行规模）
            target_s = snap["input"]["students"][0]
            target_sid = target_s["id"]
            target_cls = cfg.student_ext[target_sid].class_name
            paste_dup = f"序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t{target_s['name']}\t{target_sid}\t{target_cls}\t{dup_name}"
            pv_dup = ctrl.preview_paste_import(paste_dup)
            self.assertTrue(pv_dup["ok"])
            amb_list = pv_dup["advisor_analysis"]["ambiguous_advisors"]
            self.assertEqual(len(amb_list), 1)
            cand_ids = {c["id"] for c in amb_list[0]["candidates"]}
            self.assertEqual(cand_ids, {t1_id, t2_id})
            r_dup = ctrl.apply_import_preview(pv_dup["preview_id"], mode="merge_students")
            self.assertFalse(r_dup["ok"])
            self.assertEqual(r_dup["error_code"], "AMBIGUOUS_ADVISOR")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)

            # 2c. 正例：明确选择 t2_id -> 合并导入 -> 真实联合排组 -> 验证 t2_id 绝不评该学生 -> 保存重开编号一致
            pv_dup_ok = ctrl.preview_paste_import(
                paste_dup,
                advisor_overrides={target_sid: t2_id},
            )
            self.assertTrue(pv_dup_ok["ok"])
            self.assertEqual(pv_dup_ok["advisor_analysis"]["ambiguous_advisors"], [])
            r_apply = ctrl.apply_import_preview(pv_dup_ok["preview_id"], mode="merge_students")
            self.assertTrue(r_apply["ok"], r_apply.get("message"))

            # 确认内存中该学生绑定的是精确编号 t2_id
            stu_updated = next(s for s in ctrl._snapshot["input"]["students"] if s["id"] == target_sid)
            self.assertEqual(stu_updated["advisor"], t2_id)

            # 真实求解 + 独立校验 + 保存 + 重开验证
            _solve_and_audit(ctrl)
            assigned_gid = ctrl._snapshot["result"]["assignments"][target_sid]
            assigned_grp = next(g for g in ctrl._snapshot["input"]["groups"] if g["id"] == assigned_gid)
            self.assertNotIn(t2_id, assigned_grp["teachers"], "指定导师绝不能出现在自己学生的答辩评委组中")

            sv = ctrl.save_revision(note="同名导师指定编号正例")
            self.assertTrue(sv["ok"], sv)
            self.assertTrue(ctrl.close_project()["ok"])
            self.assertTrue(ctrl.open_project_path(db, force=True)["ok"])
            reopened_s = next(s for s in ctrl._snapshot["input"]["students"] if s["id"] == target_sid)
            self.assertEqual(reopened_s["advisor"], t2_id)

            # 2d. 真实校外导师：未确认前报 EXTERNAL_ADVISOR_CONFIRM_REQUIRED，显式确认后成功且不加入评委池
            teacher_cnt_before = len(ctrl._college_cfg.teachers)
            pv_ext = ctrl.preview_paste_import(
                "序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t校外生\t009003\t2024经济与金融1班\t企业特聘导师甲"
            )
            self.assertTrue(pv_ext["ok"])
            self.assertEqual(len(pv_ext["advisor_analysis"]["external_advisors"]), 1)
            r_ext_blk = ctrl.apply_import_preview(pv_ext["preview_id"], mode="merge_students")
            self.assertFalse(r_ext_blk["ok"])
            self.assertEqual(r_ext_blk["error_code"], "EXTERNAL_ADVISOR_CONFIRM_REQUIRED")
            r_ext_ok = ctrl.apply_import_preview(
                pv_ext["preview_id"],
                mode="merge_students",
                confirm_external_advisors=True,
            )
            self.assertTrue(r_ext_ok["ok"], r_ext_ok.get("message"))
            self.assertEqual(len(ctrl._college_cfg.teachers), teacher_cnt_before, "校外导师绝不能被强制加入评委池")
            stu_9003 = next(s for s in ctrl._snapshot["input"]["students"] if s["id"] == "009003")
            self.assertEqual(stu_9003["advisor"], "企业特聘导师甲")
        finally:
            ctrl.cleanup()

    def test_03_no_advisor_col_preserves_approved_advisor_never_placeholder(self) -> None:
        # 9 列毕业答辩总表（defense_full）不含指导老师列：匹配现有学号保留已核准导师，陌生学号无导师则拦截
        db = self.tmp_dir / "p519_noadv.defense"
        snap, cfg = build_scenario_519_15_groups()
        create_college_project(db, snap, cfg)
        def_full = next(SAMPLE_EXPORTS_DEF_519.glob("*毕业答辩总表*.xlsx"))

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            orig_adv_map = {s["id"]: s["advisor"] for s in ctrl._snapshot["input"]["students"]}
            pv = ctrl.preview_excel_import(def_full)
            self.assertTrue(pv["ok"])
            self.assertFalse(pv["advisor_analysis"]["has_advisor_col"])
            self.assertEqual(pv["advisor_analysis"]["preserved_existing_count"], 519)
            self.assertEqual(pv["advisor_analysis"]["missing_advisors"], [])

            r = ctrl.apply_import_preview(pv["preview_id"], mode="replace_students")
            self.assertTrue(r["ok"], r.get("message"))
            after_adv_map = {s["id"]: s["advisor"] for s in ctrl._snapshot["input"]["students"]}
            self.assertEqual(after_adv_map, orig_adv_map)
            self.assertNotIn("EXT-ADVISOR", set(after_adv_map.values()))
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 3. 历史答辩组长导入：全套异常拦截 + 开题导毕业答辩 + 同阶段一次导二次 + 部分保留
    # ------------------------------------------------------------------

    def test_04_history_chair_guards_cross_stage_same_stage_and_partial_preserve(self) -> None:
        # 3a. 构造毕业论文答辩项目（defense, round=1），预排组并独立校验通过
        db_def = self.tmp_dir / "defense_58.defense"
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"]["stage"] = "defense"
        snap["meta"]["round"] = 1
        # 制造 1 对同名教师（测试历史组长同名编号确认）
        t0 = cfg.teachers[0]
        t1 = cfg.teachers[1]
        dup_chair_name = t0.name
        t1.name = dup_chair_name
        create_college_project(db_def, snap, cfg)

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db_def)["ok"])
            _solve_and_audit(ctrl)
            self.assertTrue(ctrl.save_revision(note="已排组毕业答辩")["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            self.assertTrue(ctrl.get_state()["state"]["status"]["audit_passed"])

            orig_students = deepcopy(ctrl._snapshot["input"]["students"])
            orig_assigns = deepcopy(ctrl._snapshot["result"]["assignments"])

            # 构造一份开题答辩历史块表（不标组长，且第 1 组含同名教师）
            t_map = cfg.teacher_map()
            g_rows = []
            for g in ctrl._snapshot["input"]["groups"]:
                gid = g["id"]
                gext = cfg.group_ext[gid]
                t_list = [t_map[tid].name for tid in [gext.chair_id, *gext.member_ids]]
                s_rows = [
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "advisor": t_map[s["advisor"]].name if s["advisor"] in t_map else s["advisor"],
                        "class_name": cfg.student_ext[s["id"]].class_name,
                    }
                    for s in ctrl._snapshot["input"]["students"]
                    if orig_assigns[s["id"]] == gid
                ]
                g_rows.append(
                    {
                        "group_id": gid,
                        "group_label": group_id_to_cn(gid),
                        "room": g["room"],
                        "teachers": t_list,
                        "students": s_rows,
                    }
                )
            # 确保第 1 组把同名教师放进来作为组长候选
            g_rows[0]["teachers"][0] = dup_chair_name

            hist_xlsx = self.tmp_dir / "proposal_r1_history.xlsx"
            _make_block_history_xlsx(hist_xlsx, g_rows, mark_chair=False)

            # (1) 未确认组长 -> UNCONFIRMED_CHAIRS
            pv_unconf = ctrl.preview_excel_import(hist_xlsx)
            self.assertTrue(pv_unconf["ok"])
            self.assertEqual(len(pv_unconf["history_analysis"]["unconfirmed_chairs"]), 3)
            r1 = ctrl.apply_import_preview(
                pv_unconf["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
            )
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "UNCONFIRMED_CHAIRS")

            # (2) 逐组确认组长，但第 1 组组长是同名教师且未选 teacher_id -> AMBIGUOUS_CHAIR_TEACHER
            chair_ovs = {g["group_id"]: g["teachers"][0] for g in g_rows}
            pv_amb_ch = ctrl.preview_excel_import(hist_xlsx, chair_overrides=chair_ovs)
            self.assertTrue(pv_amb_ch["ok"])
            self.assertEqual(len(pv_amb_ch["history_analysis"]["ambiguous_chair_teachers"]), 1)
            r2 = ctrl.apply_import_preview(
                pv_amb_ch["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
            )
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error_code"], "AMBIGUOUS_CHAIR_TEACHER")

            # (3) 明确指定同名组长的具体教师编号 t1.id，但未传来源阶段 -> MISSING_HISTORY_SOURCE_META
            pv_ready = ctrl.preview_excel_import(
                hist_xlsx,
                chair_overrides=chair_ovs,
                chair_teacher_id_overrides={g_rows[0]["group_id"]: t1.id},
            )
            self.assertTrue(pv_ready["ok"])
            self.assertTrue(pv_ready["history_analysis"]["can_apply_history"])
            r3 = ctrl.apply_import_preview(pv_ready["preview_id"], mode="import_history_chairs")
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["error_code"], "MISSING_HISTORY_SOURCE_META")

            # (4) 取消预览不改动任何状态
            fp_before_cancel = ctrl.get_state()["state"]["manual"]["state_fingerprint"]
            self.assertTrue(ctrl.cancel_import_preview(pv_ready["preview_id"])["ok"])
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp_before_cancel)

            # (5) 正例：开题（proposal, round=1）导入毕业答辩（defense, round=1）
            pv_ok = ctrl.preview_excel_import(
                hist_xlsx,
                chair_overrides=chair_ovs,
                chair_teacher_id_overrides={g_rows[0]["group_id"]: t1.id},
            )
            r_ok = ctrl.apply_import_preview(
                pv_ok["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
            )
            self.assertTrue(r_ok["ok"], r_ok.get("message"))
            self.assertEqual(r_ok["matched_history_chairs"], 58)
            self.assertEqual(ctrl._college_cfg.history_link.source_stage, "proposal")
            self.assertEqual(ctrl._college_cfg.history_link.source_round, 1)
            # 确认第 1 组学生写入的是精确编号 t1.id 而非姓名
            first_sid = g_rows[0]["students"][0]["id"]
            self.assertEqual(ctrl._college_cfg.history_link.chair_by_student[first_sid], t1.id)
            # 仅改历史：不替换学生、不清空现有分组、原审查凭证失效
            self.assertEqual(ctrl._snapshot["input"]["students"], orig_students)
            self.assertEqual(ctrl._snapshot["result"]["assignments"], orig_assigns)
            self.assertFalse(ctrl.get_state()["state"]["status"]["audit_passed"])

            # (6) 零匹配历史表（陌生学号）-> EMPTY_HISTORY_MATCH 且保留原有 58 条历史
            zero_rows = [
                {
                    "group_id": "G01",
                    "group_label": "第一组",
                    "room": "X901",
                    "teachers": [cfg.teachers[2].name, cfg.teachers[3].name, cfg.teachers[4].name],
                    "students": [{"id": "999999", "name": "陌生人", "advisor": cfg.teachers[5].name, "class_name": "2024经济与金融1班"}],
                }
            ]
            zero_xlsx = self.tmp_dir / "zero_match_hist.xlsx"
            _make_block_history_xlsx(zero_xlsx, zero_rows, mark_chair=True)
            pv_zero = ctrl.preview_excel_import(zero_xlsx)
            self.assertTrue(pv_zero["ok"])
            r_zero = ctrl.apply_import_preview(
                pv_zero["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=2,
            )
            self.assertFalse(r_zero["ok"])
            self.assertEqual(r_zero["error_code"], "EMPTY_HISTORY_MATCH")
            self.assertEqual(len(ctrl._college_cfg.history_link.chair_by_student), 58)

            # (7) 单一生效来源模型：跨阶段 merge 必须拦截，同来源部分合并保留既有记录，切换来源 replace 需显式确认
            part_rows = [
                {
                    **g_rows[1],
                    "teachers": [cfg.teachers[6].name, cfg.teachers[7].name, cfg.teachers[8].name],
                }
            ]
            part_xlsx = self.tmp_dir / "partial_r1_hist.xlsx"
            _make_block_history_xlsx(part_xlsx, part_rows, mark_chair=True)
            pv_part = ctrl.preview_excel_import(part_xlsx)
            self.assertTrue(pv_part["ok"])
            part_cnt = len(part_rows[0]["students"])
            self.assertEqual(pv_part["history_analysis"]["matched_count"], part_cnt)
            self.assertEqual(pv_part["history_analysis"]["missing_count"], 58 - part_cnt)

            # (7a) 当前历史为 proposal/1，试图以 defense/1 做 merge -> 跨阶段禁止混合，返回 HISTORY_SOURCE_MISMATCH
            r_cross_blk = ctrl.apply_import_preview(
                pv_part["preview_id"],
                mode="import_history_chairs",
                history_source_stage="defense",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertFalse(r_cross_blk["ok"])
            self.assertEqual(r_cross_blk["error_code"], "HISTORY_SOURCE_MISMATCH")
            self.assertEqual(ctrl._college_cfg.history_link.source_stage, "proposal")
            self.assertEqual(ctrl._college_cfg.history_link.source_round, 1)
            self.assertEqual(len(ctrl._college_cfg.history_link.chair_by_student), 58)

            # (7b) 正例：同来源（proposal/1）部分补录 merge，更新匹配到的 part_cnt 人，其余 58 - part_cnt 人完整保留
            r_merge = ctrl.apply_import_preview(
                pv_part["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertTrue(r_merge["ok"], r_merge.get("message"))
            self.assertEqual(len(ctrl._college_cfg.history_link.chair_by_student), 58)
            self.assertEqual(ctrl._college_cfg.history_link.source_stage, "proposal")
            self.assertEqual(ctrl._college_cfg.history_link.source_round, 1)
            self.assertEqual(ctrl._college_cfg.history_link.chair_by_student[first_sid], t1.id)
            self.assertEqual(
                ctrl._college_cfg.history_link.chair_by_student[part_rows[0]["students"][0]["id"]],
                cfg.teachers[6].id,
            )

            # (7c) 切换来源到 defense/1：replace 未确认 -> CONFIRM_HISTORY_REPLACE_REQUIRED；确认后仅启用本次匹配的 part_cnt 人
            pv_part2 = ctrl.preview_excel_import(part_xlsx)
            r_rep_blk = ctrl.apply_import_preview(
                pv_part2["preview_id"],
                mode="import_history_chairs",
                history_source_stage="defense",
                history_source_round=1,
                history_merge_policy="replace",
                confirm_switch_source=False,
            )
            self.assertFalse(r_rep_blk["ok"])
            self.assertEqual(r_rep_blk["error_code"], "CONFIRM_HISTORY_REPLACE_REQUIRED")
            self.assertEqual(len(ctrl._college_cfg.history_link.chair_by_student), 58)
            self.assertEqual(ctrl._college_cfg.history_link.source_stage, "proposal")

            r_rep_ok = ctrl.apply_import_preview(
                pv_part2["preview_id"],
                mode="import_history_chairs",
                history_source_stage="defense",
                history_source_round=1,
                history_merge_policy="replace",
                confirm_switch_source=True,
            )
            self.assertTrue(r_rep_ok["ok"])
            self.assertEqual(ctrl._college_cfg.history_link.source_stage, "defense")
            self.assertEqual(ctrl._college_cfg.history_link.source_round, 1)
            self.assertEqual(len(ctrl._college_cfg.history_link.chair_by_student), part_cnt)
            self.assertEqual(r_rep_ok["deactivated_count"], 58 - part_cnt)
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 4. 预览 A 后修改粘贴文本为 B 直接确认 -> 旧预览必须失效
    # ------------------------------------------------------------------

    def test_05_stale_paste_preview_invalidated_on_edit_or_repreview(self) -> None:
        db = self.tmp_dir / "p58_stale.defense"
        snap, cfg = build_scenario_58_3_mixed()
        create_college_project(db, snap, cfg)
        adv_name = cfg.teachers[0].name

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db)["ok"])
            fp0 = ctrl.get_state()["state"]["manual"]["state_fingerprint"]

            paste_a = f"序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t预览甲\t009101\t2024经济与金融1班\t{adv_name}"
            paste_b = f"序号\t学生姓名\t学号\t专业班级\t确定导师姓名\n1\t修改乙\t009102\t2024经济与金融1班\t{adv_name}"

            pv_a = ctrl.preview_paste_import(paste_a)
            self.assertTrue(pv_a["ok"])
            hash_b = hashlib.sha256(paste_b.encode("utf-8")).hexdigest()

            # 模拟前端或调用方文本已变为 B 却仍拿旧 preview_id_A 提交 -> STALE_PREVIEW
            r_stale = ctrl.apply_import_preview(
                pv_a["preview_id"],
                mode="merge_students",
                expected_content_hash=hash_b,
            )
            self.assertFalse(r_stale["ok"])
            self.assertEqual(r_stale["error_code"], "STALE_PREVIEW")
            self.assertEqual(ctrl.get_state()["state"]["manual"]["state_fingerprint"], fp0)

            # 生成新预览 B 后，旧预览 A 自动从内存清除，绝不可重放
            pv_b = ctrl.preview_paste_import(paste_b)
            self.assertTrue(pv_b["ok"])
            r_old = ctrl.apply_import_preview(pv_a["preview_id"], mode="merge_students")
            self.assertFalse(r_old["ok"])
            self.assertEqual(r_old["error_code"], "PREVIEW_NOT_FOUND")

            # 使用最新预览 B 正常导入成功
            r_new = ctrl.apply_import_preview(
                pv_b["preview_id"],
                mode="merge_students",
                expected_content_hash=pv_b["content_hash"],
            )
            self.assertTrue(r_new["ok"], r_new.get("message"))
            sids = {s["id"] for s in ctrl._snapshot["input"]["students"]}
            self.assertIn("009102", sids)
            self.assertNotIn("009101", sids)
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
