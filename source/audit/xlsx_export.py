"""验证用单表 xlsx 导出与回读核对（依赖 openpyxl）。

此表只用于验证数据一致性，不是学院正式导出模板。
"""
from __future__ import annotations

import os
import re
import zipfile

HEADER = ["学号", "姓名", "指导教师编号", "组别", "教室", "答辩教师编号"]
SHEET_TITLE = "排组核对"
TEACHER_SEP = "、"


def expected_rows(inst, assignments):
    """按学生名单原顺序生成期望行（全部为字符串）。"""
    rows = []
    for s in inst.students:
        g = inst.groups[inst.group_index[assignments[s.id]]]
        rows.append([s.id, s.name, s.advisor, g.id, g.room, TEACHER_SEP.join(g.teachers)])
    return rows


def export_xlsx(path, inst, assignments):
    """写出 xlsx；目标已存在时拒绝覆盖。所有单元格强制写成文本，防止被当作公式或数字。"""
    from openpyxl import Workbook

    if os.path.exists(path):
        raise FileExistsError(f"拒绝覆盖已存在的文件：{path}")
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_TITLE
    for r, row in enumerate([HEADER] + expected_rows(inst, assignments), 1):
        for c, val in enumerate(row, 1):
            cell = ws.cell(row=r, column=c)
            cell.value = val
            cell.data_type = "s"  # 以 "=" "+" "-" "@" 开头的姓名也只作为文本
    tmp = path + ".part"
    if os.path.exists(tmp):
        raise FileExistsError(f"临时文件已存在，请先确认后删除：{tmp}")
    wb.save(tmp)
    try:
        try:
            os.link(tmp, path)  # 原子地“不存在才创建”
        except FileExistsError:
            raise FileExistsError(f"拒绝覆盖已存在的文件：{path}") from None
        except OSError:
            # U 盘等不支持硬链接的文件系统：退回到“检查后改名”
            if os.path.exists(path):
                raise FileExistsError(f"拒绝覆盖已存在的文件：{path}") from None
            os.rename(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return len(inst.students)


_F_TAG = re.compile(rb"<(?:\w+:)?f[\s>/]")


def verify_xlsx(path, inst, assignments):
    """重新读回 xlsx，逐行逐列核对。返回问题列表（空列表表示一致）。"""
    from openpyxl import load_workbook

    problems = []
    # 1. 底层 XML 中不得出现公式节点
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                    if _F_TAG.search(z.read(name)):
                        problems.append(f"{name} 中出现公式节点 <f>，存在被解释为公式的单元格")
    except zipfile.BadZipFile:
        return [f"{path} 不是有效的 xlsx 文件"]

    wb = load_workbook(path, data_only=False)
    if wb.sheetnames != [SHEET_TITLE]:
        problems.append(f"工作表应只有一张“{SHEET_TITLE}”，实际为 {wb.sheetnames}")
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows())
    if not rows:
        return problems + ["表格为空"]
    header = [c.value for c in rows[0]]
    if header != HEADER:
        problems.append(f"表头不一致：期望 {HEADER}，实际 {header}")
    exp = expected_rows(inst, assignments)
    got = rows[1:]
    if len(got) != len(exp):
        problems.append(f"数据行数不一致：期望 {len(exp)} 行，实际 {len(got)} 行")
    for i, (e, cells) in enumerate(zip(exp, got), 2):
        vals = [c.value for c in cells]
        if len(vals) != len(HEADER):
            problems.append(f"第 {i} 行列数为 {len(vals)}，应为 {len(HEADER)}")
            continue
        for c, cell in zip(HEADER, cells):
            if cell.data_type != "s":
                problems.append(f"第 {i} 行“{c}”不是文本单元格（类型 {cell.data_type}，值 {cell.value!r}）")
        if vals != e:
            diff = [f"{HEADER[k]} 期望 {e[k]!r} 实际 {vals[k]!r}" for k in range(len(HEADER)) if vals[k] != e[k]]
            problems.append(f"第 {i} 行内容不一致：" + "；".join(diff))
        if len(problems) > 50:
            problems.append("问题过多，已截断")
            break
    # 2. 汇总口径再核对：人数、组别、教室
    if not problems:
        per_group = {}
        for cells in got:
            per_group.setdefault((cells[3].value, cells[4].value), 0)
            per_group[(cells[3].value, cells[4].value)] += 1
        for g in inst.groups:
            want = sum(1 for v in assignments.values() if v == g.id)
            have = per_group.pop((g.id, g.room), 0)
            if want != have:
                problems.append(f"组 {g.id}（{g.room}）人数：JSON {want} 人，xlsx {have} 人")
        for (gid, room), cnt in per_group.items():
            problems.append(f"xlsx 中出现未知的组别/教室组合 {gid}/{room}（{cnt} 行）")
    return problems
