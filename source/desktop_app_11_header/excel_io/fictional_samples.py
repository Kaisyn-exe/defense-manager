"""第六轮全量虚构学院 Excel 样例生成器（100% 虚构数据，绝不含任何真实师生隐私）。

用于：
1. 自动化测试与边界验证；
2. 随交付物提供可供验收人员直接拖入桌面应用实测的规范虚构样例包（desktop_app_11_header/samples/）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font

from .importer import OLE2_MAGIC
from .layouts import group_id_to_cn, write_safe_text_cell

FICTIONAL_SURNAMES = ["赵", "钱", "孙", "李", "周", "吴", "郑", "王", "冯", "陈", "褚", "卫", "蒋", "沈", "韩", "杨"]
FICTIONAL_CLASSES_13 = [
    ("2022级经济与金融1班", "经济与金融"),
    ("2022级经济与金融实验班2班", "经济与金融"),
    ("2022级商务经济学1班", "商务经济学"),
    ("2022级商务经济学2班", "商务经济学"),
    ("2022级税收学1班", "税收学"),
    ("2022级税收学2班", "税收学"),
    ("2022级物流管理1班", "物流管理"),
    ("2022级物流管理2班", "物流管理"),
    ("2022级供应链管理1班", "供应链管理"),
    ("2022级供应链管理2班", "供应链管理"),
    ("2022级电子商务1班", "电子商务"),
    ("2022级电子商务2班", "电子商务"),
    ("2024级电子商务专升本1班", "电子商务"),
]


def _fictional_name(prefix: str, idx: int) -> str:
    return f"{FICTIONAL_SURNAMES[idx % len(FICTIONAL_SURNAMES)]}{prefix}{idx:03d}"


def _build_519_roster() -> list[dict[str, str]]:
    roster: list[dict[str, str]] = []
    for i in range(1, 520):
        cls_name, major_name = FICTIONAL_CLASSES_13[(i - 1) % len(FICTIONAL_CLASSES_13)]
        # 包含前导零学号与标准学号
        sid = f"002022{i:04d}" if i <= 25 else f"202210{i:04d}"
        adv = _fictional_name("导", ((i - 1) % 45) + 1)
        roster.append(
            {
                "id": sid,
                "name": _fictional_name("生", i),
                "class_name": cls_name,
                "major_name": major_name,
                "advisor": adv,
            }
        )
    return roster


def _write_block_sample(
    path: Path,
    *,
    cohort_title: str,
    headers: list[str],
    groups_data: list[dict[str, Any]],
    extra_blank_sheet: bool = False,
) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "分组表最终版"
    col_cnt = len(headers)
    cur = 1
    for g_idx, grp in enumerate(groups_data):
        if g_idx > 0:
            cur += 1
        write_safe_text_cell(ws, cur, 1, cohort_title, plain=True)
        ws.merge_cells(start_row=cur, start_column=1, end_row=cur, end_column=col_cnt)
        cur += 1
        for c_i, h in enumerate(headers, start=1):
            write_safe_text_cell(ws, cur, c_i, h, plain=True)
        cur += 1
        start_r = cur
        for local_i, row_obj in enumerate(grp["rows"], start=1):
            for c_i, h in enumerate(headers, start=1):
                if h == "序号":
                    val = str(local_i)
                elif h in ("答辩教师", "答辩教室", "答辩秘书", "答辩助理"):
                    val = ""
                elif h in ("指导老师", "教师姓名"):
                    val = row_obj.get("advisor", "")
                elif h == "学生姓名":
                    val = row_obj.get("name", "")
                elif h in ("学号", "学生学号"):
                    val = row_obj.get("id", "")
                elif h == "专业班级":
                    val = row_obj.get("class_name", "")
                elif h in ("是否通过", "答辩分数"):
                    val = row_obj.get("result", "")
                elif h == "备注":
                    val = row_obj.get("note", "")
                else:
                    val = ""
                write_safe_text_cell(ws, cur, c_i, val, plain=True)
            cur += 1
        end_r = cur - 1
        if end_r >= start_r:
            write_safe_text_cell(ws, start_r, 2, "\n".join(grp["teachers"]), plain=True)
            write_safe_text_cell(ws, start_r, 3, f"{grp['group_label']}\n{grp['room']}", plain=True)
            if col_cnt >= 4 and headers[3] in ("答辩秘书", "答辩助理"):
                write_safe_text_cell(ws, start_r, 4, grp.get("staff", ""), plain=True)
            if end_r > start_r:
                ws.merge_cells(start_row=start_r, start_column=2, end_row=end_r, end_column=2)
                ws.merge_cells(start_row=start_r, start_column=3, end_row=end_r, end_column=3)
                if col_cnt >= 4 and headers[3] in ("答辩秘书", "答辩助理"):
                    ws.merge_cells(start_row=start_r, start_column=4, end_row=end_r, end_column=4)

    if extra_blank_sheet:
        wb.create_sheet(title="打印")
    wb.save(path)


def generate_all_fictional_samples(out_dir: str | Path) -> dict[str, str]:
    """在指定目录生成全套虚构学院 Excel 测试样例，返回样例名 -> 路径映射。"""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    roster_519 = _build_519_roster()

    # 1. 选题确认表（519人，13班，含实验班/专升本/前导零）
    p_sel = root / "sample_01_selection_519.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "确认导师学生名单"
    write_safe_text_cell(ws, 1, 1, "经济与工商管理学院2026届毕业论文选题确认表（虚构样例）", plain=True)
    ws.merge_cells("A1:E1")
    for c_i, h in enumerate(["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"], start=1):
        write_safe_text_cell(ws, 2, c_i, h, plain=True)
    for idx, s in enumerate(roster_519, start=1):
        for c_i, val in enumerate([str(idx), s["name"], s["id"], s["class_name"], s["advisor"]], start=1):
            write_safe_text_cell(ws, idx + 2, c_i, val, plain=True)
    wb.save(p_sel)
    files["selection_519"] = str(p_sel)

    # 2 & 3. 519人15组历史块表 v1 与 v2（v2 变动 20 名学生组别 + 第十二组更换 1 名评委 + 空白打印页 + 陈旧届次标题）
    headers_prop = ["序号", "答辩教师", "答辩教室", "答辩秘书", "指导老师", "学生姓名", "学号", "专业班级", "是否通过", "备注"]
    groups_v1: list[dict[str, Any]] = []
    cursor = 0
    for g_idx in range(1, 16):
        cnt = 35 if g_idx <= 9 else 34
        chunk = roster_519[cursor : cursor + cnt]
        cursor += cnt
        t_base = (g_idx - 1) * 3 + 1
        groups_v1.append(
            {
                "group_label": group_id_to_cn(f"G{g_idx:02d}"),
                "room": f"X3{g_idx:02d}",
                "teachers": [
                    _fictional_name("评", t_base),
                    _fictional_name("评", t_base + 1),
                    _fictional_name("评", t_base + 2),
                ],
                "staff": _fictional_name("秘", g_idx),
                "rows": [dict(s, result="", note="") for s in chunk],
            }
        )

    p_v1 = root / "sample_02_proposal_v1_519.xlsx"
    _write_block_sample(
        p_v1,
        cohort_title="经济与工商管理学院2025届毕业论文第一次开题答辩分组表（虚构陈旧标题）",
        headers=headers_prop,
        groups_data=groups_v1,
        extra_blank_sheet=True,
    )
    files["proposal_v1_519"] = str(p_v1)

    # 构造 v2：从第 1..10 组各互换 1 人到第 2..11 组（共 20 名学生跨组变动），并更换第十二组 1 名评委
    groups_v2 = [
        {
            **g,
            "teachers": list(g["teachers"]),
            "rows": [dict(r) for r in g["rows"]],
        }
        for g in groups_v1
    ]
    for i in range(10):
        a = groups_v2[i]["rows"][0]
        b = groups_v2[(i + 1) % 15]["rows"][-1]
        groups_v2[i]["rows"][0] = b
        groups_v2[(i + 1) % 15]["rows"][-1] = a
    # 第十二组（索引 11）更换第 3 位评委
    groups_v2[11]["teachers"][2] = _fictional_name("替", 99)

    p_v2 = root / "sample_03_proposal_v2_519_updated.xlsx"
    _write_block_sample(
        p_v2,
        cohort_title="经济与工商管理学院2026届毕业论文第一次开题答辩分组表（更新版）",
        headers=headers_prop,
        groups_data=groups_v2,
        extra_blank_sheet=True,
    )
    files["proposal_v2_519"] = str(p_v2)

    # 4. 教师分组总览表（45 正式 + 3 预备，两个同名“答辩组成员”列，含 1 对同名教师触发提醒）
    p_panels = root / "sample_04_panels_45_plus_3.xlsx"
    wb_p = openpyxl.Workbook()
    ws_p = wb_p.active
    ws_p.title = "教师分组"
    write_safe_text_cell(ws_p, 1, 1, "经济与工商管理学院2026届答辩教师分组总览（虚构样例）", plain=True)
    ws_p.merge_cells("A1:G1")
    for c_i, h in enumerate(["组别", "答辩组长", "答辩组成员", "答辩组成员", "评阅专业（回避调整后）", "答辩教室", "答辩秘书"], start=1):
        write_safe_text_cell(ws_p, 2, c_i, h, plain=True)
    for g_idx, grp in enumerate(groups_v1, start=3):
        t0, t1, t2 = grp["teachers"]
        if g_idx == 17:
            # 故意放入一位与第一组同名的教师，检验同名警告不盲目合并
            t2 = groups_v1[0]["teachers"][1]
        vals = [grp["group_label"], t0, t1, t2, "经济与金融20人、税收学15人", grp["room"], grp["staff"]]
        for c_i, v in enumerate(vals, start=1):
            write_safe_text_cell(ws_p, g_idx, c_i, v, plain=True)
    write_safe_text_cell(ws_p, 19, 1, "预备答辩教师", plain=True)
    write_safe_text_cell(ws_p, 19, 2, "赵预001、钱预002、孙预003", plain=True)
    wb_p.save(p_panels)
    files["panels_45_plus_3"] = str(p_panels)

    # 5 & 6. 58 人 3 组二次开题两份对照表（测试空串 vs 修改后通过 vs 空格差异）
    roster_58 = roster_519[:58]
    sec_a_groups = []
    sec_b_groups = []
    splits = [(0, 20), (20, 38), (38, 58)]
    for g_i, (lo, hi) in enumerate(splits, start=1):
        rows_a = []
        rows_b = []
        for k, s in enumerate(roster_58[lo:hi]):
            ra = dict(s, result="", note="")
            rb = dict(s, result="", note="")
            if g_i == 1 and k == 0:
                ra["result"] = ""
                rb["result"] = "修改后通过"
            elif g_i == 1 and k == 1:
                ra["note"] = "需补充模型检验"
                rb["note"] = "需补充稳健性检验"
            elif g_i == 2 and k == 0:
                ra["result"] = "通过"
                rb["result"] = "通过"
                ra["note"] = ""
                rb["note"] = ""
            rows_a.append(ra)
            rows_b.append(rb)
        base_g = {
            "group_label": group_id_to_cn(f"G{g_i:02d}"),
            "room": f"X40{g_i}",
            "teachers": [_fictional_name("评", g_i * 3 - 2), _fictional_name("评", g_i * 3 - 1), _fictional_name("评", g_i * 3)],
            "staff": _fictional_name("秘", g_i),
        }
        sec_a_groups.append({**base_g, "rows": rows_a})
        sec_b_groups.append({**base_g, "rows": rows_b})

    p_sec_a = root / "sample_05_second_proposal_58_A.xlsx"
    p_sec_b = root / "sample_06_second_proposal_58_B.xlsx"
    _write_block_sample(p_sec_a, cohort_title="2026届二次开题分组表A", headers=headers_prop, groups_data=sec_a_groups)
    _write_block_sample(p_sec_b, cohort_title="2026届二次开题分组表B", headers=headers_prop, groups_data=sec_b_groups)
    files["second_58_A"] = str(p_sec_a)
    files["second_58_B"] = str(p_sec_b)

    # 7, 8, 9. 空白序号占位行样例：330/321、375/372、352/341（含歧义列“教师姓名”）
    for fname, key, total_slots, valid_cnt, hdrs in [
        ("sample_07_empty_slots_330_321.xlsx", "slots_330_321", 330, 321, headers_prop),
        (
            "sample_08_empty_slots_375_372.xlsx",
            "slots_375_372",
            375,
            372,
            ["序号", "答辩教师", "答辩教室", "答辩秘书", "学生姓名", "学号", "专业班级", "答辩分数", "备注"],
        ),
        (
            "sample_09_empty_slots_352_341_ambiguous.xlsx",
            "slots_352_341",
            352,
            341,
            ["序号", "答辩教师", "答辩教室", "答辩助理", "教师姓名", "学生姓名", "学生学号", "专业班级", "签到"],
        ),
    ]:
        # 分 15 组，每组 (total_slots // 15) 槽位，尾部留出 (total_slots - valid_cnt) 个仅有空白序号的占位槽
        empty_needed = total_slots - valid_cnt
        per_g = total_slots // 15
        rem = total_slots % 15
        g_blocks = []
        s_cursor = 0
        for g_idx in range(1, 16):
            slots_here = per_g + (1 if g_idx <= rem else 0)
            blanks_here = 1 if empty_needed > 0 else 0
            if g_idx == 15 and empty_needed > 0:
                blanks_here = empty_needed
            elif empty_needed > 0:
                empty_needed -= blanks_here
            valid_here = slots_here - blanks_here
            rows_here = [dict(roster_519[s_cursor + k]) for k in range(valid_here)]
            s_cursor += valid_here
            for _ in range(blanks_here):
                rows_here.append({"id": "", "name": "", "class_name": "", "advisor": ""})
            g_blocks.append(
                {
                    "group_label": group_id_to_cn(f"G{g_idx:02d}"),
                    "room": f"X5{g_idx:02d}",
                    "teachers": [_fictional_name("评", g_idx * 3 - 2), _fictional_name("评", g_idx * 3 - 1), _fictional_name("评", g_idx * 3)],
                    "staff": _fictional_name("助", g_idx),
                    "rows": rows_here,
                }
            )
        out_p = root / fname
        _write_block_sample(out_p, cohort_title="2026届毕业论文答辩分组表（空白占位样例）", headers=hdrs, groups_data=g_blocks)
        files[key] = str(out_p)

    # 10. 综合异常检测样例（F22财务拦截、缺学号/重复学号、无缓存公式/精度截断、前导零数字还原、白字遮蔽、空白打印页）
    p_err = root / "sample_10_error_and_edge_cases.xlsx"
    wb_e = openpyxl.Workbook()

    ws_f22 = wb_e.active
    ws_f22.title = "F22财务拦截"
    for c_i, h in enumerate(["序号", "姓名", "班级", "学号", "工商银行卡号"], start=1):
        write_safe_text_cell(ws_f22, 1, c_i, h, plain=True)
    for c_i, v in enumerate(["1", "虚构助理", "2022级经济与金融1班", "2022999901", "6222020000000000001"], start=1):
        write_safe_text_cell(ws_f22, 2, c_i, v, plain=True)

    ws_bad = wb_e.create_sheet("缺学号与重复学号")
    for c_i, h in enumerate(["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"], start=1):
        write_safe_text_cell(ws_bad, 1, c_i, h, plain=True)
    for r_i, row_v in enumerate(
        [
            ["1", "赵测试1", "001001", "2022级经济与金融1班", "钱导001"],
            ["2", "钱缺号", "", "2022级经济与金融1班", "钱导001"],
            ["3", "孙重复", "001001", "2022级经济与金融1班", "钱导001"],
        ],
        start=2,
    ):
        for c_i, v in enumerate(row_v, start=1):
            write_safe_text_cell(ws_bad, r_i, c_i, v, plain=True)

    ws_form = wb_e.create_sheet("无缓存公式与精度截断")
    for c_i, h in enumerate(["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"], start=1):
        write_safe_text_cell(ws_form, 1, c_i, h, plain=True)
    write_safe_text_cell(ws_form, 2, 1, "1", plain=True)
    write_safe_text_cell(ws_form, 2, 2, "公式生", plain=True)
    ws_form.cell(row=2, column=3, value="=A2&1001")  # 无缓存公式
    write_safe_text_cell(ws_form, 2, 4, "2022级税收学1班", plain=True)
    write_safe_text_cell(ws_form, 2, 5, "钱导001", plain=True)

    write_safe_text_cell(ws_form, 3, 1, "2", plain=True)
    write_safe_text_cell(ws_form, 3, 2, "超长数字生", plain=True)
    ws_form.cell(row=3, column=3, value=20221234567890123)  # >15 位整数精度截断风险
    write_safe_text_cell(ws_form, 3, 4, "2022级税收学1班", plain=True)
    write_safe_text_cell(ws_form, 3, 5, "钱导001", plain=True)

    write_safe_text_cell(ws_form, 4, 1, "3", plain=True)
    write_safe_text_cell(ws_form, 4, 2, "错误值生", plain=True)
    write_safe_text_cell(ws_form, 4, 3, "#REF!", plain=True)
    write_safe_text_cell(ws_form, 4, 4, "2022级税收学1班", plain=True)
    write_safe_text_cell(ws_form, 4, 5, "钱导001", plain=True)

    ws_zp = wb_e.create_sheet("前导零数字格式还原")
    for c_i, h in enumerate(["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"], start=1):
        write_safe_text_cell(ws_zp, 1, c_i, h, plain=True)
    write_safe_text_cell(ws_zp, 2, 1, "1", plain=True)
    write_safe_text_cell(ws_zp, 2, 2, "补零生", plain=True)
    c_zp = ws_zp.cell(row=2, column=3, value=1234)
    c_zp.number_format = "000000"
    write_safe_text_cell(ws_zp, 2, 4, "2022级经济与金融1班", plain=True)
    write_safe_text_cell(ws_zp, 2, 5, "钱导001", plain=True)

    ws_mask = wb_e.create_sheet("白字遮蔽检测")
    for c_i, h in enumerate(["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"], start=1):
        write_safe_text_cell(ws_mask, 1, c_i, h, plain=True)
    for c_i, v in enumerate(["1", "涂白生", "001999", "2022级税收学1班", "隐藏导师"], start=1):
        cell = write_safe_text_cell(ws_mask, 2, c_i, v, plain=True)
        if c_i == 5:
            cell.font = Font(name="宋体", color="FFFFFFFF")

    wb_e.create_sheet("打印")
    wb_e.save(p_err)
    files["error_and_edge_cases"] = str(p_err)

    # 11. 模拟旧版 .xls 文件（验证拒绝并提示转存 .xlsx）
    p_xls = root / "sample_11_legacy_binary.xls"
    p_xls.write_bytes(OLE2_MAGIC + b"\x00" * 64)
    files["legacy_xls"] = str(p_xls)

    return files


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "samples"
    generated = generate_all_fictional_samples(out)
    print(f"已生成 {len(generated)} 份虚构学院样例至 {out}:")
    for k, v in generated.items():
        print(f"  - {k}: {Path(v).name}")
