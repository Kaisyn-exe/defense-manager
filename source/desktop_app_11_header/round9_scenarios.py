"""第九轮（ROUND-09）固定随机种子虚构场景生成器（纯离线、零真实学生资料）。

固定随机种子：ROUND9_SEED = 20270909
提供：
- 1000 人 30 组 / 2000 人 60 组大规模合成场景（支持固定评委与联合排组两种模式）；
- 24 人 2 组毕业二次答辩场景；
- 小样本（9 人 3 组）可暴力穷举对照场景（用于验收项 23 四级优先级对比）；
- 异常导入 Excel 生成器（验收项 12：重复号、空学号、同名不同号、长编号、公式、序号空位）。
"""

from __future__ import annotations

from pathlib import Path
import random
from typing import Any

import openpyxl

from .college_rules.models import (
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    RuleSettings,
    StudentExtDef,
    TeacherDef,
    create_default_majors,
)
from .college_rules.validator import validate_college_assignment

ROUND9_SEED = 20270909


def build_large_synthetic_scenario(
    n_students: int,
    *,
    seed: int = ROUND9_SEED,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], CollegeRulesConfig]:
    """构造 1000 人 30 组或 2000 人 60 组的可行合成场景（同时支持固定评委与联合排组）。"""
    if n_students not in (1000, 2000):
        raise ValueError(f"仅支持 1000 或 2000 规模，收到：{n_students}")
    rng = random.Random(seed + n_students)
    k = 30 if n_students == 1000 else 60
    majors = create_default_majors()
    groups: list[dict[str, Any]] = []
    students: list[dict[str, Any]] = []
    teachers: list[TeacherDef] = []
    gx: dict[str, GroupExtDef] = {}
    sx: dict[str, StudentExtDef] = {}
    witness: dict[str, str] = {}

    for i in range(k):
        gid = f"G{i + 1:03d}"
        mid = f"M{i % 6 + 1:02d}"
        panel = [f"T{i * 3 + j:03d}" for j in (1, 2, 3)]
        for j, tid in enumerate(panel):
            teachers.append(
                TeacherDef(
                    id=tid,
                    name=f"虚构教师{tid}",
                    major_ids=[mid],
                    title="教授" if j == 0 else "讲师",
                    can_chair=(j == 0),
                    status="formal",
                )
            )
        gx[gid] = GroupExtDef(group_id=gid, chair_id=panel[0], member_ids=panel[1:])
        groups.append({"id": gid, "room": f"X{i + 1:03d}", "capacity": 35, "teachers": list(panel)})
        cnt = n_students // k + (1 if i < n_students % k else 0)
        for j in range(cnt):
            sid = f"{len(students) + 1:06d}"
            # 导师取自其他组，确保必然存在可行解
            adv_group_idx = (i + 6 + (j % 3)) % k
            if adv_group_idx == i:
                adv_group_idx = (i + 1) % k
            adv = f"T{adv_group_idx * 3 + 1 + (j % 3):03d}"
            name = "虚构同名生" if j == 0 else f"虚构生{sid}"
            students.append({"id": sid, "name": name, "advisor": adv})
            sx[sid] = StudentExtDef(student_id=sid, class_name=f"虚构班{gid}", major_id=mid)
            witness[sid] = gid

    # 打乱学生输入顺序检验算法顺序无关性
    rng.shuffle(students)
    cfg = CollegeRulesConfig(
        college_mode=True,
        majors=majors,
        teachers=teachers,
        constraints=[],
        group_ext=gx,
        student_ext=sx,
        rule_settings=RuleSettings(max_size_diff=1),
        history_link=HistoryLinkConfig(checked=False),
    )
    v = validate_college_assignment(cfg, groups, students, witness)
    if not v["ok"]:
        raise RuntimeError(f"合成 {n_students} 人场景见证解未通过校验：{v}")
    return groups, students, cfg


def build_graduation_second_24_scenario(
    *,
    prior_chair_map: dict[str, str] | None = None,
) -> tuple[dict[str, Any], CollegeRulesConfig]:
    """构造验收项 07：24 人 2 组毕业二次答辩虚构项目（可行配置得到 12、12）。"""
    majors = create_default_majors()
    # 6 位正式教师（2 组，各 3 人，覆盖 M01 与 M04）+ 1 位预备教师
    teachers = [
        TeacherDef(id="GT01", name="毕二评委甲1", major_ids=["M01"], title="教授", can_chair=True, status="formal"),
        TeacherDef(id="GT02", name="毕二评委甲2", major_ids=["M01"], title="副教授", can_chair=True, status="formal"),
        TeacherDef(id="GT03", name="毕二评委甲3", major_ids=["M01", "M02"], title="讲师", can_chair=False, status="formal"),
        TeacherDef(id="GT04", name="毕二评委乙1", major_ids=["M04"], title="教授", can_chair=True, status="formal"),
        TeacherDef(id="GT05", name="毕二评委乙2", major_ids=["M04"], title="副教授", can_chair=True, status="formal"),
        TeacherDef(id="GT06", name="毕二评委乙3", major_ids=["M04", "M05"], title="讲师", can_chair=False, status="formal"),
        TeacherDef(id="GT99", name="毕二预备师", major_ids=["M01", "M04"], title="讲师", can_chair=False, status="reserve"),
    ]
    groups = [
        {"id": "G01", "room": "B301", "capacity": 14, "teachers": ["GT01", "GT02", "GT03"]},
        {"id": "G02", "room": "B302", "capacity": 14, "teachers": ["GT04", "GT05", "GT06"]},
    ]
    gx = {
        "G01": GroupExtDef(group_id="G01", chair_id="GT01", member_ids=["GT02", "GT03"]),
        "G02": GroupExtDef(group_id="G02", chair_id="GT04", member_ids=["GT05", "GT06"]),
    }
    students: list[dict[str, Any]] = []
    sx: dict[str, StudentExtDef] = {}
    for i in range(1, 25):
        sid = f"0024{i:02d}"
        is_m1 = i <= 12
        mid = "M01" if is_m1 else "M04"
        cls = "2024经金1班" if is_m1 else "2024物流1班"
        # 导师选对侧组教师，保证不撞导师
        adv = "GT04" if is_m1 else "GT01"
        students.append({"id": sid, "name": f"虚构毕二生{i:02d}", "advisor": adv})
        sx[sid] = StudentExtDef(student_id=sid, class_name=cls, major_id=mid)

    hlink = (
        HistoryLinkConfig(
            checked=True,
            source_cohort=2027,
            source_stage="defense",
            source_round=1,
            source_label="2027届第1次毕业论文答辩",
            chair_by_student=dict(prior_chair_map),
        )
        if prior_chair_map
        else HistoryLinkConfig(checked=False)
    )
    cfg = CollegeRulesConfig(
        college_mode=True,
        majors=majors,
        teachers=teachers,
        constraints=[],
        group_ext=gx,
        student_ext=sx,
        rule_settings=RuleSettings(max_size_diff=0),
        history_link=hlink,
    )
    snapshot = {
        "schema": 1,
        "meta": {
            "title": "2027届第2次毕业论文答辩（虚构24人）",
            "cohort": 2027,
            "stage": "defense",
            "round": 2,
        },
        "input": {
            "groups": groups,
            "students": students,
            "previous": {},
        },
        "result": None,
    }
    return snapshot, cfg


def build_small_enumerable_scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]], CollegeRulesConfig]:
    """构造验收项 23：小样本（9 人 3 组 9 教师）可穷举全部合法分配，验证四级优化优先级。

    - 3 个组（每组容量 4，max_size_diff=1，理论最小极差 0 即 3/3/3）；
    - G01/G02 主专业 M01，G03 主专业 M04；
    - 3 个班级：C1(M01, 3人)、C2(M01, 3人)、C3(M04, 3人)；
    - 历史组长关联指向 GT01（G01 组长）曾任 C1 全班的历史组长，用于测试“在不破坏人数均衡与同班的前提下，
      优先把 C1 分配给 G02 或在 G01 内换组长以避免历史组长重复”。
    """
    majors = create_default_majors()
    teachers = [
        TeacherDef(id="ST01", name="小样师1", major_ids=["M01"], can_chair=True, status="formal"),
        TeacherDef(id="ST02", name="小样师2", major_ids=["M01"], can_chair=False, status="formal"),
        TeacherDef(id="ST03", name="小样师3", major_ids=["M01"], can_chair=False, status="formal"),
        TeacherDef(id="ST04", name="小样师4", major_ids=["M01"], can_chair=True, status="formal"),
        TeacherDef(id="ST05", name="小样师5", major_ids=["M01"], can_chair=False, status="formal"),
        TeacherDef(id="ST06", name="小样师6", major_ids=["M01"], can_chair=False, status="formal"),
        TeacherDef(id="ST07", name="小样师7", major_ids=["M04"], can_chair=True, status="formal"),
        TeacherDef(id="ST08", name="小样师8", major_ids=["M04"], can_chair=False, status="formal"),
        TeacherDef(id="ST09", name="小样师9", major_ids=["M04"], can_chair=False, status="formal"),
    ]
    groups = [
        {"id": "G01", "room": "S101", "capacity": 4, "teachers": ["ST01", "ST02", "ST03"]},
        {"id": "G02", "room": "S102", "capacity": 4, "teachers": ["ST04", "ST05", "ST06"]},
        {"id": "G03", "room": "S103", "capacity": 4, "teachers": ["ST07", "ST08", "ST09"]},
    ]
    gx = {
        "G01": GroupExtDef(group_id="G01", chair_id="ST01", member_ids=["ST02", "ST03"]),
        "G02": GroupExtDef(group_id="G02", chair_id="ST04", member_ids=["ST05", "ST06"]),
        "G03": GroupExtDef(group_id="G03", chair_id="ST07", member_ids=["ST08", "ST09"]),
    }
    students = [
        {"id": "0001", "name": "小样A1", "advisor": "ST07"},
        {"id": "0002", "name": "小样A2", "advisor": "ST08"},
        {"id": "0003", "name": "小样A3", "advisor": "ST09"},
        {"id": "0004", "name": "小样B1", "advisor": "ST07"},
        {"id": "0005", "name": "小样B2", "advisor": "ST08"},
        {"id": "0006", "name": "小样B3", "advisor": "ST09"},
        {"id": "0007", "name": "小样C1", "advisor": "ST01"},
        {"id": "0008", "name": "小样C2", "advisor": "ST02"},
        {"id": "0009", "name": "小样C3", "advisor": "ST04"},
    ]
    sx = {
        "0001": StudentExtDef(student_id="0001", class_name="C1", major_id="M01"),
        "0002": StudentExtDef(student_id="0002", class_name="C1", major_id="M01"),
        "0003": StudentExtDef(student_id="0003", class_name="C1", major_id="M01"),
        "0004": StudentExtDef(student_id="0004", class_name="C2", major_id="M01"),
        "0005": StudentExtDef(student_id="0005", class_name="C2", major_id="M01"),
        "0006": StudentExtDef(student_id="0006", class_name="C2", major_id="M01"),
        "0007": StudentExtDef(student_id="0007", class_name="C3", major_id="M04"),
        "0008": StudentExtDef(student_id="0008", class_name="C3", major_id="M04"),
        "0009": StudentExtDef(student_id="0009", class_name="C3", major_id="M04"),
    }
    cfg = CollegeRulesConfig(
        college_mode=True,
        majors=majors,
        teachers=teachers,
        constraints=[],
        group_ext=gx,
        student_ext=sx,
        rule_settings=RuleSettings(max_size_diff=1),
        history_link=HistoryLinkConfig(
            checked=True,
            source_cohort=2027,
            source_stage="proposal",
            source_round=1,
            source_label="小样历史",
            chair_by_student={"0001": "ST01", "0002": "ST01", "0003": "ST01"},
        ),
    )
    return groups, students, cfg


def write_edge_students_xlsx(out_path: Path, *, include_errors: bool) -> Path:
    """构造验收项 12：含重复号/空学号/同名不同号/长编号/公式/序号空位的测试 Excel。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "学生名单"
    ws.append(["序号", "学号", "姓名", "班级", "专业", "指导老师"])
    if include_errors:
        ws.append([1, "0001001", "虚构同名", "2024经金1班", "经济与金融", "模拟陈一"])
        ws.append([2, "0001001", "重复学号行", "2024经金1班", "经济与金融", "模拟陈二"])  # 重复号
        ws.append([3, "", "空学号行", "2024经金1班", "经济与金融", "模拟陈三"])  # 空学号
        ws.append([4, "0001004", "=SUM(1+1)公式单元格", "2024经金1班", "经济与金融", "模拟陈三"])  # 未缓存公式
        ws.append([5, "", "", "", "", ""])  # 仅有序号空位
        ws.append([6, "20240000000000012345", "虚构同名", "2024经金1班", "经济与金融", "模拟陈二"])
    else:
        ws.append([1, "0001001", "虚构同名", "2024经金1班", "经济与金融", "模拟陈一"])
        ws.append([2, "20240000000000012345", "虚构同名", "2024经金1班", "经济与金融", "模拟陈二"])
        ws.append([3, "0001003", "普通虚构生", "2024经金1班", "经济与金融", "模拟陈三"])
        ws.append([4, "", "", "", "", ""])  # 仅有序号空位，不计入人数
    wb.save(out_path)
    return out_path
