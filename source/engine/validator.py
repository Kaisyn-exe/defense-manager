"""输入数据结构与业务完整性校验。

严格区分“数据错误 (invalid)”与“约束无解 (infeasible)”：
- 本模块只负责检查输入数据格式、必填字段、唯一性、引用有效性与容量数值合法性。
- 指导教师回避冲突、锁定与回避冲突、总容量或局部容量不足属于约束无解，由求解器判定为 infeasible。
"""

from __future__ import annotations

from typing import Any

from .models import Group, ProblemInput, Student


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_input(data: Any) -> tuple[ProblemInput | None, list[str]]:
    """校验原始 JSON 对象。

    返回 (ProblemInput, []) 表示输入合法；返回 (None, issues) 表示存在数据错误。
    """
    issues: list[str] = []

    if not isinstance(data, dict):
        return None, ["输入顶层必须为 JSON 对象"]

    if "groups" not in data:
        issues.append("缺少必填字段：groups")
    if "students" not in data:
        issues.append("缺少必填字段：students")

    raw_groups = data.get("groups")
    raw_students = data.get("students")

    if "groups" in data and not isinstance(raw_groups, list):
        issues.append("字段 groups 必须为数组")
    if "students" in data and not isinstance(raw_students, list):
        issues.append("字段 students 必须为数组")

    if issues:
        return None, issues

    assert isinstance(raw_groups, list)
    assert isinstance(raw_students, list)

    if len(raw_groups) == 0:
        issues.append("答辩组列表 groups 不能为空")

    groups: list[Group] = []
    seen_group_ids: dict[str, int] = {}
    seen_rooms: dict[str, str] = {}
    seen_teachers: dict[str, str] = {}

    for idx, item in enumerate(raw_groups):
        pos = f"groups[{idx}]"
        if not isinstance(item, dict):
            issues.append(f"{pos} 必须为对象")
            continue

        gid = item.get("id")
        if "id" not in item:
            issues.append(f"{pos} 缺少必填字段：id")
            gid_label = pos
        elif not _is_non_empty_str(gid):
            issues.append(f"{pos} 的组号 id 必须为非空字符串")
            gid_label = pos
        else:
            gid_label = f"组 {gid}"
            if gid in seen_group_ids:
                issues.append(f"存在重复组号：{gid}")
            else:
                seen_group_ids[gid] = idx

        room = item.get("room")
        if "room" not in item:
            issues.append(f"{gid_label} 缺少必填字段：room")
        elif not _is_non_empty_str(room):
            issues.append(f"{gid_label} 的教室 room 必须为非空字符串")
        else:
            if room in seen_rooms:
                issues.append(
                    f"存在重复教室：{room}（同时出现在组 {seen_rooms[room]} 与 {gid_label}）"
                )
            elif _is_non_empty_str(gid):
                seen_rooms[room] = gid

        teachers_raw = item.get("teachers")
        valid_teachers: list[str] = []
        if "teachers" not in item:
            issues.append(f"{gid_label} 缺少必填字段：teachers")
        elif not isinstance(teachers_raw, list):
            issues.append(f"{gid_label} 的评委列表 teachers 必须为数组")
        elif len(teachers_raw) == 0:
            issues.append(f"{gid_label} 的评委列表不能为空（空评委组）")
        else:
            local_teachers: set[str] = set()
            for t_idx, teacher in enumerate(teachers_raw):
                if not _is_non_empty_str(teacher):
                    issues.append(
                        f"{gid_label} 的 teachers[{t_idx}] 评委编号必须为非空字符串"
                    )
                    continue
                if teacher in local_teachers:
                    issues.append(f"{gid_label} 内存在重复评委：{teacher}")
                    continue
                local_teachers.add(teacher)
                if teacher in seen_teachers:
                    issues.append(
                        f"存在跨组重复评委：{teacher}（同时出现在组 {seen_teachers[teacher]} 与 {gid_label}）"
                    )
                elif _is_non_empty_str(gid):
                    seen_teachers[teacher] = gid
                valid_teachers.append(teacher)

        capacity = item.get("capacity")
        if "capacity" not in item:
            issues.append(f"{gid_label} 缺少必填字段：capacity")
        elif not _is_exact_int(capacity) or capacity < 1:
            issues.append(f"{gid_label} 的容量 capacity 必须为正整数（当前值：{capacity!r}）")

        if (
            _is_non_empty_str(gid)
            and _is_non_empty_str(room)
            and len(valid_teachers) > 0
            and _is_exact_int(capacity)
            and capacity >= 1
        ):
            groups.append(
                Group(
                    id=gid,
                    room=room,
                    teachers=tuple(valid_teachers),
                    capacity=capacity,
                )
            )

    group_id_set = set(seen_group_ids.keys())

    students: list[Student] = []
    seen_student_ids: dict[str, int] = {}

    for idx, item in enumerate(raw_students):
        pos = f"students[{idx}]"
        if not isinstance(item, dict):
            issues.append(f"{pos} 必须为对象")
            continue

        sid = item.get("id")
        if "id" not in item:
            issues.append(f"{pos} 缺少必填字段：id")
            sid_label = pos
        elif not _is_non_empty_str(sid):
            issues.append(f"{pos} 的学号 id 必须为非空字符串")
            sid_label = pos
        else:
            sid_label = f"学生 {sid}"
            if sid in seen_student_ids:
                issues.append(f"存在重复学号：{sid}")
            else:
                seen_student_ids[sid] = idx

        name = item.get("name")
        if "name" not in item:
            issues.append(f"{sid_label} 缺少必填字段：name")
        elif not _is_non_empty_str(name):
            issues.append(f"{sid_label} 的姓名 name 必须为非空字符串")

        advisor = item.get("advisor")
        if "advisor" not in item:
            issues.append(f"{sid_label} 缺少必填字段：advisor")
        elif not _is_non_empty_str(advisor):
            issues.append(f"{sid_label} 的指导教师编号 advisor 必须为非空字符串")

        locked_val: str | None = None
        if "locked" in item and item["locked"] is not None:
            raw_locked = item["locked"]
            if not _is_non_empty_str(raw_locked):
                issues.append(f"{sid_label} 的锁定组号 locked 必须为非空字符串")
            elif raw_locked not in group_id_set:
                issues.append(f"{sid_label} 的锁定组号 {raw_locked} 为未知组号")
            else:
                locked_val = raw_locked

        if (
            _is_non_empty_str(sid)
            and _is_non_empty_str(name)
            and _is_non_empty_str(advisor)
        ):
            students.append(
                Student(
                    id=sid,
                    name=name,
                    advisor=advisor,
                    locked=locked_val,
                )
            )

    student_id_set = set(seen_student_ids.keys())
    previous: dict[str, str] = {}

    if "previous" in data and data["previous"] is not None:
        raw_previous = data["previous"]
        if not isinstance(raw_previous, dict):
            issues.append("字段 previous 必须为对象（学号到组号的映射）")
        else:
            for prev_sid, prev_gid in raw_previous.items():
                if not _is_non_empty_str(prev_sid):
                    issues.append(f"旧安排 previous 存在非法学号键：{prev_sid!r}")
                    continue
                if prev_sid not in student_id_set:
                    issues.append(f"旧安排 previous 包含未知学号：{prev_sid}")
                if not _is_non_empty_str(prev_gid):
                    issues.append(
                        f"旧安排 previous 中学生 {prev_sid} 的组号必须为非空字符串"
                    )
                elif prev_gid not in group_id_set:
                    issues.append(
                        f"旧安排 previous 中学生 {prev_sid} 指向未知组号：{prev_gid}"
                    )
                elif prev_sid in student_id_set:
                    previous[prev_sid] = prev_gid

    if issues:
        return None, issues

    return (
        ProblemInput(
            groups=tuple(groups),
            students=tuple(students),
            previous=previous,
        ),
        [],
    )
