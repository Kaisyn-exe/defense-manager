"""输入数据独立校验与规范化（纯标准库，不依赖 engine）。"""
from __future__ import annotations

from dataclasses import dataclass, field

ERROR = "错误"
INPUT_ERROR = "输入错误"
WARN = "警告"
INFO = "信息"
UNPROVEN = "未证明"


@dataclass
class Finding:
    level: str
    code: str
    message: str

    def as_dict(self):
        return {"level": self.level, "code": self.code, "message": self.message}


@dataclass
class Group:
    id: str
    room: str
    teachers: tuple
    capacity: int


@dataclass
class Student:
    id: str
    name: str
    advisor: str
    locked: str | None = None


@dataclass
class Instance:
    groups: list
    students: list
    previous: dict  # 学号 -> 旧组号（旧组号可能已不存在）
    group_index: dict = field(default_factory=dict)
    student_index: dict = field(default_factory=dict)

    def __post_init__(self):
        self.group_index = {g.id: i for i, g in enumerate(self.groups)}
        self.student_index = {s.id: i for i, s in enumerate(self.students)}

    @property
    def has_previous(self) -> bool:
        return bool(self.previous)

    def allowed_groups(self, s: Student) -> list:
        """满足回避和锁定（不考虑容量）的组下标列表。"""
        if s.locked is not None:
            gi = self.group_index[s.locked]
            return [] if s.advisor in self.groups[gi].teachers else [gi]
        return [i for i, g in enumerate(self.groups) if s.advisor not in g.teachers]


GROUP_KEYS = {"id", "room", "teachers", "capacity"}
STUDENT_KEYS = {"id", "name", "advisor", "locked"}
TOP_KEYS = {"groups", "students", "previous"}


def _is_text(v) -> bool:
    return isinstance(v, str) and v.strip() != ""


def _describe(v) -> str:
    if isinstance(v, bool):
        return f"布尔值 {str(v).lower()}"
    if isinstance(v, (int, float)):
        return f"数字 {v}"
    if v is None:
        return "null"
    if isinstance(v, str):
        return "空字符串" if v.strip() == "" else f"字符串 \"{v}\""
    return type(v).__name__


def validate_input(data):
    """返回 (Instance 或 None, findings)。存在错误级发现时 Instance 为 None。"""
    f = []

    def err(code, msg):
        f.append(Finding(INPUT_ERROR, code, msg))

    def warn(code, msg):
        f.append(Finding(WARN, code, msg))

    if not isinstance(data, dict):
        err("INPUT_NOT_OBJECT", "输入文件顶层必须是 JSON 对象")
        return None, f
    for k in sorted(set(data) - TOP_KEYS):
        warn("INPUT_EXTRA_KEY", f"输入含未定义字段 \"{k}\"，已忽略")
    for k in ("groups", "students"):
        if k not in data:
            err("INPUT_MISSING", f"输入缺少必填字段 \"{k}\"")

    groups, students, previous = [], [], {}

    # ---------- 组 ----------
    raw_groups = data.get("groups")
    if "groups" in data and not isinstance(raw_groups, list):
        err("GROUPS_NOT_LIST", "groups 必须是数组")
        raw_groups = []
    raw_groups = raw_groups or []
    if "groups" in data and isinstance(data.get("groups"), list) and not raw_groups:
        err("GROUPS_EMPTY", "groups 为空，没有可用答辩组")
    seen_gid, seen_room, teacher_home = {}, {}, {}
    for pos, g in enumerate(raw_groups, 1):
        where = f"第 {pos} 个组"
        if not isinstance(g, dict):
            err("GROUP_NOT_OBJECT", f"{where} 不是对象")
            continue
        gid = g.get("id")
        if _is_text(gid):
            where = f"组 {gid}"
        for k in sorted(set(g) - GROUP_KEYS):
            warn("GROUP_EXTRA_KEY", f"{where} 含未定义字段 \"{k}\"，已忽略")
        ok = True
        for k in ("id", "room"):
            if k not in g:
                err("GROUP_MISSING", f"{where} 缺少必填字段 \"{k}\"")
                ok = False
            elif not _is_text(g[k]):
                err("GROUP_BAD_TEXT", f"{where} 的 {k} 必须是非空字符串，实际为{_describe(g[k])}")
                ok = False
        if ok and gid in seen_gid:
            err("GROUP_DUP_ID", f"组号 {gid} 重复（第 {seen_gid[gid]} 个和第 {pos} 个组）")
            ok = False
        elif _is_text(gid):
            seen_gid[gid] = pos
        room = g.get("room")
        if _is_text(room):
            if room in seen_room:
                err("ROOM_DUP", f"教室 {room} 同时分配给组 {seen_room[room]} 和 {gid}，同一场次不能共用教室")
                ok = False
            else:
                seen_room[room] = gid
        teachers = g.get("teachers")
        if "teachers" not in g:
            err("GROUP_MISSING", f"{where} 缺少必填字段 \"teachers\"")
            ok = False
        elif not isinstance(teachers, list):
            err("TEACHERS_NOT_LIST", f"{where} 的 teachers 必须是数组")
            ok = False
        elif not teachers:
            err("TEACHERS_EMPTY", f"{where} 没有评委（teachers 为空）")
            ok = False
        else:
            local = set()
            for t in teachers:
                if not _is_text(t):
                    err("TEACHER_BAD_ID", f"{where} 的评委编号必须是非空字符串，实际为{_describe(t)}")
                    ok = False
                elif t in local:
                    err("TEACHER_DUP_IN_GROUP", f"{where} 中评委 {t} 重复出现")
                    ok = False
                else:
                    local.add(t)
                    if t in teacher_home and teacher_home[t] != gid:
                        err("TEACHER_MULTI_GROUP", f"评委 {t} 同时出现在组 {teacher_home[t]} 和 {gid}，同一场次不能分身")
                        ok = False
                    else:
                        teacher_home[t] = gid
        cap = g.get("capacity")
        if "capacity" not in g:
            err("GROUP_MISSING", f"{where} 缺少必填字段 \"capacity\"")
            ok = False
        elif isinstance(cap, bool) or not isinstance(cap, int):
            err("CAPACITY_BAD", f"{where} 的 capacity 必须是正整数，实际为{_describe(cap)}")
            ok = False
        elif cap < 1:
            err("CAPACITY_BAD", f"{where} 的 capacity 必须是正整数，实际为 {cap}")
            ok = False
        if ok:
            groups.append(Group(gid, room, tuple(teachers), cap))
    known_gids = set(seen_gid)

    # ---------- 学生 ----------
    raw_students = data.get("students")
    if "students" in data and not isinstance(raw_students, list):
        err("STUDENTS_NOT_LIST", "students 必须是数组")
        raw_students = []
    raw_students = raw_students or []
    if "students" in data and isinstance(data.get("students"), list) and not raw_students:
        warn("STUDENTS_EMPTY", "students 为空，本场次没有学生")
    seen_sid = {}
    for pos, s in enumerate(raw_students, 1):
        where = f"第 {pos} 名学生"
        if not isinstance(s, dict):
            err("STUDENT_NOT_OBJECT", f"{where} 不是对象")
            continue
        sid = s.get("id")
        if _is_text(sid):
            where = f"学生 {sid}"
        for k in sorted(set(s) - STUDENT_KEYS):
            warn("STUDENT_EXTRA_KEY", f"{where} 含未定义字段 \"{k}\"，已忽略")
        ok = True
        for k in ("id", "name", "advisor"):
            if k not in s:
                err("STUDENT_MISSING", f"{where} 缺少必填字段 \"{k}\"")
                ok = False
            elif not _is_text(s[k]):
                err("STUDENT_BAD_TEXT", f"{where} 的 {k} 必须是非空字符串，实际为{_describe(s[k])}")
                ok = False
        if _is_text(sid):
            if sid in seen_sid:
                err("STUDENT_DUP_ID", f"学号 {sid} 重复（第 {seen_sid[sid]} 名和第 {pos} 名学生）")
                ok = False
            else:
                seen_sid[sid] = pos
            if sid != sid.strip():
                warn("STUDENT_ID_SPACE", f"学号 \"{sid}\" 首尾含空格，请确认是否录入错误")
        locked = s.get("locked")
        if "locked" in s:
            if not _is_text(locked):
                err("LOCKED_BAD", f"{where} 的 locked 必须是组号字符串，实际为{_describe(locked)}")
                ok = False
            elif locked not in known_gids:
                err("LOCKED_UNKNOWN_GROUP", f"{where} 锁定到不存在的组 {locked}")
                ok = False
        if ok:
            students.append(Student(sid, s["name"], s["advisor"], locked if "locked" in s else None))

    # ---------- 旧安排 ----------
    raw_prev = data.get("previous", {})
    if raw_prev is None:
        raw_prev = {}
    if not isinstance(raw_prev, dict):
        err("PREVIOUS_NOT_OBJECT", "previous 必须是对象（学号 → 组号）")
        raw_prev = {}
    for sid, gid in raw_prev.items():
        if sid not in seen_sid:
            err("PREVIOUS_UNKNOWN_STUDENT", f"previous 中的学号 {sid} 不在学生名单中")
        elif not _is_text(gid):
            err("PREVIOUS_BAD_GROUP", f"previous 中学号 {sid} 的旧组号必须是非空字符串，实际为{_describe(gid)}")
        else:
            if gid not in known_gids:
                warn("PREVIOUS_GROUP_GONE", f"学号 {sid} 的旧组 {gid} 已不存在，该生必须调整")
            previous[sid] = gid

    if any(x.level == INPUT_ERROR for x in f):
        return None, f
    return Instance(groups, students, previous), f
