"""第二轮交换格式。草稿可保留排组冲突，已排组版本须一致。"""
from collections import Counter


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def index(rows, label):
    require(isinstance(rows, list), f"{label}应为列表")
    out = {}
    for row in rows:
        require(isinstance(row, dict) and text(row.get("id")), f"{label}编号缺失或格式错误")
        require(row["id"] not in out, f"{label}编号重复")
        out[row["id"]] = row
    return out


def validate(doc):
    require(isinstance(doc, dict) and set(doc) == {"schema", "meta", "input", "result"},
            "版本顶层字段错误")
    require(type(doc["schema"]) is int and doc["schema"] == 1, "不支持的版本格式")
    m, data, result = doc["meta"], doc["input"], doc["result"]
    require(isinstance(m, dict) and text(m.get("title")), "缺少有效标题")
    require(type(m.get("cohort")) is int and 1000 <= m["cohort"] <= 9999, "届别须为四位年份")
    require(m.get("stage") in ("proposal", "defense"), "答辩阶段错误")
    require(type(m.get("round")) is int and m["round"] > 0, "轮次须为正整数")
    require(isinstance(data, dict), "输入须为对象")
    groups = index(data.get("groups"), "组别")
    require(groups, "至少需要一个组别")
    students = index(data.get("students"), "学生")
    rooms, teachers = set(), set()
    for g in groups.values():
        panel = g.get("teachers")
        require(text(g.get("room")), "教室不能为空")
        require(type(g.get("capacity")) is int and g["capacity"] > 0, "容量须为正整数")
        require(isinstance(panel, list) and panel and all(map(text, panel)), "评委列表无效")
        require(len(set(panel)) == len(panel), "组内评委编号重复")
        if result is not None:
            require(g["room"] not in rooms and teachers.isdisjoint(panel), "教室或评委跨组重复")
        rooms.add(g["room"])
        teachers.update(panel)
    for s in students.values():
        require(text(s.get("name")) and text(s.get("advisor")), "学生姓名或指导教师缺失")
        if s.get("locked") is not None:
            require(text(s["locked"]) and s["locked"] in groups, "锁定组号无效")
    prev = data.get("previous", {})
    require(isinstance(prev, dict) and all(k in students and text(v) and v in groups
                                         for k, v in prev.items()), "旧安排编号无效")
    if result is None:
        return groups, students
    require(isinstance(result, dict) and result.get("status") == "ok"
            and result.get("issues") == [], "结果必须成功且无错误")
    a = result.get("assignments")
    require(isinstance(a, dict) and a.keys() == students.keys(), "分组名单与学生名单不符")
    counts = Counter()
    for sid, gid in a.items():
        require(text(gid) and gid in groups, "分配到了未知组别")
        require(students[sid].get("locked") in (None, gid), "锁定安排被改变")
        require(students[sid]["advisor"] not in groups[gid]["teachers"], "指导教师未回避")
        counts[gid] += 1
        require(counts[gid] <= groups[gid]["capacity"], "超出组别容量")
    moved = result.get("moved")
    require(isinstance(moved, list) and all(map(text, moved)) and
            sorted(moved) == sorted(k for k in prev if prev[k] != a[k]), "变动名单与旧安排不符")
    return groups, students
