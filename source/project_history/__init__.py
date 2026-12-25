"""版本对比、摘要和跨届空模板。"""
from .validation import require, validate

LABELS = {
    "students_added": "新增学生", "students_removed": "移除学生",
    "moved": "换组学生", "locked": "锁定调整", "advisor": "指导教师调整",
    "groups_added": "新增组别", "groups_removed": "移除组别",
    "teachers": "评委成员调整", "teacher_order": "仅调整评委顺序",
    "room": "教室调整", "capacity": "容量调整", "affected": "受评委或教室调整影响的留组学生",
}


def template(old, *, title, cohort, stage, round):
    groups, _ = validate(old)
    clean = [dict(id=g["id"], room=g["room"], capacity=g["capacity"],
                  teachers=list(g["teachers"])) for g in groups.values()]
    new = dict(schema=1, meta=dict(title=title, cohort=cohort, stage=stage, round=round),
               input=dict(groups=clean, students=[]), result=None)
    validate(new)
    return new


def diff(old, new):
    g1, s1 = validate(old)
    g2, s2 = validate(new)
    require(all(old["meta"][k] == new["meta"][k] for k in ("cohort", "stage", "round")),
            "届别、阶段或轮次不同，无法跨场次比较")
    comparable = old["result"] is not None and new["result"] is not None
    changes = {key: [] for key in LABELS}

    def record(key, ident, before, after):
        if before != after:
            changes[key].append(dict(id=ident, before=before, after=after))

    for kind, left, right in (("groups", g1, g2), ("students", s1, s2)):
        changes[kind + "_added"] = sorted(right.keys() - left.keys())
        changes[kind + "_removed"] = sorted(left.keys() - right.keys())
    affected = {}
    for gid in sorted(g1.keys() & g2.keys()):
        x, y = g1[gid], g2[gid]
        for key in ("room", "capacity"):
            record(key, gid, x[key], y[key])
        same = set(x["teachers"]) == set(y["teachers"])
        record("teacher_order" if same else "teachers", gid, x["teachers"], y["teachers"])
        if not same or x["room"] != y["room"]:
            affected[gid] = []
    for sid in sorted(s1.keys() & s2.keys()):
        for key in ("locked", "advisor"):
            record(key, sid, s1[sid].get(key), s2[sid].get(key))
        if comparable:
            a, b = (v["result"]["assignments"][sid] for v in (old, new))
            record("moved", sid, a, b)
            if a == b and a in affected:
                affected[a].append(sid)
                changes["affected"].append(sid)
    out = {"assignments_comparable": comparable,
           "affected_by_group": affected if comparable else None}
    for key, items in changes.items():
        unknown = not comparable and key in ("affected", "moved")
        out[key] = dict(count=None if unknown else len(items), items=None if unknown else items)
    return out


def report(old, new):
    data = diff(old, new)
    lines = ["答辩安排变更摘要"]
    if not data["assignments_comparable"]:
        lines.append("至少一个版本尚未排组，无法比较换组及留组影响。")
    for key, label in LABELS.items():
        n = data[key]["count"]
        unit = "人" if key in ("students_added", "students_removed", "moved",
                              "advisor", "locked", "affected") else "组"
        lines.append(label + "  " + ("不可比较" if n is None else f"{n} {unit}"))
    return "\n".join(lines) + "\n"
