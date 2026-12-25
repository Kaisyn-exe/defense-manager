"""虚构模拟场景生成器（ROUND-04B V3）。

严禁包含任何真实学生、教师、联系方式或学院真实名单；
所有姓名均采用“虚构编号/模拟姓名”，班级与专业分布采用不均匀的真实化比例，
绝不把旧数据简单按专业或班级机械平均切分。
"""

from __future__ import annotations

from typing import Any

from .models import (
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    MajorDef,
    RuleSettings,
    StudentExtDef,
    TeacherConstraint,
    TeacherDef,
    create_default_majors,
)


def build_scenario_519_15_groups(
    *,
    with_history: bool = True,
    with_demo_constraints: bool = True,
) -> tuple[dict[str, Any], CollegeRulesConfig]:
    """构建虚构 519 名学生、13 个班级、6 个专业、15 个组、45 名正式教师 + 3 名预备教师。

    班级与专业人数刻意保持不均匀（符合真实高校分班），519 / 15 = 34 余 9（极差 1 时为 9 组 35 人 + 6 组 34 人）：
    - M01 经济与金融：3 个班（42 + 41 + 38 = 121 人）
    - M02 商务经济学：2 个班（44 + 40 = 84 人）
    - M03 税收学：2 个班（39 + 36 = 75 人）
    - M04 物流管理：2 个班（45 + 38 = 83 人）
    - M05 供应链管理：2 个班（43 + 37 = 80 人）
    - M06 电子商务：2 个班（41 + 35 = 76 人）
    合计：13 个班，121+84+75+83+80+76 = 519 名学生！
    """
    majors = create_default_majors()

    # 45 名正式教师（含多专业教师，且电商教师刻意偏紧以检验优先本专业、必要时借商经的规则）+ 3 名预备教师
    teacher_specs: list[tuple[str, str, list[str], str, bool, str]] = [
        # M01 经济与金融（10人，含跨商经/税收双专业）
        ("T001", "模拟陈一", ["M01"], "教授", True, "formal"),
        ("T002", "模拟陈二", ["M01", "M02"], "副教授", True, "formal"),
        ("T003", "模拟陈三", ["M01"], "副教授", True, "formal"),
        ("T004", "模拟陈四", ["M01", "M03"], "讲师", True, "formal"),
        ("T005", "模拟陈五", ["M01"], "讲师", False, "formal"),
        ("T006", "模拟陈六", ["M01"], "讲师", False, "formal"),
        ("T007", "模拟陈七", ["M01"], "副教授", True, "formal"),
        ("T008", "模拟陈八", ["M01"], "讲师", False, "formal"),
        ("T009", "模拟陈九", ["M01", "M02"], "讲师", False, "formal"),
        ("T010", "模拟陈十", ["M01"], "讲师", False, "formal"),
        # M02 商务经济学（9人）
        ("T011", "模拟林一", ["M02"], "教授", True, "formal"),
        ("T012", "模拟林二", ["M02", "M01"], "副教授", True, "formal"),
        ("T013", "模拟林三", ["M02"], "副教授", True, "formal"),
        ("T014", "模拟林四", ["M02"], "讲师", True, "formal"),
        ("T015", "模拟林五", ["M02"], "讲师", False, "formal"),
        ("T016", "模拟林六", ["M02"], "讲师", False, "formal"),
        ("T017", "模拟林七", ["M02"], "讲师", False, "formal"),
        ("T018", "模拟林八", ["M02"], "讲师", False, "formal"),
        ("T019", "模拟林九", ["M02"], "副教授", True, "formal"),
        # M03 税收学（6人）
        ("T020", "模拟周甲", ["M03"], "教授", True, "formal"),
        ("T021", "模拟周乙", ["M03", "M01"], "副教授", True, "formal"),
        ("T022", "模拟周丙", ["M03"], "副教授", True, "formal"),
        ("T023", "模拟周丁", ["M03"], "讲师", False, "formal"),
        ("T024", "模拟周戊", ["M03"], "讲师", False, "formal"),
        ("T025", "模拟周己", ["M03"], "讲师", False, "formal"),
        # M04 物流管理（7人）
        ("T026", "模拟吴甲", ["M04"], "教授", True, "formal"),
        ("T027", "模拟吴乙", ["M04", "M05"], "副教授", True, "formal"),
        ("T028", "模拟吴丙", ["M04"], "副教授", True, "formal"),
        ("T029", "模拟吴丁", ["M04"], "讲师", False, "formal"),
        ("T030", "模拟吴戊", ["M04"], "讲师", False, "formal"),
        ("T031", "模拟吴己", ["M04"], "讲师", False, "formal"),
        ("T032", "模拟吴庚", ["M04"], "讲师", False, "formal"),
        # M05 供应链管理（7人）
        ("T033", "模拟郑甲", ["M05"], "教授", True, "formal"),
        ("T034", "模拟郑乙", ["M05", "M04"], "副教授", True, "formal"),
        ("T035", "模拟郑丙", ["M05"], "副教授", True, "formal"),
        ("T036", "模拟郑丁", ["M05"], "讲师", False, "formal"),
        ("T037", "模拟郑戊", ["M05"], "讲师", False, "formal"),
        ("T038", "模拟郑己", ["M05"], "讲师", False, "formal"),
        ("T039", "模拟郑庚", ["M05"], "讲师", False, "formal"),
        # M06 电子商务（6人：恰好够 2 组纯电商，若需第 3 组则需按单向规则借用商经）
        ("T040", "模拟冯甲", ["M06"], "教授", True, "formal"),
        ("T041", "模拟冯乙", ["M06"], "副教授", True, "formal"),
        ("T042", "模拟冯丙", ["M06"], "副教授", True, "formal"),
        ("T043", "模拟冯丁", ["M06"], "讲师", False, "formal"),
        ("T044", "模拟冯戊", ["M06"], "讲师", False, "formal"),
        ("T045", "模拟冯己", ["M06"], "讲师", False, "formal"),
        # 3 名预备答辩教师（单独管理，不自动参与正常排组）
        ("R001", "模拟预备甲", ["M01"], "讲师", True, "reserve"),
        ("R002", "模拟预备乙", ["M04"], "讲师", False, "reserve"),
        ("R003", "模拟预备丙", ["M06"], "讲师", True, "reserve"),
    ]
    teachers = [
        TeacherDef(id=tid, name=nm, major_ids=mids, title=ttl, can_chair=cc, status=st)
        for tid, nm, mids, ttl, cc, st in teacher_specs
    ]

    groups: list[dict[str, Any]] = []
    group_ext: dict[str, GroupExtDef] = {}
    formal_tids = [t.id for t in teachers if t.status == "formal"]
    for i in range(15):
        gid = f"G{i + 1:02d}"
        room = f"X3{i + 1:02d}"
        # 初始占位评委（等待自动教师分组或联合排组重排）
        init_ts = formal_tids[i * 3 : i * 3 + 3]
        groups.append(
            {
                "id": gid,
                "room": room,
                "teachers": init_ts,
                "capacity": 36,
            }
        )
        group_ext[gid] = GroupExtDef(
            group_id=gid,
            chair_id=init_ts[0],
            member_ids=init_ts[1:],
            secretary=f"模拟秘书{i + 1:02d}" if i < 2 else "",
            assistant=f"模拟助理{i + 1:02d}" if i < 2 else "",
        )

    # 13 个班级，合计 519 名学生（学号保留前导零 000001..000519）
    class_plan: list[tuple[str, str, int, list[str]]] = [
        ("2024经金1班", "M01", 42, ["T001", "T002", "T003", "T004", "T005"]),
        ("2024经金2班", "M01", 41, ["T006", "T007", "T008", "T009", "T010"]),
        ("2024经金3班", "M01", 38, ["T001", "T003", "T005", "T007", "T008"]),
        ("2024商经1班", "M02", 44, ["T011", "T012", "T013", "T014", "T015"]),
        ("2024商经2班", "M02", 40, ["T016", "T017", "T018", "T019", "T011"]),
        ("2024税收1班", "M03", 39, ["T020", "T021", "T022", "T023"]),
        ("2024税收2班", "M03", 36, ["T024", "T025", "T020", "T021"]),
        ("2024物流1班", "M04", 45, ["T026", "T027", "T028", "T029"]),
        ("2024物流2班", "M04", 38, ["T030", "T031", "T032", "T026"]),
        ("2024供应链1班", "M05", 43, ["T033", "T034", "T035", "T036"]),
        ("2024供应链2班", "M05", 37, ["T037", "T038", "T039", "T033"]),
        ("2024电商1班", "M06", 41, ["T040", "T041", "T042", "T043"]),
        ("2024电商2班", "M06", 35, ["T044", "T045", "T040", "T041"]),
    ]

    students: list[dict[str, Any]] = []
    student_ext: dict[str, StudentExtDef] = {}
    history_chairs: dict[str, str] = {}
    seq = 1
    major_hist_chair = {
        "M01": "T001",
        "M02": "T011",
        "M03": "T020",
        "M04": "T026",
        "M05": "T033",
        "M06": "T040",
    }

    for cls_name, mid, cnt, adv_pool in class_plan:
        for k in range(cnt):
            sid = f"{seq:06d}"
            adv = adv_pool[k % len(adv_pool)]
            students.append(
                {
                    "id": sid,
                    "name": f"模拟生{seq:03d}",
                    "advisor": adv,
                }
            )
            student_ext[sid] = StudentExtDef(
                student_id=sid,
                class_name=cls_name,
                major_id=mid,
            )
            if with_history:
                history_chairs[sid] = major_hist_chair[mid]
            seq += 1

    constraints: list[TeacherConstraint] = []
    if with_demo_constraints:
        constraints = [
            TeacherConstraint(
                constraint_id="C001",
                kind="must_same_group",
                teacher_ids=["T001", "T005"],
                note="经金新老搭配同组",
            ),
            TeacherConstraint(
                constraint_id="C002",
                kind="forbid_same_group",
                teacher_ids=["T011", "T012"],
                note="两位骨干分散到不同组",
            ),
            TeacherConstraint(
                constraint_id="C003",
                kind="must_chair",
                teacher_ids=["T026"],
                note="物流学科带头人任组长",
            ),
            TeacherConstraint(
                constraint_id="C004",
                kind="member_only",
                teacher_ids=["T004"],
                note="首次参评仅任组员",
            ),
        ]

    snapshot = {
        "schema": 1,
        "meta": {
            "title": "2027 届毕业论文第一次正式答辩（模拟519人）",
            "cohort": 2027,
            "stage": "defense",
            "round": 1,
        },
        "input": {
            "groups": groups,
            "students": students,
        },
        "result": None,
    }
    config = CollegeRulesConfig(
        college_mode=True,
        majors=majors,
        teachers=teachers,
        constraints=constraints,
        group_ext=group_ext,
        student_ext=student_ext,
        rule_settings=RuleSettings(max_size_diff=1),
        history_link=HistoryLinkConfig(
            checked=with_history,
            source_label="2027 届毕业论文第一次开题答辩（模拟历史关联）" if with_history else "",
            source_stage="proposal" if with_history else "",
            source_round=1 if with_history else None,
            source_rev=1 if with_history else None,
            chair_by_student=history_chairs if with_history else {},
        ),
    )
    return snapshot, config


def build_scenario_58_3_mixed() -> tuple[dict[str, Any], CollegeRulesConfig]:
    """构建虚构 58 名学生、3 个答辩组、多专业混合（物流+税收+电商+商经）场景。"""
    majors = create_default_majors()
    teachers = [
        TeacherDef("T101", "模拟赵甲", ["M04"], "教授", True, "formal"),
        TeacherDef("T102", "模拟赵乙", ["M05"], "副教授", True, "formal"),
        TeacherDef("T103", "模拟赵丙", ["M03"], "讲师", False, "formal"),
        TeacherDef("T104", "模拟钱甲", ["M06"], "教授", True, "formal"),
        TeacherDef("T105", "模拟钱乙", ["M06"], "副教授", True, "formal"),
        TeacherDef("T106", "模拟钱丙", ["M02"], "讲师", False, "formal"),
        TeacherDef("T107", "模拟孙甲", ["M02"], "教授", True, "formal"),
        TeacherDef("T108", "模拟孙乙", ["M01"], "副教授", True, "formal"),
        TeacherDef("T109", "模拟孙丙", ["M03"], "讲师", False, "formal"),
        TeacherDef("R101", "模拟预备丁", ["M04"], "讲师", True, "reserve"),
    ]
    groups = [
        {"id": "G01", "room": "A201", "teachers": ["T101", "T102", "T103"], "capacity": 22},
        {"id": "G02", "room": "A202", "teachers": ["T104", "T105", "T106"], "capacity": 22},
        {"id": "G03", "room": "A203", "teachers": ["T107", "T108", "T109"], "capacity": 22},
    ]
    group_ext = {
        "G01": GroupExtDef("G01", chair_id="T101", member_ids=["T102", "T103"]),
        "G02": GroupExtDef("G02", chair_id="T104", member_ids=["T105", "T106"]),
        "G03": GroupExtDef("G03", chair_id="T107", member_ids=["T108", "T109"]),
    }

    # 58 人：物流 16 + 税收 12 + 电商 14 + 商经 16 = 58 人（3 组：20, 19, 19，极差 1）
    # 二辩学生导师既有本场评委（须自动回避），也有未参加二辩的其他老师（如 T201..T204），符合真实二辩场景
    plan = [
        ("2024物流二辩班", "M04", 16, ["T201", "T202", "T106", "T108"]),
        ("2024税收二辩班", "M03", 12, ["T203", "T104", "T105", "T107"]),
        ("2024电商二辩班", "M06", 14, ["T204", "T101", "T107", "T108"]),
        ("2024商经二辩班", "M02", 16, ["T202", "T101", "T102", "T104"]),
    ]
    students: list[dict[str, Any]] = []
    student_ext: dict[str, StudentExtDef] = {}
    seq = 1
    for cls_name, mid, cnt, advs in plan:
        for k in range(cnt):
            sid = f"02{seq:04d}"
            students.append(
                {
                    "id": sid,
                    "name": f"模拟二辩{seq:02d}",
                    "advisor": advs[k % len(advs)],
                }
            )
            student_ext[sid] = StudentExtDef(sid, cls_name, mid)
            seq += 1

    snapshot = {
        "schema": 1,
        "meta": {
            "title": "2027 届毕业论文第二次答辩（模拟58人混合专业）",
            "cohort": 2027,
            "stage": "defense",
            "round": 2,
        },
        "input": {"groups": groups, "students": students},
        "result": None,
    }
    config = CollegeRulesConfig(
        college_mode=True,
        majors=majors,
        teachers=teachers,
        constraints=[],
        group_ext=group_ext,
        student_ext=student_ext,
        rule_settings=RuleSettings(max_size_diff=1),
        history_link=HistoryLinkConfig(checked=False),
    )
    return snapshot, config
