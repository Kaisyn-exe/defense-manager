"""第八轮（ROUND-08）历届项目管理、完整交接、仅交规则、换机恢复、新一届启用与安全边界综合测试套件。

严格对齐 docs/round-08/ACCEPTANCE.md（01–16 项验收标准）与 docs/ROUND-08-START.md：
- 仅使用 100% 虚构测试项目副本（不碰任何真实师生数据，不改历史目录原件）；
- 完整构造 A（2027届开题第1次，519人15组，>=3版，含前导零学号/同名/唯一哨兵标记）、
  B（由A衍生2027届开题第2次，58人3组）、C（2027届毕业第1次独立项目）、D（2028届沿用新建）；
- 覆盖全部 16 项专项验收（第 15 项区分 macOS 同机模拟；第 16 项校验交付与文档基线）
  + 第七轮安全边界直接针对 Round8DesktopController 复测 + 跨平台原子锁兜底验证。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from desktop_app_11_header.archive_handover.handover import (
    HANDOVER_FORMAT_TAG,
    export_handover_bundle,
    restore_handover_bundle,
    verify_handover_bundle,
)
from desktop_app_11_header.archive_handover.registry import (
    ArchiveProjectRegistry,
    scan_directory_for_defense_files,
)
from desktop_app_11_header.archive_handover.rules_bundle import (
    ALLOWED_MAJOR_KEYS,
    ALLOWED_RULE_SETTINGS_KEYS,
    ALLOWED_TOP_KEYS,
    validate_and_load_rules_bundle,
)
from desktop_app_11_header.bridge import MANUAL_12_COLLEGE_DEFENSE
from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_58_3_mixed,
)
from desktop_app_11_header.college_rules.storage import (
    create_college_project,
    read_college_revision,
    save_college_revision,
)
from desktop_app_11_header.results_flow.models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
)
from project_store.schema import compute_sha256
from desktop_app_11_header.results_flow.storage import (
    project_cross_process_lock,
    read_result_flow_state,
)
from desktop_app_11_header.round8_controller import Round8DesktopController
from desktop_app_11_header.tests.test_round7_results_and_next_round import _solve_audit_save

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "desktop_app_7" / "demo_projects"
DEMO_519 = DEMO_DIR / "demo_519_first_round.defense"
DEMO_58 = DEMO_DIR / "demo_58_three_sources.defense"
LEGACY_DEMO_519 = REPO_ROOT / "docs" / "ui-e" / "demo-519.defense"

# 唯一哨兵字符串，用于强验证“仅交规则”与“manifest.json”零隐私泄漏、“沿用上届”零跨届残留
SENTINEL_RAW_OPINION = "SENTINEL_RAW_OPINION_XY991_不许泄入规则包"
SENTINEL_INTERNAL_NOTE = "SENTINEL_INTERNAL_NOTE_ZW882_内部复核"
SENTINEL_PUBLIC_NOTE = "SENTINEL_PUBLIC_NOTE_QP773_对外提示"
SENTINEL_SECRETARY = "虚构秘书哨兵_SEC551"
SENTINEL_ASSISTANT = "虚构助理哨兵_AST662"
SENTINEL_B_OPINION = "SENTINEL_B_OPINION_RR443_二答原句"


def _build_fictional_cohort_suite(work_dir: Path) -> dict[str, Path]:
    """基于纯虚构样例在 work_dir 下搭建 A（519人>=3版）、B（A衍生的58人）、C（独立毕业1次）。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    path_a = work_dir / "A_2027_proposal_r1.defense"
    shutil.copyfile(DEMO_519, path_a)

    # 为 A 补充第 2、3 版并写入唯一哨兵标记（秘书、助理、原始意见、内部备注、公开备注）
    ctrl_a = Round8DesktopController(registry_path=work_dir / "_setup_reg.json")
    try:
        assert ctrl_a.open_project_path(path_a, force=True)["ok"]
        st_a = ctrl_a.get_state()["state"]
        # 确认存在至少 2 个组，为第 1 组写秘书与助理，保存新版本
        g1_id = st_a["groups"][0]["id"]
        assert ctrl_a.update_group_staff(g1_id, secretary=SENTINEL_SECRETARY, assistant=SENTINEL_ASSISTANT)["ok"]
        assert ctrl_a.run_independent_audit()["ok"]
        r_save2 = ctrl_a.save_revision(note="补充哨兵秘书助理版本")
        assert r_save2["ok"], r_save2

        # 再做一次无害备注版确保 >= 3 个历史版本
        if r_save2["rev"] < 3:
            assert ctrl_a.update_group_staff(g1_id, secretary=SENTINEL_SECRETARY + "_V3", assistant=SENTINEL_ASSISTANT)["ok"]
            assert ctrl_a.run_independent_audit()["ok"]
            r_save3 = ctrl_a.save_revision(note="第三版定稿")
            assert r_save3["ok"], r_save3

        # 用一次粘贴导入 + 批量决定在最新分组版本上完整确认全员 519 人（58 人参加二答，461 人通过不参加）
        st_a2 = ctrl_a.get_state()["state"]
        all_sids = [s["id"] for s in st_a2["students"]]
        part_list = all_sids[:58]
        not_part_list = all_sids[58:]
        part_set = set(part_list)

        paste_lines = ["学号\t姓名\t结果\t修改意见"]
        for s in st_a2["students"]:
            if s["id"] in part_set:
                paste_lines.append(f"{s['id']}\t{s['name']}\t不通过\t需完善研究框架后参加二答")
            else:
                paste_lines.append(f"{s['id']}\t{s['name']}\t通过\t同意开题")
        pv_imp = ctrl_a.preview_result_paste_import(
            "\n".join(paste_lines),
            source_label="第3版哨兵汇总表",
            source_purpose="organized_result",
            cohort=2027,
            stage="proposal",
            round_num=1,
        )
        assert pv_imp["ok"], pv_imp
        ap_imp = ctrl_a.apply_result_import_preview(pv_imp["preview_id"])
        assert ap_imp["ok"], ap_imp
        src_id = ap_imp["source_id"]

        # 批量采纳结论、确认结果、授权公开、分别设置下轮去向
        pv_ad = ctrl_a.preview_batch_decision(
            all_sids,
            visible_student_ids=all_sids,
            action="adopt_source_conclusion",
            params={"source_id": src_id},
        )
        assert pv_ad["ok"] and ctrl_a.apply_batch_decision(pv_ad["preview_id"])["ok"]

        pv_cf = ctrl_a.preview_batch_decision(
            all_sids,
            visible_student_ids=all_sids,
            action="confirm_results",
            params={},
        )
        assert pv_cf["ok"] and ctrl_a.apply_batch_decision(pv_cf["preview_id"])["ok"]

        pv_au = ctrl_a.preview_batch_decision(
            all_sids,
            visible_student_ids=all_sids,
            action="authorize_publish",
            params={},
        )
        assert pv_au["ok"] and ctrl_a.apply_batch_decision(pv_au["preview_id"])["ok"]

        pv_np = ctrl_a.preview_batch_decision(
            not_part_list,
            visible_student_ids=all_sids,
            action="set_next_round",
            params={"next_round_decision": DECISION_NOT_PARTICIPATE, "decision_basis": "通过不参加二答"},
        )
        assert pv_np["ok"] and ctrl_a.apply_batch_decision(pv_np["preview_id"])["ok"]

        pv_pt = ctrl_a.preview_batch_decision(
            part_list,
            visible_student_ids=all_sids,
            action="set_next_round",
            params={"next_round_decision": DECISION_PARTICIPATE, "decision_basis": "不通过参加二答"},
        )
        assert pv_pt["ok"] and ctrl_a.apply_batch_decision(pv_pt["preview_id"])["ok"]

        sid_first = not_part_list[0]
        sid_second = part_list[0]
        assert ctrl_a.add_manual_result_entry(
            sid_first,
            raw_conclusion="pass",
            raw_opinion=SENTINEL_RAW_OPINION,
            raw_score="88",
            source_label="手工哨兵核验表",
        )["ok"]
        assert ctrl_a.update_student_decision(
            sid_first,
            final_conclusion="pass",
            public_note=SENTINEL_PUBLIC_NOTE,
            internal_note=SENTINEL_INTERNAL_NOTE,
            result_confirmed=True,
            publish_authorized=True,
            next_round_decision=DECISION_NOT_PARTICIPATE,
            decision_basis="哨兵确认通过",
        )["ok"]
        assert ctrl_a.update_student_decision(
            sid_second,
            final_conclusion="fail",
            public_note="",
            internal_note="未公开哨兵内注",
            result_confirmed=True,
            publish_authorized=False,
            next_round_decision=DECISION_PARTICIPATE,
            decision_basis="待二答核验",
        )["ok"]
        r_rf = ctrl_a.save_result_flow(note="A 哨兵结果批次")
        assert r_rf["ok"], r_rf

        # 由 A 真实衍生子项目 B（按 project_id + rev 关联，保留 58 人进入二答）
        pv_b = ctrl_a.preview_next_round_project()
        assert pv_b["ok"] and pv_b["plan"]["can_create"], pv_b
        path_b = work_dir / "B_2027_proposal_r2.defense"
        r_b = ctrl_a.create_next_round_project(
            pv_b["preview_id"],
            output_path=path_b,
            title="2027届第2次开题答辩（虚构子项目B）",
            group_count=3,
            max_size_diff=1,
            include_teacher_roster=True,
            link_parent_history=True,
        )
        assert r_b["ok"], r_b
    finally:
        ctrl_a.cleanup()

    # 打开 B：勾选 9 名覆盖学生专业的正式教师并自动联合排组保存（真实验证二答分组与历史组长回避），再写入 B 的结果哨兵
    ctrl_b = Round8DesktopController(registry_path=work_dir / "_setup_reg.json")
    try:
        assert ctrl_b.open_project_path(path_b, force=True)["ok"]
        st_b0 = ctrl_b.get_state()["state"]
        # 按学生主专业分布选 9 名教师激活为 formal（每组 3 人，覆盖各专业且含组长资格）
        from collections import Counter
        stu_m_counts = Counter(s["major_id"] for s in st_b0["students"])
        top_majors = [m for m, _ in stu_m_counts.most_common()]
        picked: list[dict] = []
        picked_ids: set[str] = set()
        for mid in top_majors:
            for t in st_b0["college"]["teachers"]:
                if t["id"] in picked_ids:
                    continue
                if mid in t["major_ids"]:
                    picked.append(t)
                    picked_ids.add(t["id"])
                    if len([x for x in picked if mid in x["major_ids"]]) >= 3 or len(picked) >= 9:
                        break
            if len(picked) >= 9:
                break
        for t in st_b0["college"]["teachers"]:
            if len(picked) >= 9:
                break
            if t["id"] not in picked_ids:
                picked.append(t)
                picked_ids.add(t["id"])
        for idx, t in enumerate(picked[:9]):
            assert ctrl_b.upsert_teacher(
                {
                    "id": t["id"],
                    "name": t["name"],
                    "major_ids": list(t["major_ids"]),
                    "title": t.get("title", ""),
                    "can_chair": True if idx < 5 else bool(t.get("can_chair")),
                    "status": "formal",
                }
            )["ok"]
        _solve_audit_save(ctrl_b, keep_existing_teachers=False, note="二答自动排组定稿")

        st_b = ctrl_b.get_state()["state"]
        b_sid0 = st_b["students"][0]["id"]
        r_m_b = ctrl_b.add_manual_result_entry(
            b_sid0,
            raw_conclusion="pass",
            raw_opinion=SENTINEL_B_OPINION,
            raw_score="85",
            source_label="二答小组记录",
        )
        assert r_m_b["ok"], r_m_b
        assert ctrl_b.update_student_decision(
            b_sid0,
            final_conclusion="pass",
            public_note="二答通过",
            internal_note="二答内部核验",
            result_confirmed=True,
            publish_authorized=True,
            decision_basis="二答确认",
        )["ok"]
        assert ctrl_b.save_result_flow(note="B 哨兵结果批次")["ok"]
    finally:
        ctrl_b.cleanup()

    # 独立项目 C：2027 届第 1 次毕业论文答辩（无父项目）
    path_c = work_dir / "C_2027_defense_r1.defense"
    snap_c, cfg_c = build_scenario_58_3_mixed()
    snap_c["meta"]["title"] = "2027届第1次毕业论文答辩（虚构项目C）"
    snap_c["meta"]["cohort"] = 2027
    snap_c["meta"]["stage"] = "defense"
    snap_c["meta"]["round"] = 1
    create_college_project(path_c, snap_c, cfg_c, note="创建独立项目C")

    (work_dir / "_setup_reg.json").unlink(missing_ok=True)
    return {"A": path_a, "B": path_b, "C": path_c}


class Round8ArchiveHandoverTests(unittest.TestCase):
    _suite_tmp: tempfile.TemporaryDirectory[str]
    _master_files: dict[str, Path]

    @classmethod
    def setUpClass(cls) -> None:
        cls._suite_tmp = tempfile.TemporaryDirectory(prefix="r8_master_suite_")
        cls._master_files = _build_fictional_cohort_suite(Path(cls._suite_tmp.name) / "master")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._suite_tmp.cleanup()

    def _copy_suite(self, dest_dir: Path) -> dict[str, Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        out: dict[str, Path] = {}
        for k, src in self._master_files.items():
            dst = dest_dir / src.name
            shutil.copyfile(src, dst)
            out[k] = dst
        return out

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r8_archive_handover_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # 验收 01 / 02 / 03 / 04：历届登记、检索、失联重定位、分叉识别、归档只读与移出
    # ------------------------------------------------------------------

    def test_01_02_03_04_registry_search_relocate_fork_and_archive_readonly(self) -> None:
        files = self._copy_suite(self.tmp_dir / "work")
        reg_file = self.tmp_dir / "registry.json"

        ctrl = Round8DesktopController(registry_path=reg_file)
        try:
            r_reg = ctrl.register_project_files([files["A"], files["B"], files["C"]])
            self.assertTrue(r_reg["ok"])
            self.assertEqual(r_reg["registered_count"], 3)

            # 01：关闭重建实例（模拟重启软件），验证按届别/阶段/次数筛选与 B->A 按 project_id 关联
            ctrl.cleanup()
            ctrl = Round8DesktopController(registry_path=reg_file)

            all_list = ctrl.list_archive_projects()
            self.assertTrue(all_list["ok"])
            self.assertEqual(all_list["total"], 3)
            self.assertIn(2027, all_list["cohorts"])

            ent_a = next(e for e in all_list["items"] if Path(e["path"]).resolve() == files["A"].resolve())
            ent_b = next(e for e in all_list["items"] if Path(e["path"]).resolve() == files["B"].resolve())
            ent_c = next(e for e in all_list["items"] if Path(e["path"]).resolve() == files["C"].resolve())

            self.assertEqual(ent_b["parent_project_id"], ent_a["project_id"])
            self.assertEqual(ent_b["parent_status"], "linked")
            self.assertGreaterEqual(ent_a["rev_count"], 3)

            # 筛选：仅查毕业阶段应只剩 C；查第 2 次应只剩 B
            only_def = ctrl.list_archive_projects(stage="defense")
            self.assertEqual([e["project_id"] for e in only_def["items"]], [ent_c["project_id"]])
            only_r2 = ctrl.list_archive_projects(cohort=2027, round_num=2)
            self.assertEqual([e["project_id"] for e in only_r2["items"]], [ent_b["project_id"]])

            # 校验索引 JSON 文件中不含任何学生/教师姓名、学号或哨兵备注
            reg_raw = reg_file.read_text(encoding="utf-8")
            self.assertNotIn(SENTINEL_RAW_OPINION, reg_raw)
            self.assertNotIn(SENTINEL_INTERNAL_NOTE, reg_raw)
            self.assertNotIn(SENTINEL_SECRETARY, reg_raw)

            # 02：移动 A 到新位置，并用 C 的副本冒充 A 的同名文件 -> A 显示 missing 且拒绝错号重定位
            moved_dir = self.tmp_dir / "moved_store"
            moved_dir.mkdir(parents=True, exist_ok=True)
            moved_a = moved_dir / "A_relocated.defense"
            shutil.move(str(files["A"]), str(moved_a))

            fake_same_title = moved_dir / "A_2027_proposal_r1.defense"
            shutil.copyfile(files["C"], fake_same_title)

            after_move = ctrl.list_archive_projects()
            ent_a_missing = next(e for e in after_move["items"] if e["entry_id"] == ent_a["entry_id"])
            self.assertEqual(ent_a_missing["status"], "missing")

            bad_reloc = ctrl.relocate_archive_project(ent_a["entry_id"], fake_same_title)
            self.assertFalse(bad_reloc["ok"])
            self.assertEqual(bad_reloc["error_code"], "PROJECT_ID_MISMATCH")

            ok_reloc = ctrl.relocate_archive_project(ent_a["entry_id"], moved_a)
            self.assertTrue(ok_reloc["ok"])
            self.assertEqual(Path(ok_reloc["entry"]["path"]).resolve(), moved_a.resolve())
            after_reloc = ctrl.list_archive_projects()
            ent_a_avail = next(e for e in after_reloc["items"] if e["entry_id"] == ent_a["entry_id"])
            self.assertEqual(ent_a_avail["status"], "ok")

            # 03：同一项目副本分叉识别（复制 moved_a 到另处，各自在同一 rev+1 上写不同内容）
            fork_copy = self.tmp_dir / "fork_dir" / "A_fork_copy.defense"
            fork_copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(moved_a, fork_copy)

            # 对原件追加 rev+1（改秘书为分支1）
            assert ctrl.open_project_path(moved_a, force=True)["ok"]
            g1 = ctrl.get_state()["state"]["groups"][0]["id"]
            assert ctrl.update_group_staff(g1, secretary="分叉分支甲")["ok"]
            assert ctrl.run_independent_audit()["ok"]
            assert ctrl.save_revision(note="分支甲")["ok"]
            assert ctrl.close_project(force=True)["ok"]

            # 对副本追加相同版本号 rev+1（改秘书为分支2）
            assert ctrl.open_project_path(fork_copy, force=True)["ok"]
            g1_f = ctrl.get_state()["state"]["groups"][0]["id"]
            assert ctrl.update_group_staff(g1_f, secretary="分叉分支乙")["ok"]
            assert ctrl.run_independent_audit()["ok"]
            assert ctrl.save_revision(note="分支乙")["ok"]
            assert ctrl.close_project(force=True)["ok"]

            # 登记分叉副本，系统必须标出 duplicate + forked 与分叉版本号，绝不覆盖或自动合并
            assert ctrl.register_project_files([fork_copy])["ok"]
            fork_list = ctrl.list_archive_projects()
            a_entries = [e for e in fork_list["items"] if e["project_id"] == ent_a["project_id"]]
            self.assertEqual(len(a_entries), 2)
            for item in a_entries:
                self.assertEqual(item["status"], "forked")
                self.assertTrue(len(item["fork_revs"]) >= 1)

            # 04：归档只读保护、解除归档、仅从列表移出（不删盘文件）及旧版兼容文件只读不变
            bytes_before = moved_a.read_bytes()
            r_arch = ctrl.set_archive_project_archived(ent_a["entry_id"], True)
            self.assertTrue(r_arch["ok"])
            self.assertTrue(ctrl.open_project_path(moved_a, force=True)["ok"])
            self.assertTrue(ctrl.get_state()["state"]["status"]["is_archived_readonly"])

            # 归档状态下拦截所有写操作（保存、恢复、改决定、改秘书、改专业）
            self.assertEqual(ctrl.save_revision(note="应拦截")["error_code"], "PROJECT_ARCHIVED_READ_ONLY")
            self.assertEqual(ctrl.restore_revision(1)["error_code"], "PROJECT_ARCHIVED_READ_ONLY")
            self.assertEqual(ctrl.save_result_flow(note="应拦截")["error_code"], "PROJECT_ARCHIVED_READ_ONLY")
            self.assertEqual(
                ctrl.update_group_staff(g1, secretary="不允许")["error_code"],
                "PROJECT_ARCHIVED_READ_ONLY",
            )
            self.assertEqual(
                ctrl.update_student_decision(ctrl.get_state()["state"]["students"][0]["id"], internal_note="不允许")["error_code"],
                "PROJECT_ARCHIVED_READ_ONLY",
            )
            # 历史版本仍可查看且磁盘文件零字节变动
            cmp_res = ctrl.compare_revisions(1, 2)
            self.assertTrue(cmp_res["ok"])
            self.assertEqual(moved_a.read_bytes(), bytes_before)

            # 解除归档后恢复正常可写
            self.assertTrue(ctrl.set_archive_project_archived(ent_a["entry_id"], False)["ok"])
            self.assertFalse(ctrl.get_state()["state"]["status"]["is_archived_readonly"])
            self.assertTrue(ctrl.update_group_staff(g1, secretary="解除归档可编辑")["ok"])
            self.assertTrue(ctrl.close_project(force=True)["ok"])

            # 移出列表绝不删除磁盘文件，且可重新登记
            self.assertTrue(ctrl.remove_archive_project(ent_a["entry_id"])["ok"])
            self.assertTrue(moved_a.exists())
            self.assertTrue(ctrl.register_project_files([moved_a])["ok"])

            # 旧版兼容文件：即使登记且未归档，也始终保持旧版只读（LEGACY_READ_ONLY），不能解除归档变成可写
            legacy_copy = self.tmp_dir / "legacy_519.defense"
            shutil.copyfile(LEGACY_DEMO_519, legacy_copy)
            reg_leg = ctrl.register_project_files([legacy_copy])
            self.assertTrue(reg_leg["ok"])
            leg_entry_id = reg_leg["registered"][0]["entry_id"]
            self.assertTrue(ctrl.set_archive_project_archived(leg_entry_id, False)["ok"])
            self.assertTrue(ctrl.open_project_path(legacy_copy, force=True)["ok"])
            self.assertTrue(ctrl.get_state()["state"]["status"]["is_legacy"])
            r_leg_save = ctrl.save_revision(note="旧版不得覆盖")
            self.assertFalse(r_leg_save["ok"])
            self.assertEqual(r_leg_save["error_code"], "LEGACY_READ_ONLY")
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 05 / 06 / 07 / 08：未保存门禁、完整交接、只读验包、换机恢复与恢复后续编+R7边界
    # ------------------------------------------------------------------

    def test_05_06_07_08_handover_unsaved_guard_restore_and_post_restore_round7_guards(self) -> None:
        orig_dir = self.tmp_dir / "old_pc_work"
        files = self._copy_suite(orig_dir)
        reg_old = self.tmp_dir / "old_pc_reg.json"

        ctrl_old = Round8DesktopController(registry_path=reg_old)
        try:
            # 05：A 打开且存在未保存编辑 + 未确认预览 -> 交接预览须预警，未确认时拒绝，取消不丢编辑与撤销栈
            assert ctrl_old.open_project_path(files["A"], force=True)["ok"]
            st0 = ctrl_old.get_state()["state"]
            sid0 = st0["students"][0]["id"]
            g0_id = st0["students"][0]["group_id"]
            # 先写入一条未保存结果草稿（此时分组干净已核验），再锁学生并建换组预览
            assert ctrl_old.run_independent_audit()["ok"]
            assert ctrl_old.update_student_decision(sid0, internal_note="尚未保存的结果草稿")["ok"]
            assert ctrl_old.set_student_lock_manual(sid0, True)["ok"]
            other_g = next(g["id"] for g in st0["groups"] if g["id"] != g0_id)
            pv_m = ctrl_old.preview_manual_move(sid0, other_g)
            self.assertTrue(pv_m["ok"])

            pv_ho = ctrl_old.preview_handover_export([files["A"], files["B"], files["C"]])
            self.assertTrue(pv_ho["ok"])
            self.assertTrue(pv_ho["has_open_unsaved"])
            self.assertTrue(len(pv_ho["unsaved_reasons"]) >= 2)

            bundle_dir = self.tmp_dir / "usb_handover" / "handover_ABC"
            # 未勾仅备份已保存版本 -> 阻断
            blk_unsaved = ctrl_old.run_handover_export(
                [files["A"], files["B"], files["C"]],
                bundle_dir,
                confirm_unencrypted_privacy=True,
                only_saved_revisions_confirmed=False,
            )
            self.assertFalse(blk_unsaved["ok"])
            self.assertEqual(blk_unsaved["error_code"], "UNSAVED_WORK_FOR_HANDOVER")
            self.assertFalse(bundle_dir.exists())

            # 未勾隐私确认 -> 阻断
            blk_priv = ctrl_old.run_handover_export(
                [files["A"], files["B"], files["C"]],
                bundle_dir,
                confirm_unencrypted_privacy=False,
                only_saved_revisions_confirmed=True,
            )
            self.assertFalse(blk_priv["ok"])
            self.assertEqual(blk_priv["error_code"], "PRIVACY_CONFIRM_REQUIRED")
            self.assertFalse(bundle_dir.exists())

            # 确认“仅备份已保存版本”+ 确认未加密隐私 -> 成功导出，且不丢原编辑与撤销栈
            ok_ho = ctrl_old.run_handover_export(
                [files["A"], files["B"], files["C"]],
                bundle_dir,
                confirm_unencrypted_privacy=True,
                only_saved_revisions_confirmed=True,
            )
            self.assertTrue(ok_ho["ok"], ok_ho)
            self.assertTrue(ctrl_old.get_state()["state"]["status"]["dirty"])
            self.assertTrue(ctrl_old.get_state()["state"]["manual"]["can_undo"])
            self.assertTrue(ctrl_old.get_state()["state"]["status"]["has_unsaved_result_draft"])

            # 06：单独仅交接子项目 B -> 必须明确提示父项目 A 不在本次交接范围，绝不悄悄夹带 A
            bundle_b_only = self.tmp_dir / "usb_handover" / "handover_B_only"
            ok_b_only = ctrl_old.run_handover_export(
                [files["B"]],
                bundle_b_only,
                confirm_unencrypted_privacy=True,
            )
            self.assertTrue(ok_b_only["ok"], ok_b_only)
            self.assertEqual(ok_b_only["project_count"], 1)
            self.assertEqual(len(ok_b_only["missing_parents_in_bundle"]), 1)
            self.assertEqual(len(list((bundle_b_only / "projects").glob("*.defense"))), 1)

            # 校验 manifest.json 与 交接说明.txt 不含任何隐私、哨兵或绝对路径
            manifest_txt = (bundle_dir / "manifest.json").read_text(encoding="utf-8")
            readme_txt = (bundle_dir / "交接说明.txt").read_text(encoding="utf-8")
            for forbidden in (
                SENTINEL_RAW_OPINION,
                SENTINEL_INTERNAL_NOTE,
                SENTINEL_PUBLIC_NOTE,
                SENTINEL_SECRETARY,
                SENTINEL_ASSISTANT,
                SENTINEL_B_OPINION,
                str(orig_dir),
                str(self.tmp_dir),
            ):
                self.assertNotIn(forbidden, manifest_txt)
                self.assertNotIn(forbidden, readme_txt)
        finally:
            ctrl_old.cleanup()

        # 07：模拟彻底换机——先删除旧电脑原目录，再恢复到全新工作目录，恢复后再删掉 U 盘交接目录
        shutil.rmtree(orig_dir)
        self.assertFalse(orig_dir.exists())

        new_pc_work = self.tmp_dir / "new_pc_work"
        new_pc_reg = self.tmp_dir / "new_pc_reg.json"
        ctrl_new = Round8DesktopController(registry_path=new_pc_reg)
        try:
            ver = ctrl_new.verify_handover_directory(bundle_dir)
            self.assertTrue(ver["ok"], ver)
            self.assertEqual(ver["verified_count"], 3)

            pv_rst = ctrl_new.preview_restore_handover(bundle_dir, new_pc_work)
            self.assertTrue(pv_rst["ok"] and pv_rst["can_restore"], pv_rst)

            rst = ctrl_new.execute_restore_handover(bundle_dir, new_pc_work)
            self.assertTrue(rst["ok"], rst)
            self.assertEqual(rst["restored_count"], 3)

            # 移走交接包介质后，新电脑工作目录仍应完全独立可打开
            shutil.rmtree(bundle_dir)
            self.assertFalse(bundle_dir.exists())

            listed = ctrl_new.list_archive_projects()
            self.assertEqual(listed["total"], 3)
            ent_a = next(e for e in listed["items"] if e["stage"] == "proposal" and e["round"] == 1)
            ent_b = next(e for e in listed["items"] if e["stage"] == "proposal" and e["round"] == 2)
            # 父子按 project_id 重连，不依赖旧电脑路径
            self.assertEqual(ent_b["parent_project_id"], ent_a["project_id"])
            self.assertEqual(ent_b["parent_status"], "linked")
            self.assertEqual(ent_b["parent_entries"][0]["path"], ent_a["path"])

            # 深度逐版与结果批次复核：A 的原始意见/内部备注/公开备注与所有历史版完整保留
            rf_a = read_result_flow_state(ent_a["path"]).get("state")
            self.assertIsNotNone(rf_a)
            raw_opinions_a = [rec.raw_opinion for src in rf_a.sources for rec in src.entries.values()]
            self.assertIn(SENTINEL_RAW_OPINION, raw_opinions_a)
            self.assertTrue(any(d.internal_note == SENTINEL_INTERNAL_NOTE for d in rf_a.decisions.values()))
            self.assertTrue(any(d.public_note == SENTINEL_PUBLIC_NOTE for d in rf_a.decisions.values()))

            rf_b = read_result_flow_state(ent_b["path"]).get("state")
            self.assertIsNotNone(rf_b)
            self.assertIn(SENTINEL_B_OPINION, [rec.raw_opinion for src in rf_b.sources for rec in src.entries.values()])

            # 08：换机恢复后在 A 上验证双窗口/跨进程第七轮安全边界仍全部生效，随后再追加新版本确认可正常续编
            path_a_new = Path(ent_a["path"])
            assert ctrl_new.open_project_path(path_a_new, force=True)["ok"]
            assert ctrl_new.run_independent_audit()["ok"]

            # 启动旧窗口快照，再由另一个控制器撤销 1 人公开授权、改 1 人不参加，检验旧窗口拦截与重开计数
            pv_next_before = ctrl_new.preview_next_round_project()
            self.assertTrue(pv_next_before["ok"] and pv_next_before["plan"]["can_create"], pv_next_before)
            participants_before = [p["student_id"] for p in pv_next_before["plan"]["participants"]]
            target_revoke = next(
                s["id"]
                for s in ctrl_new.get_state()["state"]["students"]
                if s["id"] not in participants_before
            )
            target_drop = participants_before[0]

            ctrl_win2 = Round8DesktopController(registry_path=new_pc_reg)
            try:
                assert ctrl_win2.open_project_path(path_a_new, force=True)["ok"]
                assert ctrl_win2.run_independent_audit()["ok"]
                assert ctrl_win2.update_student_decision(
                    target_revoke,
                    publish_authorized=False,
                    decision_basis="换机后撤回授权",
                )["ok"]
                assert ctrl_win2.update_student_decision(
                    target_drop,
                    next_round_decision=DECISION_NOT_PARTICIPATE,
                    decision_basis="换机后改不参加",
                )["ok"]
                assert ctrl_win2.save_result_flow(note="换机后双窗口更新授权与下轮名单")["ok"]
            finally:
                ctrl_win2.cleanup()

            # 旧窗口 ctrl_new 导出成绩与建下一轮均须报 STALE_DISK_STATE 且不留成品
            stale_out = self.tmp_dir / "stale_after_restore_out"
            r_stale_exp = ctrl_new.export_college_materials(output_dir=stale_out, templates=["student8"])
            self.assertFalse(r_stale_exp["ok"])
            self.assertEqual(r_stale_exp["error_code"], "STALE_DISK_STATE")
            self.assertFalse(stale_out.exists())

            r_stale_next = ctrl_new.create_next_round_project(
                pv_next_before["preview_id"],
                output_path=self.tmp_dir / "stale_child.defense",
                title="过期子项目",
            )
            self.assertFalse(r_stale_next["ok"])
            self.assertEqual(r_stale_next["error_code"], "STALE_DISK_STATE")
            self.assertFalse((self.tmp_dir / "stale_child.defense").exists())

            # 重新载入后，未授权全量导出被拒；允许部分发布时正常导出且通过回读核验；拟入下轮准确少 1 人（57 人）
            assert ctrl_new.reload_current_project(force=True)["ok"]
            assert ctrl_new.run_independent_audit()["ok"]
            pv_after = ctrl_new.preview_next_round_project()
            self.assertTrue(pv_after["ok"])
            self.assertEqual(len(pv_after["plan"]["participants"]), len(participants_before) - 1)

            r_full_blk = ctrl_new.export_college_materials(
                output_dir=self.tmp_dir / "full_blk_out",
                templates=["student8"],
                allow_partial_publish=False,
            )
            self.assertFalse(r_full_blk["ok"])
            self.assertEqual(r_full_blk["error_code"], "RESULT_PUBLISH_BLOCKED")

            part_out = self.tmp_dir / "partial_ok_out"
            r_part_ok = ctrl_new.export_college_materials(
                output_dir=part_out,
                templates=["student8"],
                allow_partial_publish=True,
            )
            self.assertTrue(r_part_ok["ok"], r_part_ok)
            self.assertEqual(len(list(part_out.glob("*.xlsx"))), 1)

            # 生产导出接口依然严禁外部传 result_records 绕过授权
            bypass_out = self.tmp_dir / "bypass_out"
            r_bypass = ctrl_new.export_college_materials(
                output_dir=bypass_out,
                templates=["student8"],
                result_records={},
            )
            self.assertFalse(r_bypass["ok"])
            self.assertEqual(r_bypass["error_code"], "CALLER_RESULT_RECORDS_FORBIDDEN")
            self.assertFalse(bypass_out.exists())

            # 换机恢复后可正常追加新版本继续编辑
            g1 = ctrl_new.get_state()["state"]["groups"][0]["id"]
            assert ctrl_new.update_group_staff(g1, secretary="新电脑继续编辑秘书")["ok"]
            assert ctrl_new.run_independent_audit()["ok"]
            r_new_rev = ctrl_new.save_revision(note="换机后首次续编")
            self.assertTrue(r_new_rev["ok"])
        finally:
            ctrl_new.cleanup()

    # ------------------------------------------------------------------
    # 验收 09：仅交规则白名单 JSON、严格校验与全新空项目创建
    # ------------------------------------------------------------------

    def test_09_rules_only_whitelist_zero_leak_strict_validation_and_new_project(self) -> None:
        files = self._copy_suite(self.tmp_dir / "work09")
        ctrl = Round8DesktopController(registry_path=self.tmp_dir / "reg09.json")
        try:
            pv = ctrl.preview_rules_only_export(files["A"], rev=2)
            self.assertTrue(pv["ok"], pv)
            self.assertIn("preview_text", pv)

            rules_json_path = self.tmp_dir / "college_rules_2027_r2.json"
            exp = ctrl.export_rules_only_file(rules_json_path, project_path=files["A"], rev=2)
            self.assertTrue(exp["ok"], exp)

            raw_text = rules_json_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            # 严格顶层与嵌套白名单字段校验
            self.assertEqual(set(parsed.keys()), ALLOWED_TOP_KEYS)
            self.assertEqual(set(parsed["rule_settings"].keys()), ALLOWED_RULE_SETTINGS_KEYS)
            for m in parsed["majors"]:
                self.assertEqual(set(m.keys()), ALLOWED_MAJOR_KEYS)

            # 零隐私/零路径/零哨兵/零标题泄漏校验
            snap_a = read_college_revision(files["A"], rev=2)["snapshot"]
            sample_student_names = [s["name"] for s in snap_a["input"]["students"][:20]]
            sample_student_ids = [s["id"] for s in snap_a["input"]["students"][:20]]
            sample_teacher_names = [
                t.name for t in read_college_revision(files["A"], rev=2)["college_config"].teachers[:15]
            ]
            for secret in (
                sample_student_names
                + sample_student_ids
                + sample_teacher_names
                + [
                    SENTINEL_RAW_OPINION,
                    SENTINEL_INTERNAL_NOTE,
                    SENTINEL_PUBLIC_NOTE,
                    SENTINEL_SECRETARY,
                    SENTINEL_ASSISTANT,
                    str(files["A"]),
                    snap_a["meta"]["title"],
                ]
            ):
                if secret:
                    self.assertNotIn(secret, raw_text)

            # 篡改校验：未知顶层字段、未知专业字段、不支持版本、悬空替代引用均须拒绝
            bad_unknown_top = self.tmp_dir / "bad_top.json"
            d1 = json.loads(raw_text)
            d1["extra_hidden"] = "leak"
            bad_unknown_top.write_text(json.dumps(d1), encoding="utf-8")
            r1 = validate_and_load_rules_bundle(bad_unknown_top)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "UNEXPECTED_RULES_FIELDS")

            bad_unknown_major = self.tmp_dir / "bad_major.json"
            d2 = json.loads(raw_text)
            d2["majors"][0]["secret_note"] = "x"
            bad_unknown_major.write_text(json.dumps(d2), encoding="utf-8")
            r2 = validate_and_load_rules_bundle(bad_unknown_major)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error_code"], "UNEXPECTED_RULES_FIELDS")

            bad_ver = self.tmp_dir / "bad_ver.json"
            d3 = json.loads(raw_text)
            d3["rules_bundle_schema_version"] = 99
            bad_ver.write_text(json.dumps(d3), encoding="utf-8")
            r3 = validate_and_load_rules_bundle(bad_ver)
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["error_code"], "UNSUPPORTED_RULES_VERSION")

            bad_ref = self.tmp_dir / "bad_ref.json"
            d4 = json.loads(raw_text)
            d4["majors"][0]["allowed_teacher_majors"].append("NON_EXISTENT_MAJOR")
            bad_ref.write_text(json.dumps(d4), encoding="utf-8")
            r4 = validate_and_load_rules_bundle(bad_ref)
            self.assertFalse(r4["ok"])
            self.assertEqual(r4["error_code"], "DANGLING_MAJOR_REFERENCE")

            # 正向：在干净目录从规则文件新建全新空项目，且拒绝覆盖既有项目
            new_from_rules = self.tmp_dir / "clean_pc" / "2028_from_rules.defense"
            new_from_rules.parent.mkdir(parents=True, exist_ok=True)
            cr = ctrl.create_project_from_rules_file(
                rules_json_path,
                new_from_rules,
                title="2028届规则新建项目",
                cohort=2028,
                stage="proposal",
                round_num=1,
                group_count=4,
                open_after_create=True,
            )
            self.assertTrue(cr["ok"], cr)
            st = cr["state"]
            self.assertEqual(len(st["students"]), 0)
            self.assertEqual(len(st["college"]["teachers"]), 0)
            self.assertEqual(len(st["college"]["majors"]), len(parsed["majors"]))
            self.assertEqual(len(st["groups"]), 4)
            self.assertFalse(read_result_flow_state(new_from_rules)["has_table"])

            # 不得覆盖既有项目
            cr_dup = ctrl.create_project_from_rules_file(
                rules_json_path,
                new_from_rules,
                title="不得覆盖",
                cohort=2028,
                stage="proposal",
            )
            self.assertFalse(cr_dup["ok"])
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 10 & 11：沿用上届创建新一届 4 组合零残留 + 动态专业增停不影响原届
    # ------------------------------------------------------------------

    def test_10_11_new_cohort_four_combinations_and_dynamic_major_isolation(self) -> None:
        files = self._copy_suite(self.tmp_dir / "work10")
        a_bytes_orig = files["A"].read_bytes()
        a_loaded_orig = read_college_revision(files["A"])
        a_major_ids_orig = [m.major_id for m in a_loaded_orig["college_config"].majors]

        ctrl = Round8DesktopController(registry_path=self.tmp_dir / "reg10.json")
        try:
            combos = [
                ("none", False, False),
                ("teachers_only", True, False),
                ("rooms_only", False, True),
                ("both", True, True),
            ]
            created_paths: dict[str, Path] = {}
            for tag, inc_t, inc_r in combos:
                pv = ctrl.preview_new_cohort_creation(
                    source_path=files["A"],
                    title=f"2028届第1次开题_{tag}",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                    include_teachers=inc_t,
                    include_rooms=inc_r,
                    group_count=5,
                )
                self.assertTrue(pv["ok"], pv)
                out_p = self.tmp_dir / "cohorts_2028" / f"D_{tag}.defense"
                out_p.parent.mkdir(parents=True, exist_ok=True)
                cr = ctrl.create_new_cohort_from_previous(
                    source_path=files["A"],
                    output_path=out_p,
                    title=f"2028届第1次开题_{tag}",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                    include_teachers=inc_t,
                    include_rooms=inc_r,
                    group_count=5,
                )
                self.assertTrue(cr["ok"], cr)
                created_paths[tag] = out_p

                loaded = read_college_revision(out_p)
                snap = loaded["snapshot"]
                cfg = loaded["college_config"]
                self.assertNotEqual(loaded["project_id"], a_loaded_orig["project_id"])
                self.assertEqual(loaded["rev"], 1)
                self.assertEqual(len(snap["input"]["students"]), 0)
                self.assertEqual(snap["input"].get("previous", {}), {})
                self.assertIsNone(snap.get("result"))
                self.assertFalse(read_result_flow_state(out_p)["has_table"])
                self.assertEqual(len(cfg.constraints), 0)
                self.assertEqual(cfg.history_link.source_project_id, "")
                self.assertEqual(cfg.history_link.source_label, "")

                # 全部组的秘书、助理、主专业指定必须清空
                for gext in cfg.group_ext.values():
                    self.assertEqual(gext.secretary, "")
                    self.assertEqual(gext.assistant, "")
                    self.assertIsNone(gext.preferred_main_major_id)

                # 零哨兵残留
                d_json = json.dumps(snap, ensure_ascii=False) + json.dumps(cfg.to_dict(), ensure_ascii=False)
                for s_mark in (
                    SENTINEL_RAW_OPINION,
                    SENTINEL_INTERNAL_NOTE,
                    SENTINEL_PUBLIC_NOTE,
                    SENTINEL_SECRETARY,
                    SENTINEL_ASSISTANT,
                ):
                    self.assertNotIn(s_mark, d_json)

                if inc_t:
                    self.assertGreater(len(cfg.teachers), 0)
                    # 所有带入教师必须为待确认/不参评（inactive），不得自动视作正式参评
                    self.assertTrue(all(t.status == "inactive" for t in cfg.teachers))
                else:
                    self.assertEqual(len(cfg.teachers), 0)

                if inc_r:
                    self.assertEqual(len(snap["input"]["groups"]), len(a_loaded_orig["snapshot"]["input"]["groups"]))
                else:
                    self.assertEqual(len(snap["input"]["groups"]), 5)

            # 验证 teachers_only 组合下，未重新确认正式参评教师前，自动排组必须失败并报 FORMAL_TEACHER_SHORTAGE
            assert ctrl.open_project_path(created_paths["teachers_only"], force=True)["ok"]
            tr = ctrl.start_auto_teacher_groups_trial()
            self.assertTrue(tr["ok"])
            import time as _t
            t_state = None
            for _ in range(100):
                poll = ctrl.get_trial_status(tr["trial_id"])
                t_state = poll.get("trial", {})
                if t_state.get("status") in ("ready", "failed", "cancelled"):
                    break
                _t.sleep(0.03)
            self.assertEqual(t_state.get("status"), "failed")
            self.assertTrue(any(i.get("code") == "FORMAL_TEACHER_SHORTAGE" for i in (t_state.get("issues") or [])))

            # 验证空草稿（none 组合）允许正常保存新版本而不伪造真实教师
            assert ctrl.open_project_path(created_paths["none"], force=True)["ok"]
            r_empty_save = ctrl.save_revision(note="新一届空草稿保存")
            self.assertTrue(r_empty_save["ok"], r_empty_save)

            # 11：在 D 中新增“财务会计教育”专业、停用未引用专业、被引用专业停用拦截、验证电商单向替代与原届隔离
            r_add = ctrl.upsert_major(
                {
                    "name": "财务会计教育",
                    "short_name": "财会",
                    "aliases": ["财务会计教育", "财会教育"],
                    "enabled": True,
                }
            )
            self.assertTrue(r_add["ok"], r_add)
            cwkj_id = next(
                m["major_id"]
                for m in ctrl.get_state()["state"]["college"]["majors"]
                if m["name"] == "财务会计教育"
            )

            # 停用未被任何学生/教师引用的新专业 -> 允许
            r_dis_unused = ctrl.toggle_major_enabled(cwkj_id, False)
            self.assertTrue(r_dis_unused["ok"], r_dis_unused)
            self.assertTrue(ctrl.toggle_major_enabled(cwkj_id, True)["ok"])

            # 为“财务会计教育”加一名教师后再停用 -> 必须被 MAJOR_IN_USE 明确阻断
            assert ctrl.upsert_teacher(
                {
                    "id": "T_CWKJ_01",
                    "name": "财会虚构教师",
                    "major_ids": [cwkj_id],
                    "title": "副教授",
                    "can_chair": True,
                    "status": "formal",
                }
            )["ok"]
            r_dis_used = ctrl.toggle_major_enabled(cwkj_id, False)
            self.assertFalse(r_dis_used["ok"])
            self.assertEqual(r_dis_used["error_code"], "MAJOR_IN_USE")

            assert ctrl.save_revision(note="D 新增财务会计教育")["ok"]

            # 原届 A 字节零变动且不含“财务会计教育”
            self.assertEqual(files["A"].read_bytes(), a_bytes_orig)
            a_after = read_college_revision(files["A"])
            self.assertEqual([m.major_id for m in a_after["college_config"].majors], a_major_ids_orig)

            # 再以含完整 6 专业初始目录的 C 沿用创建新一届，核对电子商务 -> 商务经济学单向替代方向（商经不可反向用电商）
            d_6m = self.tmp_dir / "cohorts_2028" / "D_from_C_6majors.defense"
            cr_6m = ctrl.create_new_cohort_from_previous(
                source_path=files["C"],
                output_path=d_6m,
                title="2028届6专业单向替代验证",
                cohort=2028,
                stage="proposal",
                round_num=1,
                include_teachers=False,
                include_rooms=False,
                open_after_create=True,
                force=True,
            )
            self.assertTrue(cr_6m["ok"], cr_6m)
            majors_map = {m["major_id"]: m for m in cr_6m["state"]["college"]["majors"]}
            ecom = next(m for m in majors_map.values() if "电子" in m["name"])
            bize = next(m for m in majors_map.values() if "商务" in m["name"])
            self.assertIn(bize["major_id"], ecom["allowed_teacher_majors"])
            self.assertNotIn(ecom["major_id"], bize["allowed_teacher_majors"])
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 12 & 13：损坏/篡改/越界验包拦截 + 中断/并发变更/跨平台原子锁兜底保护
    # ------------------------------------------------------------------

    def test_12_13_tampered_bundles_interrupts_concurrency_and_atomic_lock(self) -> None:
        files = self._copy_suite(self.tmp_dir / "work12")
        bundle_ok = self.tmp_dir / "good_bundle"
        exp = export_handover_bundle([files["A"], files["B"]], bundle_ok, confirm_unencrypted_privacy=True)
        self.assertTrue(exp["ok"], exp)

        # 12a：缺文件
        b_missing = self.tmp_dir / "bad_missing"
        shutil.copytree(bundle_ok, b_missing)
        first_file = next((b_missing / "projects").glob("*.defense"))
        first_file.unlink()
        v_miss = verify_handover_bundle(b_missing)
        self.assertFalse(v_miss["ok"])
        self.assertTrue(any(e["code"] == "PROJECT_FILE_MISSING" for e in v_miss["issues"]))

        # 12b：改坏字节（SHA-256 不一致）
        b_corrupt = self.tmp_dir / "bad_corrupt"
        shutil.copytree(bundle_ok, b_corrupt)
        target_f = next((b_corrupt / "projects").glob("*.defense"))
        data = bytearray(target_f.read_bytes())
        data[-1] ^= 0xFF
        target_f.write_bytes(bytes(data))
        v_cor = verify_handover_bundle(b_corrupt)
        self.assertFalse(v_cor["ok"])
        self.assertTrue(any(e["code"] == "SHA256_MISMATCH" for e in v_cor["issues"]))

        # 12c：相对路径越界（..）与绝对路径注入
        for label, bad_rel in (("dotdot", "../evil.defense"), ("abs", "/tmp/evil.defense")):
            b_trav = self.tmp_dir / f"bad_{label}"
            shutil.copytree(bundle_ok, b_trav)
            mf_p = b_trav / "manifest.json"
            mf = json.loads(mf_p.read_text(encoding="utf-8"))
            mf["projects"][0]["relative_path"] = bad_rel
            mf_p.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
            v_t = verify_handover_bundle(b_trav)
            self.assertFalse(v_t["ok"])
            self.assertTrue(any(e["code"] == "INVALID_RELATIVE_PATH" for e in v_t["issues"]))

        # 12d：未知格式版本
        b_ver = self.tmp_dir / "bad_ver"
        shutil.copytree(bundle_ok, b_ver)
        mf_p = b_ver / "manifest.json"
        mf = json.loads(mf_p.read_text(encoding="utf-8"))
        mf["bundle_schema_version"] = 999
        mf_p.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
        v_ver = verify_handover_bundle(b_ver)
        self.assertFalse(v_ver["ok"])
        self.assertTrue(any(e["code"] == "UNSUPPORTED_BUNDLE_VERSION" for e in v_ver["issues"]))

        # 12e：恢复损坏包不得产生部分目标文件，也不得污染本机索引
        reg_clean = ArchiveProjectRegistry(registry_path=self.tmp_dir / "clean_reg.json")
        work_fail = self.tmp_dir / "work_fail_restore"
        r_bad_rst = restore_handover_bundle(b_corrupt, work_fail, registry=reg_clean)
        self.assertFalse(r_bad_rst["ok"])
        self.assertEqual(reg_clean.list_projects()["total"], 0)
        self.assertFalse(work_fail.exists() and any(work_fail.iterdir()))

        # 13a：目标目录已存在 -> 拦截且不动已有目录
        existing_dir = self.tmp_dir / "existing_target"
        existing_dir.mkdir(parents=True, exist_ok=True)
        marker = existing_dir / "keep_me.txt"
        marker.write_text("KEEP", encoding="utf-8")
        r_exist = export_handover_bundle([files["A"]], existing_dir, confirm_unencrypted_privacy=True)
        self.assertFalse(r_exist["ok"])
        self.assertEqual(r_exist["error_code"], "TARGET_DIR_NOT_EMPTY")
        self.assertEqual(marker.read_text(encoding="utf-8"), "KEEP")

        # 13b：导出中途模拟磁盘空间不足 / 中断 -> 不留半成品目录，换新路径可成功
        abort_target = self.tmp_dir / "aborted_bundle"

        def _fail_midway(_idx: int, _p: Path) -> None:
            raise OSError("No space left on device (simulated)")

        r_abort = export_handover_bundle(
            [files["A"], files["B"]],
            abort_target,
            confirm_unencrypted_privacy=True,
            _per_project_hook=_fail_midway,
        )
        self.assertFalse(r_abort["ok"])
        self.assertFalse(abort_target.exists())
        # 确认同级临时 staging 目录也被彻底清理
        leftover_staging = [p for p in abort_target.parent.iterdir() if p.name.startswith(".handover_stage_")]
        self.assertEqual(leftover_staging, [])

        # 13c：发布前源项目被另一窗口推进了版本/结果批次 -> 立即中止交接、不留半成品
        race_target = self.tmp_dir / "race_bundle"

        def _mutate_source_mid_export() -> None:
            c2 = Round8DesktopController(registry_path=self.tmp_dir / "race_reg.json")
            try:
                assert c2.open_project_path(files["A"], force=True)["ok"]
                assert c2.run_independent_audit()["ok"]
                g1 = c2.get_state()["state"]["groups"][0]["id"]
                assert c2.update_group_staff(g1, secretary="中途并发改写")["ok"]
                assert c2.run_independent_audit()["ok"]
                assert c2.save_revision(note="并发推进版本")["ok"]
            finally:
                c2.cleanup()

        r_race = export_handover_bundle(
            [files["A"], files["B"]],
            race_target,
            confirm_unencrypted_privacy=True,
            _before_publish_hook=_mutate_source_mid_export,
        )
        self.assertFalse(r_race["ok"])
        self.assertEqual(r_race["error_code"], "SOURCE_CHANGED_DURING_HANDOVER")
        self.assertFalse(race_target.exists())

        # 重试导出到新目录 -> 顺利通过
        retry_target = self.tmp_dir / "retry_ok_bundle"
        r_retry = export_handover_bundle([files["A"], files["B"]], retry_target, confirm_unencrypted_privacy=True)
        self.assertTrue(r_retry["ok"], r_retry)

        # 13d：跨平台原子文件锁兜底实测（force_atomic_fallback=True）验证真正互斥与自动释放
        lock_probe = self.tmp_dir / "lock_probe.defense"
        lock_probe.write_bytes(b"placeholder")
        with project_cross_process_lock(lock_probe, timeout_sec=1.0, force_atomic_fallback=True):
            # 在另一个独立子进程中以同样原子锁兜底尝试在短超时内争抢，必须超时报错（证明真实跨进程互斥）
            probe_code = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from desktop_app_11_header.baseline import activate_patched_baseline
activate_patched_baseline()
from project_store.errors import VersionConflictError
from desktop_app_11_header.results_flow.storage import project_cross_process_lock
try:
    with project_cross_process_lock({str(lock_probe)!r}, timeout_sec=0.35, force_atomic_fallback=True):
        print('ACQUIRED_UNEXPECTEDLY')
        sys.exit(1)
except VersionConflictError:
    print('BLOCKED_AS_EXPECTED')
    sys.exit(0)
"""
            proc = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("BLOCKED_AS_EXPECTED", proc.stdout)
        # 释放后应立即可获取
        with project_cross_process_lock(lock_probe, timeout_sec=1.0, force_atomic_fallback=True):
            pass

    # ------------------------------------------------------------------
    # 验收 14：含不合规旧历史项目交接保留记录、显式标记且恢复/导出仍受阻断
    # ------------------------------------------------------------------

    def test_14_invalid_history_preserved_marked_and_still_blocked_after_restore(self) -> None:
        # 构造含 1 个不合规历史版的虚构项目：复制 58 人 3 组合规项目，在测试夹具内模拟旧版本遗留的
        # max_size_diff=0 记录（58 不能被 3 整除，SQLite 结构与 SHA-256 校验和保持合法）
        src_p = self.tmp_dir / "invalid_hist_src.defense"
        shutil.copyfile(DEMO_58, src_p)
        conn = sqlite3.connect(str(src_p))
        try:
            conn.execute("DROP TRIGGER IF EXISTS trg_college_ext_no_update")
            r_row = conn.execute(
                "SELECT MAX(rev) FROM revisions WHERE has_result = 1"
            ).fetchone()
            assert r_row is not None and r_row[0] is not None
            bad_rev = int(r_row[0])
            row = conn.execute(
                "SELECT payload_json FROM college_ext_revisions WHERE rev = ?",
                (bad_rev,),
            ).fetchone()
            assert row is not None
            ext_d = json.loads(row[0])
            ext_d["rule_settings"]["max_size_diff"] = 0
            new_json = json.dumps(ext_d, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            new_sha = compute_sha256(new_json)
            conn.execute(
                "UPDATE college_ext_revisions SET payload_json = ?, payload_sha256 = ? WHERE rev = ?",
                (new_json, new_sha, bad_rev),
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_college_ext_no_update
                BEFORE UPDATE ON college_ext_revisions
                BEGIN
                    SELECT RAISE(ABORT, 'college_ext_revisions table is append-only');
                END;
                """
            )
            conn.commit()
        finally:
            conn.close()

        # 验证该文件可被完整交接保留原记录，且在 manifest 中明确标出 has_invalid_history + invalid_history_revs
        bundle_inv = self.tmp_dir / "bundle_invalid_hist"
        exp = export_handover_bundle([src_p], bundle_inv, confirm_unencrypted_privacy=True)
        self.assertTrue(exp["ok"], exp)
        self.assertEqual(exp["manifest"]["projects"][0]["has_invalid_history"], True)
        self.assertIn(bad_rev, exp["manifest"]["projects"][0]["invalid_history_revs"])

        # 换机恢复后，依然无法把不合规旧版恢复为正常版本，也无法直接绕过校验导出
        rst_dir = self.tmp_dir / "rst_invalid_hist"
        reg = ArchiveProjectRegistry(registry_path=self.tmp_dir / "reg14.json")
        rst = restore_handover_bundle(bundle_inv, rst_dir, registry=reg)
        self.assertTrue(rst["ok"], rst)
        restored_p = Path(rst["restored_paths"][0])

        ctrl = Round8DesktopController(registry_path=self.tmp_dir / "reg14.json")
        try:
            assert ctrl.open_project_path(restored_p, force=True)["ok"]
            r_rst_bad = ctrl.restore_revision(bad_rev)
            self.assertFalse(r_rst_bad["ok"])
            r_aud = ctrl.run_independent_audit()
            self.assertFalse(r_aud["ok"])
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # 验收 15（macOS 同机模拟）+ 验收 16（含 3 来源旧版恢复与扫描排除备份目录）
    # ------------------------------------------------------------------

    def test_15_16_chinese_space_long_paths_and_three_source_restore_backup_roundtrip(self) -> None:
        # 15：带中文、空格、多级较长路径（macOS 同机模拟）
        deep_dir = (
            self.tmp_dir
            / "2027届 经管学院 历届交接测试"
            / "归档 工作目录 含空格与中文"
            / "子目录 第一批 虚构样例"
        )
        files = self._copy_suite(deep_dir)

        # 同时使用 3 来源样例（DEMO_58）验证“恢复 3 来源旧版 + 完整交接 + 换机恢复后仍保留全部 3 来源”
        p58 = deep_dir / "2027届 58人 三来源样例.defense"
        shutil.copyfile(DEMO_58, p58)
        ctrl58 = Round8DesktopController(registry_path=self.tmp_dir / "reg58.json")
        try:
            assert ctrl58.open_project_path(p58, force=True)["ok"]
            rf_orig = read_result_flow_state(p58).get("state")
            self.assertIsNotNone(rf_orig)
            self.assertGreaterEqual(len(rf_orig.sources), 3)
            orig_source_ids = sorted(s.source_id for s in rf_orig.sources)
            # 恢复当前最新版本一次以验证单事务恢复+保留 3 来源
            cur_rev = ctrl58.get_state()["state"]["base_rev"]
            assert ctrl58.restore_revision(cur_rev)["ok"]
        finally:
            ctrl58.cleanup()

        bundle_long = (
            self.tmp_dir
            / "U盘 交接目录 含空格"
            / "2027届 毕业论文答辩 完整交接包 2027-06"
        )
        exp = export_handover_bundle(
            [files["A"], files["B"], p58],
            bundle_long,
            confirm_unencrypted_privacy=True,
        )
        self.assertTrue(exp["ok"], exp)

        # 验证文件夹扫描不会把备份/交接包目录误当成待登记的活跃工作目录
        scan_parent = scan_directory_for_defense_files(bundle_long.parent, recursive=True)
        self.assertTrue(scan_parent["ok"])
        self.assertEqual(scan_parent["count"], 0)
        scan_direct = scan_directory_for_defense_files(bundle_long, recursive=False)
        self.assertFalse(scan_direct["ok"])
        self.assertEqual(scan_direct["error_code"], "BACKUP_BUNDLE_DIR_EXCLUDED")

        # 换机恢复到另一带中文和空格的较长工作目录
        new_long_work = (
            self.tmp_dir
            / "新电脑 桌面文档 模拟"
            / "2027届 答辩管理 恢复目录"
        )
        reg_long = ArchiveProjectRegistry(registry_path=self.tmp_dir / "reg_long.json")
        rst = restore_handover_bundle(bundle_long, new_long_work, registry=reg_long)
        self.assertTrue(rst["ok"], rst)
        self.assertEqual(rst["restored_count"], 3)

        # 核对恢复后的 58 人项目仍完整保留全部 3 个结果来源
        p58_pid = read_college_revision(p58)["project_id"]
        p58_restored = next(
            Path(item["path"])
            for item in rst["registered_entries"]
            if item["project_id"] == p58_pid
        )
        rf_after = read_result_flow_state(p58_restored).get("state")
        self.assertIsNotNone(rf_after)
        self.assertEqual(sorted(s.source_id for s in rf_after.sources), orig_source_ids)


if __name__ == "__main__":
    unittest.main()
