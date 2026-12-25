"""第十一轮（ROUND-11）教师离线资料（先读我 + 一页速查 + 年度交接单 + 教师图文手册）生成与 PDF 校验脚本。

排版铁律：
1. 中文字体统一：仿宋（FangSong），西文与数字统一：Times New Roman；
2. 表格统一采用规范三线表（顶底粗线、表头细线、无竖线）；
3. 页脚含页码，教师手册含目录，嵌入 0.10.4-internal.1 实机脱敏截图（零私人路径）；
4. 通过本机 LibreOffice 导出可检索 PDF，并用 PyMuPDF 逐份核验：
   - 一页速查.pdf 严格为 1 页 A4；
   - 年度交接单.pdf 严格为 1 页 A4；
   - 教师手册.pdf 可检索正文且无空页，并渲染关键页 PNG 供目视抽检。
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import docx
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
import fitz  # PyMuPDF

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_ID = "0.10.4-internal.1"
DELIV_ROOT = REPO_ROOT / "deliverables" / f"round11_candidate_{BUILD_ID}"
TEACHER_DIR = DELIV_ROOT / "老师离线资料-macos-arm64"
DOCS_DIR = TEACHER_DIR / "使用说明"
SHOT_DIR = REPO_ROOT / "packaging" / "round11_header" / "manual_screenshots"
SOFFICE = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
PDF_PREVIEW_DIR = REPO_ROOT / "packaging" / "round11_header" / "pdf_preview"


def _set_run_font(run, *, size_pt: float = 10.5, bold: bool = False, color: tuple[int, int, int] | None = None) -> None:
    run.font.name = "Times New Roman"
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), "Times New Roman")
    rfonts.set(qn("w:hAnsi"), "Times New Roman")
    rfonts.set(qn("w:cs"), "Times New Roman")
    rfonts.set(qn("w:eastAsia"), "FangSong")


def _configure_doc(doc: Document, *, margin_cm: float = 2.0, top_cm: float | None = None, bottom_cm: float | None = None, add_footer_page_num: bool = True) -> None:
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.left_margin = Cm(margin_cm)
    sec.right_margin = Cm(margin_cm)
    sec.top_margin = Cm(top_cm if top_cm is not None else margin_cm)
    sec.bottom_margin = Cm(bottom_cm if bottom_cm is not None else margin_cm)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(10.5)
    rpr = normal._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), "Times New Roman")
    rfonts.set(qn("w:hAnsi"), "Times New Roman")
    rfonts.set(qn("w:eastAsia"), "FangSong")

    if add_footer_page_num:
        footer = sec.footer
        fp = footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r1 = fp.add_run("答辩助手（0.10.4-internal.1） · 第 ")
        _set_run_font(r1, size_pt=9, color=(100, 100, 100))
        fld1 = parse_xml(r'<w:fldSimple %s w:instr="PAGE"/>' % nsdecls("w"))
        fp._p.append(fld1)
        r2 = fp.add_run(" 页 / 共 ")
        _set_run_font(r2, size_pt=9, color=(100, 100, 100))
        fld2 = parse_xml(r'<w:fldSimple %s w:instr="NUMPAGES"/>' % nsdecls("w"))
        fp._p.append(fld2)
        r3 = fp.add_run(" 页")
        _set_run_font(r3, size_pt=9, color=(100, 100, 100))


def _add_para(
    doc: Document,
    text: str,
    *,
    size_pt: float = 10.5,
    bold: bool = False,
    align=WD_ALIGN_PARAGRAPH.LEFT,
    space_before: float = 0,
    space_after: float = 4,
    line_spacing: float = 1.25,
    color: tuple[int, int, int] | None = None,
    keep_with_next: bool = False,
) -> docx.text.paragraph.Paragraph:
    p = doc.add_paragraph()
    p.alignment = align
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    pf.line_spacing = line_spacing
    pf.keep_with_next = keep_with_next
    run = p.add_run(text)
    _set_run_font(run, size_pt=size_pt, bold=bold, color=color)
    return p


def _add_labeled_item(doc: Document, label: str, body: str, *, size_pt: float = 10.0, space_after: float = 3, line_spacing: float = 1.2) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = line_spacing
    r1 = p.add_run(label)
    _set_run_font(r1, size_pt=size_pt, bold=True)
    r2 = p.add_run(body)
    _set_run_font(r2, size_pt=size_pt, bold=False)


def _set_cell_borders(cell, *, top=None, bottom=None) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)
    for edge in ("left", "right", "top", "bottom"):
        el = tcBorders.find(qn(f"w:{edge}"))
        if el is not None:
            tcBorders.remove(el)
    for edge in ("left", "right"):
        tcBorders.append(parse_xml(f'<w:{edge} {nsdecls("w")} w:val="none"/>'))
    if top:
        tcBorders.append(parse_xml(f'<w:top {nsdecls("w")} w:val="single" w:sz="{top}" w:space="0" w:color="222222"/>'))
    else:
        tcBorders.append(parse_xml(f'<w:top {nsdecls("w")} w:val="none"/>'))
    if bottom:
        tcBorders.append(parse_xml(f'<w:bottom {nsdecls("w")} w:val="single" w:sz="{bottom}" w:space="0" w:color="222222"/>'))
    else:
        tcBorders.append(parse_xml(f'<w:bottom {nsdecls("w")} w:val="none"/>'))


def _add_three_line_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    *,
    col_widths_cm: list[float] | None = None,
    font_pt: float = 9.5,
) -> None:
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False

    # 清除默认网格线，严格三线表
    tblPr = tbl._tbl.tblPr
    borders = tblPr.find(qn("w:tblBorders"))
    if borders is not None:
        tblPr.remove(borders)
    tblPr.append(
        parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            '<w:top w:val="none"/><w:bottom w:val="none"/>'
            '<w:left w:val="none"/><w:right w:val="none"/>'
            '<w:insideH w:val="none"/><w:insideV w:val="none"/>'
            "</w:tblBorders>"
        )
    )

    all_rows = [headers] + rows
    last_idx = len(all_rows) - 1
    for r_idx, row_vals in enumerate(all_rows):
        row = tbl.rows[r_idx]
        trPr = row._tr.get_or_add_trPr()
        if r_idx == 0:
            trPr.append(parse_xml(f'<w:tblHeader {nsdecls("w")}/>'))
        trPr.append(parse_xml(f'<w:cantSplit {nsdecls("w")}/>'))
        for c_idx, val in enumerate(row_vals):
            cell = row.cells[c_idx]
            if col_widths_cm and c_idx < len(col_widths_cm):
                cell.width = Cm(col_widths_cm[c_idx])
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.15
            run = p.add_run(str(val))
            _set_run_font(run, size_pt=font_pt, bold=(r_idx == 0))
            if r_idx == 0:
                _set_cell_borders(cell, top=12, bottom=6)
            elif r_idx == last_idx:
                _set_cell_borders(cell, top=None, bottom=12)
            else:
                _set_cell_borders(cell, top=None, bottom=None)


def _add_figure(doc: Document, img_path: Path, caption: str, width_cm: float = 15.2) -> None:
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(4)
    p_img.paragraph_format.space_after = Pt(2)
    p_img.paragraph_format.keep_with_next = True
    p_img.add_run().add_picture(str(img_path), width=Cm(width_cm))
    _add_para(doc, caption, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, space_before=0, space_after=6, color=(80, 80, 80))


def _convert_docx_to_pdf(docx_path: Path) -> Path:
    res = subprocess.run(
        [SOFFICE, "--headless", "--convert-to", "pdf", "--outdir", str(docx_path.parent), str(docx_path)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if res.returncode != 0:
        raise RuntimeError(f"LibreOffice 转换 PDF 失败：{docx_path}\n{res.stdout}\n{res.stderr}")
    pdf_path = docx_path.with_suffix(".pdf")
    if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
        raise RuntimeError(f"未生成 PDF：{pdf_path}")
    return pdf_path


def write_readme_txt() -> Path:
    txt = (
        "答辩助手（本地内部测试候选包）· 先读我\n"
        f"版本与构建编号：{BUILD_ID}（正式名称：答辩助手，图标：C 款，界面：E 方案）\n"
        "适用电脑：Apple 芯片 Mac（macOS arm64，离线独立运行，无需安装 Python、无需登录任何账号）\n"
        "说明：Windows x64 版本脚本已就绪，尚未在 Windows 真机构建与实测，请勿将本目录程序拷贝至 Windows 运行。\n"
        "========================================================================\n\n"
        "一、本文件夹内有什么\n"
        "1. 程序/            答辩助手-0.10.4-internal.1-arm64.zip（解压后即得到 答辩助手.app）\n"
        "2. 使用说明/        一页速查（PDF/Word）、教师手册（PDF/Word）、年度交接单（PDF/Word）\n"
        "3. 虚构练习/        经实测可导入的虚构练习项目（.defense）、虚构名单与意见表、预期核对单\n"
        "4. 空白模板/        3 份纯净原生 Excel 输入模板（学生名单、教师名单、答辩结果与意见）\n"
        "5. 许可/            第三方软件许可说明\n\n"
        "二、怎么打开软件（离线使用，不需要联网）\n"
        "1. 双击“程序/答辩助手-0.10.4-internal.1-arm64.zip”解压出“答辩助手.app”。\n"
        "2. 将“答辩助手.app”拖放到您想放置的文件夹（请不要覆盖电脑上其他已有软件）。\n"
        "3. 双击“答辩助手.app”即可打开；若换到另一台 Mac 首次打开遇到系统“无法验证开发者”提示，"
        "请勿关闭系统安全保护，按苹果系统标准在“系统设置 → 隐私与安全性”中点击确认打开。\n\n"
        "三、项目存在哪里？备份怎么做？\n"
        "- 每个答辩场次对应一个独立的 .defense 项目文件，由您自己选择容易找到的文件夹保存（例如“2027届答辩项目”）。\n"
        "- 本机索引与日志自动保存在系统用户目录，升级或删除“答辩助手.app”绝不会删除您的项目、备份与导出表格。\n"
        "- 重要操作前后请在“历届项目 → 完整交接”导出备份包；仅需把专业与分组规则传给下一届时请选择“仅交规则”。\n\n"
        "四、务必记住“两次保存”的区别\n"
        "1. 分组保存（顶部工具栏“保存”按钮）：在完成自动排组或手动调组，并通过“独立检查”后保存为新的分组版本。\n"
        "2. 结果批次保存（“答辩结果”页的“保存批次”按钮）：在收集答辩意见、确认最终结论/公开授权/是否参加下一轮后单独保存结果批次。\n"
        "提示：未保存结果草稿时若切换项目、保存分组或恢复历史，软件会先提醒您保护草稿，不会悄悄丢失。\n\n"
        "五、开始前建议先练手\n"
        "请先阅读“使用说明/一页速查.pdf”，并用“虚构练习/”中的文件按《虚构练习-预期结果核对单.txt》完整练一遍，"
        "熟悉流程后再处理真实学院名单。严禁把练习资料和真实名单混放，也不要将内部总表直接发给学生。\n"
    )
    out = TEACHER_DIR / "先读我.txt"
    out.write_text(txt, encoding="utf-8")
    return out


def build_quick_card() -> tuple[Path, Path]:
    """严格 1 页 A4《一页速查》(.docx + .pdf)。"""
    doc = Document()
    _configure_doc(doc, margin_cm=1.5, top_cm=1.2, bottom_cm=1.2, add_footer_page_num=False)

    _add_para(doc, "答辩助手 · 一页速查卡（Apple 芯片 Mac 内测版）", size_pt=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2)
    _add_para(
        doc,
        f"构建编号：{BUILD_ID} ｜ 纯离线使用，无需 Python 或账号 ｜ 请先用“虚构练习”文件夹试做，切勿混入真实名单",
        size_pt=8.8,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=5,
        color=(90, 90, 90),
    )

    steps = [
        ("1. 建项目：", "打开“答辩助手”后点“新建项目”（新届选空项目或“沿用新建”），核对届别、开题/毕业答辩、第几次，选好容易找到的新文件夹保存 .defense 文件。同一届二次答辩须从第一次的“答辩结果 → 创建下一轮”生成。"),
        ("2. 导名单：", "进“学生名单 → 导入 Excel”选择学生表，先看有效人数、学号前导零、重复学号与缺专业提示；遇到同名导师按教师编号核实。注意：教师分组表请走“教师与教室 → 导入教师分组表”，误选到学生入口会被自动拦截。"),
        ("3. 排评委：", "进“教师与教室”，在“专业管理”新增/编辑专业或设单向借用；在“教师名单”点“新增教师”或复制《空白模板-教师名单与资格导入.xlsx》（6 列，第 6 列填正式/预备/不参评）点“粘贴批量录入”，预备教师绝不自动补位。"),
        ("4. 排组检查：", "进“分组”，点“规则设置”设好各组最多相差人数，再点“自动排组”。如需微调，先预览影响再点“确认调整”（支持锁定、撤销/重做）。完成后点“独立检查”，确认无硬性冲突后点右上角“保存”记下分组版本号。"),
        ("5. 发材料：", "进“导出材料”，核对顶部“绑定已保存第 X 版”，按对象勾选导出：学生发学生快查表，老师发教师快查/总表，现场打印签到表。严禁把内部汇总总表直接发给学生。软件不自动对外发送文件。"),
        ("6. 录结果：", "答辩结束后进“答辩结果 → 收集结果”，导入各组意见表。优先处理“需核对”列表：逐人确认“最终结论”、是否“允许公开”、是否“参加下一轮”（空白绝不自动判为通过或不通过），核对后点“保存批次”。"),
        ("7. 建下轮：", "确认下一轮参加名单并保存结果批次后，点“创建下一轮”，核对精确人数与学号并另存新项目；新项目自动关联上轮组长（仅尽量避免同一组长重复，原组长任普通组员合规）。"),
        ("8. 交接备份：", "进“历届项目”：需要移交全部历史工作时选“完整交接”（含未加密个人资料，仅限有权老师）；只需传专业和规则给下届时选“仅交规则”（零个人信息）。换机后先点“验包 / 换机恢复”，移走介质重开核对再工作。"),
    ]
    for lbl, body in steps:
        _add_labeled_item(doc, lbl, body, size_pt=9.2, space_after=2.5, line_spacing=1.15)

    _add_para(doc, "两次保存与常见红线速查", size_pt=10.5, bold=True, space_before=4, space_after=2)
    _add_three_line_table(
        doc,
        ["容易混淆点", "正确做法（不要这样做）"],
        [
            ["分组保存 vs 结果批次保存", "分组调整后点右上角“保存”；录入意见/授权/下轮名单后点答辩结果页“保存批次”。两者相互独立。"],
            ["限时未求出 vs 确实无解", "超时仅表示限定时间内未搜完，先重试或微调；只有数学冲突（如 58 人极差设 0、组长不足）才是确实无解，绝不取消导师回避。"],
            ["多窗口版本过期", "若另一窗口已保存新版、归档或撤权，本窗口导出与建下轮会被拦截；请先保护未存内容，重新载入最新版再操作。"],
            ["历史恢复 vs 日常备份", "恢复历史版本会追加一条新版本记录，不能替代日常 U 盘/文件夹备份；重要节点请始终留存完整交接包。"],
        ],
        col_widths_cm=[4.5, 13.5],
        font_pt=8.8,
    )

    docx_p = DOCS_DIR / "一页速查.docx"
    doc.save(docx_p)
    pdf_p = _convert_docx_to_pdf(docx_p)
    return docx_p, pdf_p


def build_annual_handover_sheet() -> tuple[Path, Path]:
    """严格 1 页 A4《年度交接单》(.docx + .pdf)。"""
    doc = Document()
    _configure_doc(doc, margin_cm=1.5, top_cm=1.2, bottom_cm=1.2, add_footer_page_num=False)

    _add_para(doc, "答辩助手 · 学院年度答辩工作交接单", size_pt=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2)
    _add_para(
        doc,
        f"适用版本：答辩助手 {BUILD_ID} ｜ 原则：真实档案由学院内部离线交接，严禁随软件分发或上传公网",
        size_pt=8.8,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=5,
        color=(90, 90, 90),
    )

    _add_para(doc, "一、交接方式选择（按接收对象权限二选一）", size_pt=10.2, bold=True, space_before=2, space_after=2)
    _add_three_line_table(
        doc,
        ["交接方式", "包含内容", "适用对象与保密要求"],
        [
            ["完整交接\n（历届项目 → 完整交接）", "选中项目的完整 .defense 文件（含全部历史版本、结果意见、父子关系）+ manifest.json 校验清单 + 交接说明", "仅限有权接手本届/往届真实档案的教务/学院老师。文件未加密，须用受控离线介质点对点移交。"],
            ["仅交规则\n（历届项目 → 仅交规则）", "动态专业目录、导入别名、专业互换/单向替代关系与默认人数差设置（严格白名单 JSON）", "适合跨届仅传承学院分组规则。不含任何学生姓名、学号、教师名单、意见或本机路径。"],
        ],
        col_widths_cm=[4.2, 7.0, 6.8],
        font_pt=8.8,
    )

    _add_para(doc, "二、交接人移交记录（移交前须先保存全部草稿，并保留原机备份直至接收人复核完成）", size_pt=10.2, bold=True, space_before=5, space_after=2)
    _add_three_line_table(
        doc,
        ["届别", "阶段与次数（开题/毕业·第几次）", "分组版号", "结果批次号", "学生/组数", "项目状态（在办/已归档）"],
        [
            ["202__ 届", "第 1 次开题答辩", "第 __ 版", "第 __ 批", "__ 人 / __ 组", "□在办  □已归档"],
            ["202__ 届", "第 2 次开题答辩", "第 __ 版", "第 __ 批", "__ 人 / __ 组", "□在办  □已归档"],
            ["202__ 届", "第 1 次毕业论文答辩", "第 __ 版", "第 __ 批", "__ 人 / __ 组", "□在办  □已归档"],
            ["202__ 届", "第 2 次毕业论文答辩", "第 __ 版", "第 __ 批", "__ 人 / __ 组", "□在办  □已归档"],
        ],
        col_widths_cm=[1.9, 4.4, 2.2, 2.2, 3.1, 4.2],
        font_pt=8.8,
    )
    _add_para(
        doc,
        "移交项目总数：_____ 个   ｜   尚未完结事项说明：________________________________________________________",
        size_pt=9.2,
        space_before=3,
        space_after=4,
    )

    _add_para(doc, "三、接收人离线复核清单（请逐项勾选，全部确认无误后再通知原负责人归档清理）", size_pt=10.2, bold=True, space_before=2, space_after=2)
    checks = [
        "□ 1. 核对校验与恢复：在接收电脑离线打开“答辩助手 → 历届项目 → 验包 / 换机恢复”，选中交接包，确认所有文件 SHA-256 校验通过并恢复到本机新文件夹。",
        "□ 2. 脱离介质重开验证：安全弹出 U 盘或移走交接包后，重新打开恢复后的全部项目，确认版本号、学生总数、分组明细与父子关联状态（已关联）准确无误。",
        "□ 3. 核对结果与授权：打开各项目“答辩结果”页，核对原始意见来源份数、已授权公开人数与下一轮参加人数，确认未授权学生未被误导公开。",
        "□ 4. 试建新一届空项目：使用“沿用新建”或“仅交规则”建立下一届项目，确认新项目学生名单为 0 人、无历史结果残留，且旧届原文件未被改动。",
        "□ 5. 人员与专业调整确认：若新学年增减专业（如新增财务会计教育）或变动教师名单，仅在新届项目“教师与教室 → 专业管理/教师名单”中修改，往届项目保持归档只读。",
        "□ 6. 原件保留确认：在以上 5 项全部确认通过前，交接人必须完整保留原电脑项目与交接备份介质，切勿提前删除。",
    ]
    for item in checks:
        _add_para(doc, item, size_pt=9.0, space_after=2.0, line_spacing=1.15)

    _add_para(
        doc,
        "交接人签字：____________  日期：202__年__月__日   ｜   接收人签字：____________  日期：202__年__月__日",
        size_pt=9.5,
        space_before=6,
        space_after=0,
    )

    docx_p = DOCS_DIR / "年度交接单.docx"
    doc.save(docx_p)
    pdf_p = _convert_docx_to_pdf(docx_p)
    return docx_p, pdf_p


def build_teacher_manual() -> tuple[Path, Path]:
    """完整图文《教师手册》(.docx + 可检索 .pdf)，仿宋 + Times New Roman，含目录、页码、三线表与实机截图。"""
    doc = Document()
    _configure_doc(doc, margin_cm=2.2, top_cm=2.2, bottom_cm=2.2, add_footer_page_num=True)

    # 封面标题区
    _add_para(doc, "答辩助手", size_pt=24, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_before=18, space_after=4)
    _add_para(doc, "教师离线使用手册（本地内部测试版）", size_pt=16, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10)
    icon_p = SHOT_DIR / "01_macos_resolved_app_icon.png"
    if icon_p.is_file():
        p_ic = doc.add_paragraph()
        p_ic.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_ic.add_run().add_picture(str(icon_p), width=Cm(2.6))
    _add_para(
        doc,
        f"对应软件构建编号：{BUILD_ID}（正式名称：答辩助手，图标：C 款，界面：E 方案）\n"
        "面向对象：学院答辩组织教师与教务接手老师（无需编程基础、无需安装 Python、无需登录账号、全程离线使用）",
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=8,
        space_after=14,
        color=(70, 70, 70),
    )

    # 目录页
    _add_para(doc, "目  录", size_pt=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_before=6, space_after=8)
    toc_items = [
        "一、开始之前：适用电脑、安装方式与两次保存原则",
        "二、新建项目与沿用上届配置",
        "三、专业管理与单向替代规则",
        "四、教师名单、组长资格、预备教师与秘书助理",
        "五、学生名单导入与常见拦截说明",
        "六、自动排组、手动微调、独立检查与保存重开",
        "七、材料分发与“材料发给谁”安全对照表",
        "八、答辩结果核对、公开授权与二次答辩流转",
        "九、归档只读、年度交接与换机恢复",
        "十、出错怎么办（15 类常见问题安全排查表）",
        "十一、用虚构练习包独立走通一次完整答辩",
    ]
    for t in toc_items:
        _add_para(doc, t, size_pt=11, space_after=4, line_spacing=1.3)
    doc.add_page_break()

    # 一、开始之前
    _add_para(doc, "一、开始之前：适用电脑、安装方式与两次保存原则", size_pt=14, bold=True, space_before=4, space_after=6, keep_with_next=True)
    _add_para(
        doc,
        "“答辩助手”是一款专为学院毕业论文开题与毕业答辩组织工作设计的本地离线桌面软件。所有数据均存放在您自己选择的本地文件夹中，"
        "不需要连接外网，不需要安装 Python，也不需要注册或登录任何账号。",
    )
    _add_three_line_table(
        doc,
        ["电脑平台", "当前测试状态", "启动方式与差异说明"],
        [
            ["Apple 芯片 Mac\n（macOS arm64）", "已在本机完成离线打包与自检（仅临时签名，未公证）", "解压 zip 后双击“答辩助手.app”。快捷撤销为 Cmd+Z。换到另一台 Mac 首次打开若遇系统安全提示，请在“系统设置 → 隐私与安全性”确认，不要关闭系统保护。"],
            ["Windows 11 / Win10 22H2\n（64 位标准用户）", "构建脚本与验收工具已就绪，尚待 Windows 真机构建实测", "真机验收通过后将提供免管理员安装程序与便携目录版，快捷撤销为 Ctrl+Z，支持随包离线 WebView2 组件。未完成真机实测前请暂勿用于正式工作。"],
        ],
        col_widths_cm=[4.0, 4.2, 8.4],
        font_pt=9.5,
    )
    _add_labeled_item(doc, "1. 必须分清的“两次保存”：", "（1）分组保存：在“分组”页完成自动排组或手动调组并通过“独立检查”后，点右上角“保存”，生成一个只读分组版本（第 1 版、第 2 版…）；（2）结果批次保存：在“答辩结果”页收集意见、确认结论/公开授权/下轮去向后，点“保存批次”，生成绑定在当前分组版本上的结果批次。修改结果草稿不会覆盖已保存的分组版本。")
    _add_labeled_item(doc, "2. 软件更新与卸载安全：", "本软件把程序目录按只读处理，您的 .defense 项目、交接备份包与导出表格全部存在您自己指定的文件夹中，升级或卸载软件绝不会删除这些文件。")
    _add_figure(doc, SHOT_DIR / "02_packaged_home_1366x768.png", "图 1  答辩助手离线启动主页（窗口标题与主标题均为“答辩助手”）")

    # 二、新建项目与沿用上届
    _add_para(doc, "二、新建项目与沿用上届配置", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_labeled_item(doc, "准备材料：", "明确本届年份（如 2027 届）、答辩阶段（开题答辩 / 毕业论文答辩）、第几次（第 1 次 / 第 2 次）以及一个容易找到的新建本地文件夹。")
    _add_labeled_item(doc, "点击顺序：", "① 全新建立：点击左侧或主页“新建项目”，填写标题、届别、阶段、次数与组数，选择保存位置创建 .defense 文件；② 沿用上届：在“历届项目”选中上届已保存项目点“沿用新建”，可分别独立勾选“带入教师名单”“带入教室配置”，新项目学生名单自动为空；③ 仅规则新建：使用上届导出的“仅交规则”JSON 文件建立空名单新届。")
    _add_labeled_item(doc, "成功标志：", "顶部标题栏显示新项目名称，且原有往届 .defense 文件完全不受改动。若选错阶段或次数，请重新创建，不要在旧项目上直接覆盖。")

    # 三、专业管理
    _add_para(doc, "三、专业管理与单向替代规则", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_para(
        doc,
        "学院所有专业名称、简称、导入别名及互换替代关系均按届次独立保存，支持随时新增（如新增财务会计教育）、修改或停用已有专业，"
        "不会影响往届历史项目。默认内置学院 6 个初始专业及其合规替代关系如下：",
    )
    _add_three_line_table(
        doc,
        ["学生主专业", "允许匹配评委专业（按优先顺位）", "特别约束"],
        [
            ["经济与金融", "1. 经济与金融（本专业）  2. 商务经济学（双向）  3. 税收学（双向）", "禁止通过间接关系推导出新替代关系"],
            ["商务经济学", "1. 商务经济学（本专业）  2. 经济与金融（双向）", "不能反向借用电子商务教师"],
            ["税收学", "1. 税收学（本专业）  2. 经济与金融（双向）", "未配置专业不得自动互换"],
            ["物流管理", "1. 物流管理（本专业）  2. 供应链管理（双向）", "每组至少 2 名不同教师匹配主专业范围"],
            ["供应链管理", "1. 供应链管理（本专业）  2. 物流管理（双向）", "纯单专业组 3 名评委均须符合该专业范围"],
            ["电子商务", "1. 电子商务（本专业）  2. 商务经济学（单向顺位借用）", "仅缺电商教师时顺位借用商经"],
        ],
        col_widths_cm=[3.2, 7.6, 5.8],
        font_pt=9.3,
    )
    _add_figure(doc, SHOT_DIR / "04_majors_and_rules_1366x768.png", "图 2  教师与教室 → 专业管理（动态专业目录与有向替代关系）")

    # 四、教师名单与秘书助理
    _add_para(doc, "四、教师名单、组长资格、预备教师与秘书助理", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_labeled_item(doc, "1. 教师逐行录入与 6 列模板批量粘贴：", "进“教师与教室 → 教师名单”，可点击“新增教师”或行尾“编辑”逐人填写（支持多选所属专业、切换组长资格与参评身份），也可按《空白模板-教师名单与资格导入.xlsx》填好标准 6 列（教师编号｜教师姓名｜所属专业｜职称｜可任组长｜参评状态：正式/预备/不参评），在 Excel/WPS 中全选复制后点击“粘贴批量录入”一键校验导入。若同批存在重复教师编号（含完全相同行）、误贴旧版 7 列（正式参评/预备教师分列）或第 6 列留空/填“是/否”，软件会整批拦截并指出具体行号与冲突字段；涉及已有教师更名或正式/预备/不参评身份切换时，系统会先弹出核对清单确认后再写入，并准确提示新增、更新与未变化人数。不带表头直接粘贴数据时，首行包含“预备教师”“正式参评”“工号001”等字样也会按正常记录完整保留并参与校验，不会被误当表头跳过。")
    _add_figure(doc, SHOT_DIR / "ui_e2e_03_teacher_edit_modal.png", "图 2b  新增 / 编辑教师弹窗（支持多专业勾选、组长资格开关与正式/预备/不参评身份）")
    _add_labeled_item(doc, "2. 正式评委、组长资格与预备教师：", "只有参评状态为“正式”的教师才会参与排组；每组固定安排 1 名组长 + 2 名组员（组长从开启“具有组长资格”的正式教师中选出，具备资格不代表必须任组长）。“预备”教师单独管理，绝不会在正式教师不足时自动顶替补位；“不参评”教师不参与本场排组。")
    _add_labeled_item(doc, "3. 教师特殊限制：", "在“特殊限制”页可点击“添加限制”或对已有条目点“编辑/取消”，设置 4 类硬限制：必须同组、禁止同组、只能任组员、必须任组长。若限制自相矛盾（如两名必须任组长者又被设必须同组），软件会直接说明具体矛盾，绝不私自放宽。")
    _add_labeled_item(doc, "4. 答辩秘书与答辩助理：", "在“分组”页点击任意一组展开详情，可手动填写该组“答辩秘书”与“答辩助理”（允许留空，不占 3 名评委名额，保存与导出均自动保留）。")

    # 五、学生名单导入
    _add_para(doc, "五、学生名单导入与常见拦截说明", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_labeled_item(doc, "点击顺序：", "进“学生名单 → 导入 Excel”（或“粘贴导入”），选择符合《空白模板-学生名单导入.xlsx》结构的名单，仔细核对预览窗口中的有效人数、前导零学号、重复学号、缺失项及导师匹配结果，确认无误后再点“确认导入”。")
    _add_labeled_item(doc, "安全保护：", "（1）在学生入口误选教师分组表时，软件会自动识别并拦截，绝不会清空原有学生；（2）导师为空或存在同名导师时，必须核对并明确选择对应教师编号后才能生效，防止导师回避失效；（3）粘贴内容改动后旧预览自动失效，需重新生成预览。")

    # 六、自动排组与手动微调
    _add_para(doc, "六、自动排组、手动微调、独立检查与保存重开", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_para(
        doc,
        "自动排组严格区分“不可突破的硬性红线”与“尽量优化的软性目标”："
        "（1）硬性红线：指导教师绝对不能评审自己指导的学生；每组 3 名评委均须满足主专业及混组专业匹配要求；不得超过各组容量与老师设定的“各组最多相差人数”；不得移动已锁定学生；不得违反教师特殊限制。"
        "（2）四级优化顺序：第一，各组人数尽量均衡；第二，同班学生尽量分在一起（按实际人数可能拆分，不保证绝对不拆）；第三，同专业尽量集中；第四，尽量避免学生在上一轮的答辩组长再次担任本轮组长（原组长任普通组员完全合规，历史回避属于软性目标）。"
        "本软件不预设分数线、补答资格或职称准入标准，全部由学院老师按实际情况掌握。",
    )
    _add_figure(doc, SHOT_DIR / "03_packaged_519_demo_1366x768.png", "图 3  分组列表工作区（519 人 15 组模拟，支持一键规则设置与自动排组）")
    _add_labeled_item(doc, "手动微调步骤：", "在“学生名单”或“分组详情”中对单个学生选择换组、与另一学生互换，或拖拽到目标组/目标学生；所有手动调整必须先看“影响预览”（展示人数变化、主专业与评委专业合规状态及历史组长软提示），确认无硬冲突后再点“确认调整”。调整支持随时“锁定/解锁”及多步“撤销/重做”。")
    _add_figure(doc, SHOT_DIR / "06_manual_swap_003_007_1366x768.png", "图 4  手动互换影响预览浮层（虚构练习 003 与 007 合法互换）")
    _add_labeled_item(doc, "保存与重开核对：", "完成排组或手调后，先点击“独立检查”确认全部硬规则通过，再点右上角“保存”并填写简短备注。建议保存后关闭软件再重新打开，抽查刚调整过的学生学号前导零、锁定标记与组别是否完全一致。")

    # 七、材料分发与材料发给谁
    _add_para(doc, "七、材料分发与“材料发给谁”安全对照表", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_para(
        doc,
        "进“导出材料”前，请先确认顶部显示“绑定已保存第 X 版 · 独立校验通过”。软件所有表格均严格来自同一个已保存版本，且绝不会自动向外部发送邮件或群消息，请老师导出后按对象人工核对再分发：",
    )
    _add_three_line_table(
        doc,
        ["材料名称", "主要用途与允许字段", "发给谁 / 严禁发给谁"],
        [
            ["学生快查表 / 学生分组版", "供学生查询本人组别、教室与基本分组信息（不含成绩、意见与内部备注）", "可发给学生；严禁用内部总表代替学生版"],
            ["教师快查表 / 教师分组总览", "供答辩教师核对本人组别、角色（组长/组员）、教室、秘书与本组人数，预备教师单列", "发给参评教师与教务；不要发给学生"],
            ["现场签到表（开题/毕业/助理）", "供答辩现场纸质打印签字使用，签到栏留空", "发给各组答辩秘书/助理现场打印"],
            ["答辩意见表", "供各组记录现场评议结论与修改意见", "发给答辩组长与答辩秘书"],
            ["已获准答辩结果查询表", "仅导出“已确认且老师明确勾选允许公开”的学生最终结论与公开备注，内部备注物理排除", "可按学院流程发布；未授权学生绝不会出现结论"],
            ["内部教师查询表（带公式）", "供学院教务在本地单机按教师姓名快速自查（C4 输入，C6:C13 自动显示）", "仅限教务内部单机自查；不要外发"],
            ["完整交接包（含 .defense）", "含全部历史版本、结果意见与完整人员信息（未加密）", "仅限有权接手工作的学院老师；严禁外传或上传公网"],
        ],
        col_widths_cm=[4.2, 6.8, 5.6],
        font_pt=9.0,
    )
    _add_labeled_item(doc, "务必区分三个状态：", "（1）空白：该生尚未录入意见或结论，系统绝不自动判定为通过或不通过；（2）未授权：老师已录入或确认结论，但尚未允许向学生公开，无法导出至学生结果查询表；（3）待定：老师尚未决定该生是否参加下一轮答辩，创建下一轮时不会自动带入。")
    _add_labeled_item(doc, "发布前 5 项必查清单：", "① 核对导出文件顶部届别、阶段、次数与最新保存版本号一致；② 抽查刚手动调组学生的组别在总表、签到表、学生版、教师版四表一致；③ 核对学号前导零与同名学生未混淆；④ 确认发给学生的表格不含内部备注、成绩或未授权结论；⑤ 正式打印前请在本机 Excel/WPS 打开预览 A4 分页。")
    _add_figure(doc, SHOT_DIR / "07_export_materials_1366x768.png", "图 5  导出材料页（按使用对象分类勾选，自动绑定已保存版本号）")

    # 八、答辩结果与二次答辩
    _add_para(doc, "八、答辩结果核对、公开授权与二次答辩流转", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_labeled_item(doc, "点击顺序：", "进“答辩结果”页 → 点“收集结果”导入一份或多份 Excel/粘贴意见表（原始意见与最终决定独立保存，互不覆盖）→ 优先看“需核对”标签页处理多来源结论差异、空白结论与备注差异 → 逐人或勾选批量确认“最终结论”“是否允许公开”“是否参加下一轮” → 点“保存批次”。")
    _add_labeled_item(doc, "创建下一轮：", "保存结果批次后点“创建下一轮”，核对精确的参加人数与学号列表，选择新项目保存路径与组数并勾选关联上轮组长历史。若下一轮人数为 0，软件会拒绝创建空项目。原第一轮项目的分组与结果不受任何改动。")
    _add_figure(doc, SHOT_DIR / "05_results_diff_review_1366x768.png", "图 6  答辩结果页（自动高亮 8 条结论差异、1 条空白结论与 1 条单独备注差异）")

    # 九、归档与年度交接
    _add_para(doc, "九、归档只读、年度交接与换机恢复", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_labeled_item(doc, "归档只读：", "某届答辩全部结束后，在“历届项目”点击“归档”，该项目自动进入只读保护状态，防止误点改动或覆写；“移出列表”仅从索引隐藏，绝不删除磁盘上的 .defense 原文件。")
    _add_labeled_item(doc, "换机恢复：", "在接手老师电脑上离线打开“答辩助手 → 历届项目 → 验包 / 换机恢复”，选中交接包与新工作文件夹。恢复后请移走 U 盘/备份介质，重新打开每个项目并核对版本号与父子关联。详细签核步骤请直接打印《年度交接单.pdf》使用。")

    # 十、出错怎么办
    _add_para(doc, "十、出错怎么办（15 类常见问题安全排查表）", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_para(doc, "遇错时请遵循三条安全原则：不删除原文件、不关闭系统安全防护、不强行覆盖已有文件。按现象对照下表安全处理：")
    _add_three_line_table(
        doc,
        ["现象 / 报错提示", "可能原因", "安全处理步骤与复核方法"],
        [
            ["1. 错选教师分组表导入学生", "在学生入口误选了教师表", "软件已拦截且未清空原学生；关闭弹窗，改选正确的学生名单表重新导入并核对人数。"],
            ["2. 提示学号重复", "名单中同一学号出现多行", "回到原 Excel 副本核查是否误填或重录，修正后再导入；切勿直接删库。"],
            ["3. 学号前导零丢失", "在外部表格被转成了数字格式", "使用《空白模板-学生名单导入.xlsx》并将学号列设为文本格式粘贴，导入预览确认 0 开头完整保留。"],
            ["4. 提示同名导师待确认", "学院有两位同名指导老师", "在导入预览中按“教师编号”逐一指定对应导师后再点确认，防止导师回避失效。"],
            ["5. 提示学生/教师缺少专业", "专业名与目录不匹配或未填", "进“教师与教室 → 专业管理”核对专业名称或添加导入别名，再重新导入。"],
            ["6. 正式教师或组长资格不足", "正式人数 < 组数×3 或组长数 < 组数", "进“教师名单”将对应教师身份改为“正式”或补开组长资格，或调小答辩组数（预备教师不会自动顶替）。"],
            ["6b. 粘贴教师名单被提示列数错误", "误用旧版 7 列（正式参评/预备教师分列）或第 6 列留空/填是/否", "改用最新 6 列《空白模板-教师名单与资格导入.xlsx》，第 6 列明确填写：正式 / 预备 / 不参评 后重新复制粘贴。"],
            ["7. 提示限时未求出（unknown）", "规模较大或约束紧，8 秒未搜完", "不代表一定无解；先点击重试，或先固定教师分组再排学生，切勿取消导师回避。"],
            ["8. 提示确实无解（infeasible）", "存在数学硬冲突（如 58 人极差设 0）", "按具体原因放宽“各组最多相差人数”或核查矛盾的“必须同组/禁止同组”限制。"],
            ["9. 历史来源阶段/次数冲突", "误把不同届/不同阶段文件混导", "取消本次导入，先确认历史来源对应哪一届、开题还是毕业、第几次，再按正确来源导入。"],
            ["10. 多窗口提示版本过期/已归档", "另一窗口已保存新版、撤权或归档", "停止当前导出/建下轮；先保护未存草稿，重新打开最新保存版本后再操作。"],
            ["11. 提示结果草稿未保存", "答辩结果有改动尚未点“保存批次”", "切勿强行放弃；先点“保存批次”落盘，再切换项目、保存分组或恢复历史。"],
            ["12. 提示目标文件重名拒绝覆盖", "所选位置已有同名 .defense 或 .xlsx", "换一个新文件名或新建空文件夹保存，保护原文件不被误覆盖。"],
            ["13. 验包提示备份损坏/缺文件", "拷贝 U 盘中断或文件被改动", "立即停止恢复，向交接人索取原机完整备份重新拷贝后再次验包。"],
            ["14. 恢复后内容或版本不符", "选错了旧备份包或同号分叉副本", "在“历届项目”核对分叉标记与版本号，切勿覆盖原件，与交接人核实最新份后再恢复。"],
            ["15. 启动报错缺少 layouts.json / web", "安装包解压不全或程序目录被误删文件", "重新完整解压官方内部测试压缩包，不要零散拷贝单个文件。"],
        ],
        col_widths_cm=[4.2, 4.4, 8.0],
        font_pt=8.8,
    )

    # 十一、虚构练习指引
    _add_para(doc, "十一、用虚构练习包独立走通一次完整答辩", size_pt=14, bold=True, space_before=8, space_after=6, keep_with_next=True)
    _add_para(
        doc,
        "本资料包“虚构练习/”目录已内置 12 人手动调组项目、58 人混合专业项目、配套学生表、误选演练教师表、两份有差异的意见表、"
        "仅规则示例与《虚构练习-预期结果核对单.txt》。请按以下顺序独立演练，每一步对照核对单检查结果：",
    )
    _add_para(
        doc,
        "① 打开 12 人练习项目，试把 005 移入 G01（应被拦截），再把 003 与 007 互换并保存重开；"
        "② 打开 58 人练习项目，先故意在学生入口误选教师表验证被拦，再导入正确 58 人学生表；"
        "③ 导出学生快查表与教师快查表核对人数与前导零；"
        "④ 在答辩结果页先后导入意见表 A 与意见表 B，核对 8 条结论差异、1 条空白、1 条备注差异，练习授权公开与创建下一轮；"
        "⑤ 导出完整交接包并在新目录恢复，再试“仅交规则”建立 2028 届空名单项目。",
    )

    docx_p = DOCS_DIR / "教师手册.docx"
    doc.save(docx_p)
    pdf_p = _convert_docx_to_pdf(docx_p)
    return docx_p, pdf_p


def verify_and_render_pdfs(paths: dict[str, Path]) -> dict[str, dict]:
    PDF_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    stats: dict[str, dict] = {}
    for key, pdf_p in paths.items():
        pdf = fitz.open(str(pdf_p))
        page_count = pdf.page_count
        full_text = "\n".join(page.get_text("text") for page in pdf)
        assert len(full_text.strip()) > 100, f"{pdf_p.name} 不可检索或文字过少"
        # 绝不允许私人路径落入任何教师 PDF
        import os as _os
        _home = _os.environ.get("HOME", "")
        assert (not _home) or (_home not in full_text), f"{pdf_p.name} 泄露了开发机路径！"
        rendered: list[str] = []
        # 渲染首末页与关键页供目视检查
        sample_pages = sorted(set([0, min(1, page_count - 1), page_count - 1]))
        for idx in sample_pages:
            pix = pdf[idx].get_pixmap(dpi=150)
            out_png = PDF_PREVIEW_DIR / f"{key}_p{idx + 1}.png"
            pix.save(str(out_png))
            rendered.append(out_png.name)
        pdf.close()
        stats[key] = {
            "pdf": pdf_p.name,
            "pages": page_count,
            "text_chars": len(full_text),
            "size_kb": round(pdf_p.stat().st_size / 1024, 1),
            "preview_pngs": rendered,
        }
    # 强门禁：一页速查与年度交接单必须严格 1 页 A4
    assert stats["quick_card"]["pages"] == 1, f"一页速查超页：{stats['quick_card']}"
    assert stats["handover_sheet"]["pages"] == 1, f"年度交接单超页：{stats['handover_sheet']}"
    return stats


def main() -> int:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    readme = write_readme_txt()
    qc_docx, qc_pdf = build_quick_card()
    ho_docx, ho_pdf = build_annual_handover_sheet()
    mn_docx, mn_pdf = build_teacher_manual()

    pdf_stats = verify_and_render_pdfs(
        {
            "quick_card": qc_pdf,
            "handover_sheet": ho_pdf,
            "teacher_manual": mn_pdf,
        }
    )
    print(
        json.dumps(
            {
                "ok": True,
                "readme": str(readme),
                "pdf_stats": pdf_stats,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
