"""第十一轮复验补修（ROUND-11-REVIEW-FIX）交付包生成脚本（0.10.4-internal.1）。

生成两大独立交付目录（严格分离，严禁将源码混入老师目录）：
1. deliverables/round11_candidate_0.10.4-internal.1/老师离线资料-macos-arm64/
   - 程序/答辩助手-0.10.4-internal.1-arm64.zip（核对 SHA-256）
   - 空白模板/：3 份纯原生 .xlsx（教师模板严格统一为 6 列：教师编号|教师姓名|所属专业|职称|可任组长|参评状态）
   - 虚构练习/：12 人/58 人项目、名单、误选教师表、意见表 A/B、仅规则 JSON 与核对单
   - 许可/第三方许可.txt
   - 逐项用最终落地空白模板副本填入虚构数据（含正式/预备/不参评/组长资格/多专业）实测导入、保存、重开及预备教师隔离！
2. deliverables/round11_candidate_0.10.4-internal.1/维护者交接资料/
   - 源码快照/（真正完整可离线重建与回归的干净源码副本，零原始仓库回指）
   - 源码快照清单.json（逐文件相对路径 + 字节数 + SHA-256）
   - 维护者交接手册.md
   - 离线源码重建与回归脚本.py（仅读取同级 源码快照/，真重建 0.10.4-internal.1/2 并运行全量测试，严格零跳过！）
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

import openpyxl

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop_app_11_header.college_rules.fixtures import build_scenario_58_3_mixed
from desktop_app_11_header.college_rules.solver import solve_college_joint
from desktop_app_11_header.college_rules.storage import create_college_project
from desktop_app_11_header.round10_controller import Round10DesktopController

BUILD_ID = "0.10.4-internal.1"
BUILD_ID_V2 = "0.10.4-internal.2"
EXPECTED_MAC_ZIP_SHA256 = "d08ae7358fab742bfa5cfa4ee1a904e96b2208e9c8d3b674bea8dae037b45fd0"
MAC_ZIP_SRC = REPO_ROOT / "packaging" / "round11_header" / "dist" / "macos" / f"答辩助手-{BUILD_ID}-arm64.zip"
MANUAL12_SRC = REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense"
LICENSES_SRC = REPO_ROOT / "packaging" / "round11_header" / "THIRD_PARTY_LICENSES.md"

DELIV_ROOT = REPO_ROOT / "deliverables" / f"round11_candidate_{BUILD_ID}"
TEACHER_MAC_DIR = DELIV_ROOT / "老师离线资料-macos-arm64"
MAINT_DIR = DELIV_ROOT / "维护者交接资料"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_plain_xlsx(path: Path, sheet_title: str, rows: list[list[Any]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_title
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.value = "" if val is None else str(val)
            cell.data_type = "s"
            cell.number_format = "@"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()


class _SavePathDialog:
    def __init__(self, path: Path) -> None:
        self._path = path

    def choose_save_defense(self, default_name: str) -> str:
        return str(self._path)

    def choose_save_defense_path(self, default_name: str) -> str:
        return str(self._path)


def generate_teacher_pack() -> dict[str, Any]:
    for sub in ("程序", "使用说明", "虚构练习", "空白模板", "许可"):
        (TEACHER_MAC_DIR / sub).mkdir(parents=True, exist_ok=True)

    # 1. 复制新版主验收包并核对 SHA-256
    assert MAC_ZIP_SRC.is_file(), f"缺少主验收包：{MAC_ZIP_SRC}"
    src_sha = _sha256_file(MAC_ZIP_SRC)
    assert src_sha == EXPECTED_MAC_ZIP_SHA256, f"主验收包摘要不匹配：{src_sha} != {EXPECTED_MAC_ZIP_SHA256}"
    dst_zip = TEACHER_MAC_DIR / "程序" / MAC_ZIP_SRC.name
    shutil.copy2(MAC_ZIP_SRC, dst_zip)
    assert _sha256_file(dst_zip) == EXPECTED_MAC_ZIP_SHA256

    # 2. 许可/第三方许可.txt
    lic_txt = (
        "答辩助手（本地内部测试候选包）第三方软件许可说明\n"
        f"对应构建编号：{BUILD_ID}\n"
        "适用平台：macOS Apple Silicon (arm64)\n"
        "============================================================\n\n"
        + LICENSES_SRC.read_text(encoding="utf-8")
    )
    (TEACHER_MAC_DIR / "许可" / "第三方许可.txt").write_text(lic_txt, encoding="utf-8")

    # 3. 生成 3 份纯净原生空白 Excel 输入模板（教师模板严格统一为 6 列！）
    tpl_dir = TEACHER_MAC_DIR / "空白模板"
    tpl_students = tpl_dir / "空白模板-学生名单导入.xlsx"
    tpl_teachers = tpl_dir / "空白模板-教师名单与资格导入.xlsx"
    tpl_results = tpl_dir / "空白模板-答辩结果与修改意见导入.xlsx"

    _write_plain_xlsx(tpl_students, "学生名单", [["序号", "学号", "姓名", "班级", "专业", "指导老师"]])
    _write_plain_xlsx(tpl_teachers, "教师名单", [["教师编号", "教师姓名", "所属专业", "职称", "可任组长", "参评状态"]])
    _write_plain_xlsx(tpl_results, "答辩结果", [["学号", "姓名", "结果", "修改意见"]])

    # 4. 生成虚构练习项目与 Excel/JSON 练习样本
    prac_dir = TEACHER_MAC_DIR / "虚构练习"
    p_12 = prac_dir / "虚构练习-12人手动调组项目.defense"
    shutil.copy2(MANUAL12_SRC, p_12)

    p_58 = prac_dir / "虚构练习-58人混合专业项目.defense"
    snap58, cfg58 = build_scenario_58_3_mixed()
    snap58["meta"]["title"] = "2027届第1次开题答辩（虚构练习58人）"
    sol58 = solve_college_joint(
        cfg58, snap58["input"]["groups"], snap58["input"]["students"], keep_existing_teachers=False, time_limit_sec=8.0
    )
    assert sol58["status"] == "ok", sol58
    cfg58.group_ext = sol58["group_ext"]
    snap58["input"]["groups"] = sol58["groups"]
    snap58["result"] = {"status": "ok", "assignments": sol58["assignments"], "issues": [], "moved": []}
    if p_58.exists():
        p_58.unlink()
    create_college_project(p_58, snap58, cfg58, note="虚构练习初始已校验分组版")

    maj_name = {m.major_id: m.name for m in cfg58.majors}
    t_name = {t.id: t.name for t in cfg58.teachers}

    stu_rows: list[list[Any]] = [["序号", "学号", "姓名", "班级", "专业", "指导老师"]]
    for idx, s in enumerate(snap58["input"]["students"], start=1):
        sid = str(s["id"])
        se = cfg58.student_ext[sid]
        stu_rows.append([idx, sid, s["name"], se.class_name, maj_name[se.major_id], t_name.get(s["advisor"], s["advisor"])])
    xlsx_students = prac_dir / "虚构练习-58人学生名单.xlsx"
    _write_plain_xlsx(xlsx_students, "学生名单", stu_rows)

    teacher_rows: list[list[Any]] = [["教师姓名", "答辩组别", "担任角色", "答辩教室", "答辩秘书", "答辩助理", "本组人数"]]
    for g in snap58["input"]["groups"]:
        gid = g["id"]
        ge = cfg58.group_ext[gid]
        cnt = sum(1 for v in sol58["assignments"].values() if v == gid)
        for role, tid in [("答辩组长", ge.chair_id), ("答辩组成员", ge.member_ids[0]), ("答辩组成员", ge.member_ids[1])]:
            teacher_rows.append([t_name.get(tid, tid), gid, role, g["room"], "", "", f"{cnt}人"])
    xlsx_wrong_teacher = prac_dir / "虚构练习-误选演练用教师分组表.xlsx"
    _write_plain_xlsx(xlsx_wrong_teacher, "教师分组", teacher_rows)

    res_a_rows: list[list[Any]] = [["学号", "姓名", "结果", "修改意见"]]
    res_b_rows: list[list[Any]] = [["学号", "姓名", "结果", "修改意见"]]
    diff_ids: list[str] = []
    blank_sid = ""
    note_diff_sid = ""
    for idx, s in enumerate(snap58["input"]["students"]):
        sid = str(s["id"])
        nm = str(s["name"])
        if idx < 8:
            diff_ids.append(sid)
            res_a_rows.append([sid, nm, "修改后通过", "请补充文献对比"])
            res_b_rows.append([sid, nm, "不通过", "需大改后参加二次答辩"])
        elif idx == 8:
            blank_sid = sid
            res_a_rows.append([sid, nm, "", "待补充意见"])
            res_b_rows.append([sid, nm, "", "待补充意见"])
        elif idx == 9:
            note_diff_sid = sid
            res_a_rows.append([sid, nm, "通过", "格式规范"])
            res_b_rows.append([sid, nm, "通过", "请核对图3编号"])
        else:
            res_a_rows.append([sid, nm, "通过", "同意进入下一阶段"])
            res_b_rows.append([sid, nm, "通过", "同意进入下一阶段"])
    xlsx_op_a = prac_dir / "虚构练习-答辩意见表A.xlsx"
    xlsx_op_b = prac_dir / "虚构练习-答辩意见表B.xlsx"
    _write_plain_xlsx(xlsx_op_a, "答辩意见A", res_a_rows)
    _write_plain_xlsx(xlsx_op_b, "答辩意见B", res_b_rows)

    rules_practice = prac_dir / "虚构练习-学院专业与分组规则.json"

    # 5. 对最终交付的 3 份空白模板 + 练习样本全部进行真实复制填表 -> 导入 -> 保存 -> 重开核验
    verify_log: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="r11fix_tpl_verify_") as tmp:
        tmp_p = Path(tmp)
        reg_p = tmp_p / "reg.json"
        blank_proj_p = tmp_p / "tpl_roundtrip.defense"
        ctrl = Round10DesktopController(dialog_provider=_SavePathDialog(blank_proj_p), registry_path=reg_p)
        try:
            # 5a. 仅规则导出（零个人资料）
            if rules_practice.exists():
                rules_practice.unlink()
            r_ro = ctrl.export_rules_only_file(rules_practice, project_path=p_58)
            assert r_ro["ok"], r_ro
            assert snap58["input"]["students"][0]["name"] not in rules_practice.read_text(encoding="utf-8")
            verify_log["rules_only_export"] = "ok"

            # 5b. 58 人项目：学生导入预览、误选教师表拦截、意见 A/B 差异精确校验
            p58_copy = tmp_p / "p58_copy.defense"
            shutil.copy2(p_58, p58_copy)
            assert ctrl.open_project_path(p58_copy, force=True)["ok"]
            pv_stu = ctrl.preview_excel_import(str(xlsx_students))
            assert pv_stu["ok"] and len(pv_stu["parsed"]["students"]) == 58
            pv_bad = ctrl.preview_excel_import(str(xlsx_wrong_teacher))
            if pv_bad.get("ok"):
                ap_bad = ctrl.apply_import_preview(pv_bad["preview_id"], mode="replace_students")
                assert not ap_bad["ok"]
            assert len(ctrl.get_state()["state"]["students"]) == 58

            pv_ra = ctrl.preview_result_excel_import(
                str(xlsx_op_a), source_label="虚构意见A", source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=1
            )
            assert pv_ra["ok"]
            ap_ra = ctrl.apply_result_import_preview(pv_ra["preview_id"])
            assert ap_ra["ok"]
            pv_rb = ctrl.preview_result_excel_import(
                str(xlsx_op_b), source_label="虚构意见B", source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=1
            )
            assert pv_rb["ok"]
            ap_rb = ctrl.apply_result_import_preview(pv_rb["preview_id"])
            assert ap_rb["ok"]
            diff_ab = ctrl.compare_result_sources(ap_ra["source_id"], ap_rb["source_id"])
            assert diff_ab["ok"] and len(diff_ab["result_diff"]) == 8
            assert blank_sid in diff_ab["blank_a"] and blank_sid in diff_ab["blank_b"]
            assert note_diff_sid in diff_ab["note_diff"] and note_diff_sid not in diff_ab["result_diff"]
            verify_log["opinions_diff_58"] = {"conclusion_diff": 8, "blank": blank_sid, "note_only": note_diff_sid}

            # 5c. 实测 3 份最终交付的空白模板（复制副本 -> 填入虚构数据 -> 真实入口导入 -> 保存 -> 重开核对）
            # 模板 1：空白模板-教师名单与资格导入.xlsx（6 列：正式 / 预备 / 不参评 / 组长资格 / 多专业）
            t_filled = tmp_p / "filled_teachers_6col.xlsx"
            wb_t = openpyxl.load_workbook(tpl_teachers)
            ws_t = wb_t.active
            t_headers = [ws_t.cell(1, c).value for c in range(1, ws_t.max_column + 1)]
            assert t_headers == ["教师编号", "教师姓名", "所属专业", "职称", "可任组长", "参评状态"], t_headers
            ws_t.append(["T601", "虚构正式组长", "经济与金融/商务经济学", "教授", "是", "正式"])
            ws_t.append(["T602", "虚构正式甲", "经济与金融", "副教授", "否", "正式"])
            ws_t.append(["T603", "虚构正式乙", "商务经济学", "讲师", "否", "正式"])
            ws_t.append(["T691", "虚构预备丙", "经济与金融", "副教授", "是", "预备"])
            ws_t.append(["T699", "虚构不参评丁", "税收学", "讲师", "否", "不参评"])
            wb_t.save(t_filled)
            wb_t.close()

            wb_t2 = openpyxl.load_workbook(t_filled, data_only=True)
            ws_t2 = wb_t2.active
            pasted_teachers = "\n".join(
                "\t".join("" if ws_t2.cell(r, c).value is None else str(ws_t2.cell(r, c).value) for c in range(1, ws_t2.max_column + 1))
                for r in range(1, ws_t2.max_row + 1)
            )
            wb_t2.close()

            assert ctrl.create_blank_college_project(
                title="空白模板全流程实测",
                cohort=2028,
                stage="proposal",
                round_num=1,
                groups=[{"id": "G01", "room": "X301", "capacity": 20, "teachers": []}],
                max_size_diff=1,
                force=True,
                discard_result_draft=True,
            )["ok"]
            r_ti = ctrl.import_teachers_paste(pasted_teachers, replace_existing=False)
            assert r_ti["ok"] and r_ti["imported_count"] == 5, r_ti

            # 模板 2：空白模板-学生名单导入.xlsx
            stu_filled = tmp_p / "filled_students.xlsx"
            wb_f = openpyxl.load_workbook(tpl_students)
            ws_f = wb_f.active
            ws_f.append(["1", "009901", "虚构模板生甲", "2024经金1班", "经济与金融", "虚构不参评丁"])
            ws_f.append(["2", "009902", "虚构模板生乙", "2024经金1班", "经济与金融", "虚构不参评丁"])
            wb_f.save(stu_filled)
            wb_f.close()
            pv_tpl_s = ctrl.preview_excel_import(str(stu_filled))
            assert pv_tpl_s["ok"] and len(pv_tpl_s["parsed"]["students"]) == 2, pv_tpl_s
            ap_tpl_s = ctrl.apply_import_preview(pv_tpl_s["preview_id"], mode="replace_students")
            assert ap_tpl_s["ok"], ap_tpl_s

            # 执行自动排组并独立检查通过后再保存（同步核验预备教师 T691 与不参评 T699 绝不被排入答辩组）
            tr = ctrl.start_joint_solve_trial(keep_existing_teachers=False, time_limit_sec=6.0)
            assert tr["ok"], tr
            import time as _time
            t0 = _time.monotonic()
            while _time.monotonic() - t0 < 10.0:
                pol = ctrl.get_trial_status(tr["trial_id"])
                if pol.get("trial", {}).get("status") in ("ready", "done", "failed", "error"):
                    break
                _time.sleep(0.05)
            assert pol["trial"]["status"] == "ready", pol
            r_ap = ctrl.apply_trial(tr["trial_id"])
            assert r_ap["ok"], r_ap
            assert ctrl.run_independent_audit()["ok"]
            assigned_tids = {t for g in ctrl.get_state()["state"]["groups"] for t in g["teachers"]}
            assert "T691" not in assigned_tids and "T699" not in assigned_tids, assigned_tids

            # 保存、关闭、重开核验教师身份与学生前导零全部持久化
            assert ctrl.save_revision(note="模板实测落盘")["ok"]
            assert ctrl.close_project(force=True)["ok"]
            assert ctrl.open_project_path(blank_proj_p, force=True)["ok"]
            t_reopen = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
            assert t_reopen["T601"]["status"] == "formal" and t_reopen["T601"]["can_chair"] is True
            assert len(t_reopen["T601"]["major_ids"]) == 2
            assert t_reopen["T691"]["status"] == "reserve"
            assert t_reopen["T699"]["status"] == "inactive"
            assert [s["id"] for s in ctrl.get_state()["state"]["students"]] == ["009901", "009902"]

            # 模板 3：空白模板-答辩结果与修改意见导入.xlsx
            res_filled = tmp_p / "filled_results.xlsx"
            wb_r = openpyxl.load_workbook(tpl_results)
            ws_r = wb_r.active
            ws_r.append(["009901", "虚构模板生甲", "修改后通过", "空白模板导入实测"])
            wb_r.save(res_filled)
            wb_r.close()
            pv_tpl_r = ctrl.preview_result_excel_import(
                str(res_filled), source_label="模板试导", source_purpose="raw_opinion", cohort=2028, stage="proposal", round_num=1
            )
            assert pv_tpl_r["ok"] and ctrl.apply_result_import_preview(pv_tpl_r["preview_id"])["ok"], pv_tpl_r

            # 5d. 12 人手动调组核对
            p12_copy = tmp_p / "p12_copy.defense"
            shutil.copy2(p_12, p12_copy)
            assert ctrl.open_project_path(p12_copy, force=True, discard_result_draft=True)["ok"]
            pv_005 = ctrl.preview_manual_move("005", "G01")
            assert pv_005["ok"] and pv_005["preview"]["status"] != "ok"
            pv_swap = ctrl.preview_manual_swap("003", "007")
            assert pv_swap["ok"] and pv_swap["preview"]["status"] == "ok"

            verify_log["all_3_blank_templates_roundtrip_verified"] = {
                "teachers_6col_headers": t_headers,
                "teachers_imported": 5,
                "reserve_isolated": True,
                "students_imported_leading_zero": ["009901", "009902"],
                "results_imported": 1,
            }
        finally:
            ctrl.cleanup()

    # 6. 虚构练习-预期结果核对单.txt
    g_sizes = {g["id"]: sum(1 for v in sol58["assignments"].values() if v == g["id"]) for g in snap58["input"]["groups"]}
    checklist_txt = (
        "答辩助手｜虚构练习预期结果核对单\n"
        f"对应软件构建编号：{BUILD_ID}\n"
        "声明：以下全部学号、姓名、教师与成绩意见均为纯虚构练习数据，切勿用于真实答辩。\n"
        "====================================================================\n\n"
        "一、练习项目 1：虚构练习-12人手动调组项目.defense\n"
        "- 基本信息：3 个答辩组（G01、G02、G03），共 12 名虚构学生，每组 4 人（人数极差 0 / 上限 2）。\n"
        "- 禁止调组核对：尝试将学号 005 移入 G01，软件应拦截并提示“指导教师回避冲突”，原分组保持不变。\n"
        "- 允许互换核对：将学号 003 与学号 007 互换组别，预览应显示“允许调整”且净变动 2 人；确认后保存并关闭重开，两人新组别保持一致，撤销/重做可完整还原。\n\n"
        "二、练习项目 2：虚构练习-58人混合专业项目.defense\n"
        f"- 基本信息：2027 届第 1 次开题答辩，共 58 名学生，3 个答辩组，各组人数：{g_sizes}（20/19/19，人数极差 1）。\n"
        "- 正确导入核对：在“学生名单 → 导入 Excel”选择《虚构练习-58人学生名单.xlsx》，应准确识别 58 名学生且保留学号前导零。\n"
        "- 误选拦截核对：在“学生名单 → 导入 Excel”故意选择《虚构练习-误选演练用教师分组表.xlsx》，软件必须拦截或拒绝清空原 58 名学生。\n"
        "- 教师 6 列模板粘贴核对：复制《空白模板-教师名单与资格导入.xlsx》填好的 6 列内容（教师编号 | 教师姓名 | 所属专业 | 职称 | 可任组长 | 参评状态：正式/预备/不参评），\n"
        "  在“教师与教室 → 教师名单 → 粘贴批量录入”粘贴导入；若误贴旧版 7 列（正式参评/预备教师分列）表格，软件应直接拦截报错，绝不将预备教师误判为正式或不参评。\n"
        "- 意见差异核对：在“答辩结果 → 收集结果”先后导入《虚构练习-答辩意见表A.xlsx》与《虚构练习-答辩意见表B.xlsx》：\n"
        f"  1) 结论存在差异的学生共 8 人：{', '.join(diff_ids)}；\n"
        f"  2) 结论空白待补的学生共 1 人：{blank_sid}（系统绝不自动判为通过或不通过）；\n"
        f"  3) 结论一致但修改意见不同的学生共 1 人：{note_diff_sid}。\n"
        "- 公开授权与二答核对：确认结果后，未勾选“允许公开”的学生不得出现在已获准结果查询表中；指定 8 名不通过学生“参加下一轮”并保存结果批次后，点击“创建下一轮”应仅带入这 8 人，且原 58 人项目不受任何改动。\n\n"
        "三、年度交接与仅规则练习\n"
        "- 完整交接：导出交接包后复制到新目录执行“验包 / 换机恢复”，移走原交接包后仍可独立打开，版本与人数不变。\n"
        "- 仅交规则：使用《虚构练习-学院专业与分组规则.json》新建 2028 届项目，应得到 0 名学生、0 名教师、保留学院动态专业与单向替代规则（电子商务可顺位借用商务经济学，反向禁止）。\n"
    )
    (prac_dir / "虚构练习-预期结果核对单.txt").write_text(checklist_txt, encoding="utf-8")
    return verify_log


def generate_standalone_maintainer_pack() -> dict[str, Any]:
    """生成真正独立可复制脱离原仓库重建与回归的《维护者交接资料》。"""
    if MAINT_DIR.exists():
        shutil.rmtree(MAINT_DIR)
    MAINT_DIR.mkdir(parents=True, exist_ok=True)
    snap_root = MAINT_DIR / "源码快照"
    snap_root.mkdir(parents=True, exist_ok=True)

    ignore_pat = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", ".venv", "venv")

    # 1. 复制完整运行时与测试源码（严格清理，不含旧轮次、不含 dist/review、不含真实数据）
    for rel_dir in (
        "desktop_app_11_header",
        "desktop_app/patched_baseline",
        "engine",
        "audit",
        "project_history",
        "assets/defense-assistant",
    ):
        src = REPO_ROOT / rel_dir
        assert src.is_dir(), f"缺少源码目录：{src}"
        shutil.copytree(src, snap_root / rel_dir, ignore=ignore_pat)

    # 2. 复制 packaging/round11_header 的全部构建与验收源码（排除 dist/、review/、build_manifest.json、deliverables 生成器）
    pkg_dst = snap_root / "packaging" / "round11_header"
    pkg_dst.mkdir(parents=True, exist_ok=True)
    for item in (REPO_ROOT / "packaging" / "round11_header").iterdir():
        if item.name in ("dist", "review", "manual_screenshots", "pdf_preview", "__pycache__", ".DS_Store"):
            continue
        if item.is_dir():
            shutil.copytree(item, pkg_dst / item.name, ignore=ignore_pat)
        else:
            shutil.copy2(item, pkg_dst / item.name)

    # 3. 复制运行与回归测试所需的批准只读配置与虚构样本
    for rel_file in (
        "docs/round-05/manual-12-college.defense",
        "docs/round-06/layouts.json",
        "docs/round-06/check_export.py",
        "docs/ui-e/demo-519.defense",
    ):
        src_f = REPO_ROOT / rel_file
        assert src_f.is_file(), f"缺少必需资源：{src_f}"
        dst_f = snap_root / rel_file
        dst_f.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_f, dst_f)

    # 4. 生成 源码快照清单.json（逐文件相对路径 + SHA-256，零个人绝对路径）
    entries: list[dict[str, Any]] = []
    for f in sorted(snap_root.rglob("*")):
        if f.is_file():
            entries.append(
                {
                    "path": f.relative_to(snap_root).as_posix(),
                    "size_bytes": f.stat().st_size,
                    "sha256": _sha256_file(f),
                }
            )

    manifest = {
        "schema_version": 2,
        "app_name": "答辩助手",
        "bundle_id": "cn.edu.cque.econ.defense-manager",
        "version": "0.10.4",
        "build_id": BUILD_ID,
        "upgrade_test_build_id": BUILD_ID_V2,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "standalone_snapshot_dir": "源码快照",
        "file_count": len(entries),
        "total_bytes": sum(e["size_bytes"] for e in entries),
        "files": entries,
    }
    (MAINT_DIR / "源码快照清单.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. 生成真正脱离原仓库的 离线源码重建与回归脚本.py（绝不引用 parents[3] 或外部仓库！）
    rebuild_script = '''"""答辩助手（0.10.4-internal.1）真正独立源码快照校验、离线重建与零跳过回归验收脚本。

特点：
1. 仅读取同级目录下的 源码快照/ 与 源码快照清单.json，完全不依赖原开发仓库路径；
2. 先逐文件校验 源码快照/ 的 SHA-256 完整性（缺文件、多余文件或字节篡改立即失败）；
3. 复制 源码快照/ 至全新隔离临时目录（保持原 源码快照/ 只读干净），实际离线重打 macOS
   0.10.4-internal.1 与 0.10.4-internal.2 两个安装包；
4. 在清除 PYTHONPATH 的隔离环境下运行 test_round10_packaging / test_round10_review_fix /
   test_round11_review_fix 全部测试，分别汇报 passed / failed / errors / skipped / not_tested，
   严禁将 skipped 计为通过（skipped > 0 视为未完成直接返回非零）！
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Any

MAINT_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = MAINT_DIR / "源码快照"
MANIFEST_PATH = MAINT_DIR / "源码快照清单.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_snapshot_integrity() -> dict[str, Any]:
    if not SNAPSHOT_DIR.is_dir() or not MANIFEST_PATH.is_file():
        raise RuntimeError("缺少同级 源码快照/ 目录或 源码快照清单.json")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    expected = {e["path"]: e["sha256"] for e in manifest["files"]}
    actual_files = sorted(f.relative_to(SNAPSHOT_DIR).as_posix() for f in SNAPSHOT_DIR.rglob("*") if f.is_file())
    missing = [p for p in expected if p not in set(actual_files)]
    extra = [p for p in actual_files if p not in expected]
    mismatched = [p for p in expected if p in set(actual_files) and _sha256(SNAPSHOT_DIR / p) != expected[p]]
    ok = not missing and not extra and not mismatched
    return {
        "ok": ok,
        "expected_files": len(expected),
        "actual_files": len(actual_files),
        "missing": missing,
        "extra": extra,
        "mismatched": mismatched,
    }


def _run_unittest_suite(work_root: Path, modules: list[str], python_exe: str) -> dict[str, Any]:
    runner = (
        "import json, sys, unittest\\n"
        f"mods = {json.dumps(modules)}\\n"
        "loader = unittest.TestLoader()\\n"
        "suite = unittest.TestSuite([loader.loadTestsFromName(m) for m in mods])\\n"
        "res = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(suite)\\n"
        "out = {\\n"
        "  'tests_run': res.testsRun,\\n"
        "  'passed': res.testsRun - len(res.failures) - len(res.errors) - len(res.skipped),\\n"
        "  'failed': len(res.failures),\\n"
        "  'errors': len(res.errors),\\n"
        "  'skipped': len(res.skipped),\\n"
        "  'skipped_details': [(str(t), r) for t, r in res.skipped],\\n"
        "  'failed_details': [str(t) for t, _ in res.failures],\\n"
        "  'error_details': [str(t) for t, _ in res.errors],\\n"
        "}\\n"
        "print('__UNITTEST_JSON__:' + json.dumps(out, ensure_ascii=False))\\n"
    )
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["DEFENSE_MANAGER_NO_NATIVE_ALERT"] = "1"
    proc = subprocess.run(
        [python_exe, "-c", runner],
        cwd=str(work_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    parsed = None
    for line in proc.stdout.splitlines():
        if line.startswith("__UNITTEST_JSON__:"):
            parsed = json.loads(line.split(":", 1)[1])
            break
    if parsed is None:
        raise RuntimeError(f"测试未返回结构化统计：exit={proc.returncode}\\nSTDERR:\\n{proc.stderr[-1500:]}")
    parsed["ok"] = (parsed["failed"] == 0 and parsed["errors"] == 0 and parsed["skipped"] == 0 and parsed["passed"] > 0)
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="答辩助手独立源码快照完整性核验、离线重建与零跳过回归脚本")
    parser.add_argument("--python", default=sys.executable, help="用于离线构建与测试的 Python 3.12 解释器路径")
    parser.add_argument("--skip-build", action="store_true", help="仅核验源码快照哈希（不执行构建与全套测试）")
    parser.add_argument("--report-out", metavar="FILE", help="可选：输出结构化 JSON 验收报告")
    args = parser.parse_args(argv)

    integrity = verify_snapshot_integrity()
    report: dict[str, Any] = {
        "ok": False,
        "platform": platform.system(),
        "arch": platform.machine(),
        "snapshot_integrity": integrity,
        "build": {"status": "not_tested"},
        "tests": {"status": "not_tested"},
        "not_tested": ["Windows 64位实机打包与真机验收（需在 Windows 10/11 环境下运行 build_windows.py 与 verify_windows_install.py）"],
    }
    if not integrity["ok"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    if args.skip_build:
        report["ok"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if platform.system() != "Darwin":
        report["build"] = {"status": "not_tested", "reason": "当前非 macOS 宿主机，请按维护者手册执行 Windows 构建脚本"}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    with tempfile.TemporaryDirectory(prefix="答辩助手_独立源码重建_") as tmp:
        work_root = Path(tmp) / "源码 工作副本"
        shutil.copytree(SNAPSHOT_DIR, work_root)
        build_py = work_root / "packaging" / "round11_header" / "build_macos.py"
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        b1 = subprocess.run(
            [args.python, str(build_py), "--build-id", "0.10.4-internal.1", "--out-dir", str(work_root / "packaging/round11_header/dist/macos"), "--no-dmg"],
            cwd=str(work_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        b2 = subprocess.run(
            [args.python, str(build_py), "--build-id", "0.10.4-internal.2", "--out-dir", str(work_root / "packaging/round11_header/dist/macos_v2"), "--no-dmg"],
            cwd=str(work_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        build_ok = (b1.returncode == 0 and b2.returncode == 0)
        report["build"] = {
            "status": "passed" if build_ok else "failed",
            "v1_exit": b1.returncode,
            "v2_exit": b2.returncode,
            "v1_zip_exists": (work_root / "packaging/round11_header/dist/macos/答辩助手-0.10.4-internal.1-arm64.zip").is_file(),
            "v2_zip_exists": (work_root / "packaging/round11_header/dist/macos_v2/答辩助手-0.10.4-internal.2-arm64.zip").is_file(),
        }
        if not build_ok:
            report["build"]["v1_stderr"] = b1.stderr[-1000:]
            report["build"]["v2_stderr"] = b2.stderr[-1000:]
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 3

        suite_res = _run_unittest_suite(
            work_root,
            [
                "desktop_app_11_header.tests.test_round10_packaging",
                "desktop_app_11_header.tests.test_round10_review_fix",
                "desktop_app_11_header.tests.test_round11_review_fix",
                "desktop_app_11_header.tests.test_round11_ui_retest",
                "desktop_app_11_header.tests.test_round11_header_review",
            ],
            args.python,
        )
        report["tests"] = suite_res
        # 复核原 源码快照/ 完好零改动
        post_integrity = verify_snapshot_integrity()
        report["snapshot_unchanged_after_run"] = post_integrity["ok"]
        report["ok"] = bool(integrity["ok"] and build_ok and suite_res["ok"] and post_integrity["ok"])

    out_txt = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report_out:
        Path(args.report_out).write_text(out_txt, encoding="utf-8")
    print(out_txt)
    return 0 if report["ok"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
'''
    (MAINT_DIR / "离线源码重建与回归脚本.py").write_text(rebuild_script, encoding="utf-8")

    # 6. 生成 维护者交接手册.md
    handbook = f"""# 答辩助手｜维护者交接手册（{BUILD_ID}）

> **重要隔离说明**：本目录（`维护者交接资料/`）仅交付给学院技术维护人员，**绝不得**放进《老师离线资料》分发给普通老师。

## 1. 交付定位与软件标识（升级不得修改）

| 项目 | 固定值 |
| --- | --- |
| 正式中文名称 | `答辩助手` |
| 英文用户数据目录名 | `DefenseManager` |
| macOS Bundle ID | `cn.edu.cque.econ.defense-manager` |
| Windows Inno Setup `AppId` | `{{8C4E91E2-6F0A-4A5D-9C3A-202709100001}}` |
| 正式图标 | C 款（`源码快照/assets/defense-assistant/AppIcon.icns`、`AppIcon.ico`） |
| 当前版本与构建号 | `{BUILD_ID}`（升级测试版 `{BUILD_ID_V2}`） |
| 渠道定位 | 本地内部测试包（未公证、未上传、未发版） |

## 2. 本目录构成（完全自包含，无需原开发仓库）

- `源码快照/`：完整清洗后的运行时源码、修复补丁基线（`desktop_app/patched_baseline/`）、核心算法/审计/历史模块（`engine/`、`audit/`、`project_history/`）、桌面应用与测试（`desktop_app_11_header/`）、官方图标（`assets/defense-assistant/`）、批准配置与虚构样本（`docs/round-05/manual-12-college.defense`、`docs/round-06/layouts.json`、`docs/round-06/check_export.py`、`docs/ui-e/demo-519.defense`）以及双平台打包脚本（`packaging/round11_header/`）。共 **{len(entries)}** 个文件，零 `__pycache__`、零预构建产物、零真实师生数据。
- `源码快照清单.json`：上述全部 {len(entries)} 个文件的相对路径、字节数与 SHA-256 清单。
- `离线源码重建与回归脚本.py`：仅依赖同级 `源码快照/`，一键完成：
  1. 逐文件 SHA-256 完整性核验；
  2. 在隔离临时副本内真正离线重建 `0.10.4-internal.1` 与 `0.10.4-internal.2` 两个 macOS `.app`/`.zip`；
  3. 清除 `PYTHONPATH` 后运行打包/补修/11 轮专项全套自动化测试，**强制校验 `failed == 0`、`errors == 0`、`skipped == 0`**（严禁将跳过项计为通过！）。

## 3. 开发与离线构建环境要求

- **Python**：3.12（本机实测 `3.12.16`），严禁使用 3.9/3.10。
- **核心依赖锁清单**（位于 `源码快照/packaging/round11_header/`）：
  - `requirements-common.txt`：`openpyxl==3.1.5`、`et-xmlfile==2.0.0`
  - `requirements-macos.txt`：`pywebview==6.2.1`、`pyobjc-*==13.1`、`bottle`、`proxy_tools`
  - `requirements-windows.txt`：`pywebview==6.2.1`、`pythonnet`、`pywin32`、`pyinstaller`
- **macOS 编译工具**：系统自带 `/usr/bin/clang`、`install_name_tool`、`otool`、`codesign`、`ditto`、`hdiutil`（100% 离线）。

## 4. 独立复制后离线重建与回归步骤

将整个 `维护者交接资料/` 复制到任意独立目录（支持中文与空格路径，无需原开发仓库），执行：

```bash
# 仅核验源码快照全部文件 SHA-256
python3 离线源码重建与回归脚本.py --skip-build

# 使用含 pywebview + openpyxl 的 Python 3.12 解释器完整离线重建并跑零跳过回归
/path/to/python3.12 离线源码重建与回归脚本.py
```

如需单独构建正式内部包并输出 `.dmg`：

```bash
cd 源码快照
/path/to/python3.12 packaging/round11_header/build_macos.py \\
  --build-id 0.10.4-internal.1 \\
  --out-dir packaging/round11_header/dist/macos
```

## 5. 实机界面端到端验收命令

对构建产出的独立只读 `答辩助手.app` 可直接运行：

```bash
# 核心离线自检与原生窗口挂载
"答辩助手.app/Contents/MacOS/答辩助手" --self-check-gui --report-out /tmp/self_check.json

# 从零新建空白项目点击填表、6 列教师粘贴/7 列拦截、自动排组、保存与全新窗口重开全流程验收
"答辩助手.app/Contents/MacOS/答辩助手" --verify-ui-e2e --width 1366 --height 768 --report-out /tmp/ui_e2e.json
```

## 6. 本次复验补修（0.10.4-internal.1）核心改动速查

1. **恢复 5 类前端配置/录入表单**（`desktop_app_11_header/web/app.js`）：完整补齐 `major_edit`、`major_relation`、`teacher_edit`、`constraint_edit`、`teacher_paste` 表单与取消保护，删除旧版“编辑配置”空白占位分支；新增限制行“编辑”入口与教师“不参评”筛选标签。
2. **统一 6 列教师模板与严格解析拦截**（`desktop_app_11_header/college_rules/models.py`）：`parse_teachers_tsv` 严格对齐 6 列（`教师编号 | 教师姓名 | 所属专业 | 职称 | 可任组长 | 参评状态：正式/预备/不参评`），对旧版 7 列表头/数据行及模糊“是/否”或留空状态显式拒绝并给出中文修正指引，杜绝预备教师误变为正式或不参评。
3. **真独立源码快照与零跳过统计**：将实际源码打入 `维护者交接资料/源码快照/`，脚本先构建双版本再跑全套测试（含 11 轮界面复验补修测试），强制 `skipped == 0`。
4. **同批重复编号/学号拦截与提示一致性（0.10.3）**：教师/学生/结果同批重复编号整批拒绝并指明冲突行与字段；教师批量导入区分新增/更新/未变化，更名或身份切换先弹核对框；修改粘贴内容即时清除过期错误，放弃修改/重开/切换项目清除旧提示；修复只读介质/应用包拷贝 `.defense` 继承只读权限问题。

5. **严格多列联合表头识别（0.10.4）**：`parse_teachers_tsv`、`parse_students_tsv` 与 `parse_pasted_table` 均废弃单格关键词或包含匹配，仅当整行多个对应列位置同时精确命中标准表头词时才按表头跳过；无表头首行含“预备教师”“正式参评”“工号001”“ID001”等数据时绝不静默跳过，在合并与替换模式下均与后续行一并完成重复编号、列数、专业与状态校验后再写入，失败时保持原名单/分组/版本/撤销栈零改动；疑似残缺或列序错乱表头明确报错并指明行号。

## 7. 仍待真机验证事项（如实披露）

- **Windows 64 位实机打包与真机验收**：本机为 macOS arm64，未实际运行 `build_windows.py`、Inno Setup、WebView2 离线运行时与 Windows `verify_windows_install.py`。需在 Windows 10/11 64 位机器按 `源码快照/packaging/round11_header/INSTALL_AND_ROLLBACK.md` 实测。
- **跨 Mac 首次双击与 Gatekeeper 验证**：本包采用 ad-hoc 签名（未申请 Apple Developer ID 公证），跨机首次打开需右键点击“打开”。
- **真实实体打印机打印与真实学院老师独立试用**：本轮未在真实教室环境连接打印机试印，未联系真实老师试用。
"""
    (MAINT_DIR / "维护者交接手册.md").write_text(handbook, encoding="utf-8")

    return {
        "maintainer_dir": str(MAINT_DIR),
        "snapshot_file_count": len(entries),
        "snapshot_total_mb": round(manifest["total_bytes"] / (1024 * 1024), 2),
    }


def main() -> None:
    t_log = generate_teacher_pack()
    m_log = generate_standalone_maintainer_pack()
    print(json.dumps({"ok": True, "teacher_pack": t_log, "maintainer_pack": m_log}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
