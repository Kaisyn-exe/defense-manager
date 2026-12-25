"""公共测试工具。"""
import contextlib
import io
import json
import os
import random

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def example_input():
    return {
        "groups": [{"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                   {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2}],
        "students": [{"id": "001", "name": "模拟甲", "advisor": "T1"},
                     {"id": "002", "name": "模拟乙", "advisor": "T2", "locked": "G1"}],
        "previous": {"001": "G2"},
    }


def example_result():
    return {"status": "ok", "assignments": {"001": "G2", "002": "G1"}, "moved": [], "issues": []}


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return path


def run_cli(argv):
    from audit.__main__ import main
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(argv)
    return code, buf.getvalue()


def random_small(rng, with_previous=None, max_n=7, max_g=4, max_cap=4):
    """随机小规模实例（可解或不可解都有），用于穷举对拍。"""
    G = rng.randint(1, max_g)
    n = rng.randint(0, max_n)
    teachers = [f"T{i}" for i in range(1, 2 * G + 1)]
    rng.shuffle(teachers)
    groups = []
    for i in range(G):
        k = rng.randint(1, 2)
        ts, teachers = teachers[:k], teachers[k:]
        if not ts:
            ts = [f"TX{i}"]
        groups.append({"id": f"G{i + 1}", "room": f"R{i + 1}", "teachers": ts, "capacity": rng.randint(1, max_cap)})
    pool = [t for g in groups for t in g["teachers"]] + ["W1"]
    students = []
    for i in range(n):
        s = {"id": f"{i:03d}", "name": f"模拟{i}", "advisor": rng.choice(pool)}
        if rng.random() < 0.15:
            s["locked"] = rng.choice(groups)["id"]
        students.append(s)
    data = {"groups": groups, "students": students}
    if with_previous if with_previous is not None else rng.random() < 0.5:
        data["previous"] = {s["id"]: rng.choice(groups + [{"id": "G9"}])["id"]
                            for s in students if rng.random() < 0.7}
    return data
