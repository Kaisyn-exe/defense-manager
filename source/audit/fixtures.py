"""生成完全虚构的审计样例：python -m audit.fixtures [--out DIR] [--seed N]

- 可解规模样例：321/15、372/15、519/15、58/3（每组 3 名评委，学号带前导零）
- 场景样例：教师调换、场外教师替换、锁定与回避冲突、锁定超容量、Hall 无解、非均衡才有解
- 反例：故意篡改的结果、错误输入
- 每个样例都附带审计器独立求出的参考结果，以及期望退出码（manifest.json）

所有姓名均以“模拟”开头或为故意构造的公式样字符串，不对应任何真实人员。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import sys

from . import solver
from .model import validate_input

SCALES = [("s321_g15", 321, 15), ("s372_g15", 372, 15), ("s519_g15", 519, 15), ("s58_g3", 58, 3)]
FAMILY = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥"
GIVEN = "一二三四五六七八九十春夏秋冬东南西北青白"
FORMULA_NAMES = ["=1+1", "+模拟加号", "-模拟减号", "@SUM(A1)", "=HYPERLINK(\"x\")", "0012"]


def make_input(rng, n, G, *, locked_ratio=0.02, external=5, formula_names=False, tight=False):
    groups = []
    for i in range(1, G + 1):
        teachers = [f"T{(i - 1) * 3 + k:03d}" for k in range(1, 4)]
        groups.append({"id": f"G{i:02d}", "room": f"模拟楼A{100 + i}", "teachers": teachers, "capacity": 0})
    cap = -(-n // G) + (0 if tight else 1)
    for g in groups:
        g["capacity"] = cap
    pool = [t for g in groups for t in g["teachers"]] + [f"W{k:02d}" for k in range(1, external + 1)]
    students = []
    for i in range(1, n + 1):
        name = "模拟" + rng.choice(FAMILY) + rng.choice(GIVEN) + rng.choice(GIVEN)
        students.append({"id": f"{i:05d}", "name": name, "advisor": rng.choice(pool)})
    if formula_names:
        for s, nm in zip(rng.sample(students, len(FORMULA_NAMES)), FORMULA_NAMES):
            s["name"] = nm
    for s in rng.sample(students, int(n * locked_ratio)):
        ok = [g["id"] for g in groups if s["advisor"] not in g["teachers"]]
        s["locked"] = rng.choice(ok)
    return {"groups": groups, "students": students}


def reference_result(data):
    inst, f = validate_input(data)
    assert inst is not None, f
    opt = solver.flow_optimum(inst, time_limit=300)
    if not opt["feasible"]:
        reasons = solver.explain_infeasible(inst)
        return {"status": "infeasible", "assignments": {}, "moved": [], "issues": reasons}, opt
    assign = {s.id: opt["assignment"][s.id] for s in inst.students}
    moved = [s.id for s in inst.students if s.id in inst.previous and assign[s.id] != inst.previous[s.id]]
    return {"status": "ok", "assignments": assign, "moved": moved, "issues": []}, opt


def balanced_instance(rng, n, G, **kw):
    for _ in range(50):
        data = make_input(rng, n, G, **kw)
        res, opt = reference_result(data)
        if res["status"] == "ok" and opt["span"] == (0 if n % G == 0 else 1):
            return data, res
    raise RuntimeError("50 次随机都没有得到可均衡的样例，请换种子")


class Writer:
    def __init__(self, root):
        self.root = root
        self.manifest = []

    def json(self, rel, data):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "x", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        return rel

    def raw(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(text)
        return rel

    def case(self, name, inp, res, exit_code, desc, args=None):
        self.manifest.append({"case": name, "input": inp, "result": res, "expected_exit": exit_code,
                              "args": args or [], "description": desc})


def _pick(data, res, cond):
    """在参考结果中挑第一个满足 cond(student, group_id) 的学生。"""
    for s in data["students"]:
        if cond(s, res["assignments"][s["id"]]):
            return s
    raise RuntimeError("找不到满足条件的学生")


def tamper_cases(w, tag, inp_rel, data, res):
    groups = {g["id"]: g for g in data["groups"]}
    gids = list(groups)

    def put(name, r, code, desc, args=None):
        w.case(f"{tag}_{name}", inp_rel, w.json(f"tampered/{tag}_{name}.json", r), code, desc, args)

    r = copy.deepcopy(res); sid = data["students"][0]["id"]; del r["assignments"][sid]
    put("missing_student", r, 1, f"删去学生 {sid}，应报遗漏")
    r = copy.deepcopy(res); r["assignments"]["99999"] = gids[0]
    put("extra_student", r, 1, "加入名单外学号 99999")
    r = copy.deepcopy(res); r["assignments"][sid] = "G99"
    put("unknown_group", r, 1, "分到不存在的组 G99")
    r = copy.deepcopy(res); r["assignments"][sid] = 1
    put("group_not_string", r, 1, "组号写成数字")
    r = copy.deepcopy(res); v = r["assignments"].pop(sid); r["assignments"][str(int(sid))] = v
    put("leading_zero_lost", r, 1, f"学号 {sid} 丢失前导零")
    s = _pick(data, res, lambda s, g: "locked" not in s and any(s["advisor"] in groups[x]["teachers"] for x in gids))
    bad = next(x for x in gids if s["advisor"] in groups[x]["teachers"])
    r = copy.deepcopy(res); r["assignments"][s["id"]] = bad
    put("advisor_conflict", r, 1, f"把学生 {s['id']} 放进其指导教师 {s['advisor']} 所在组 {bad}")
    s = _pick(data, res, lambda s, g: "locked" in s and
              any(x != s["locked"] and s["advisor"] not in groups[x]["teachers"] for x in gids))
    other = next(x for x in gids if x != s["locked"] and s["advisor"] not in groups[x]["teachers"])
    r = copy.deepcopy(res); r["assignments"][s["id"]] = other
    put("lock_violated", r, 1, f"把锁定在 {s['locked']} 的学生 {s['id']} 移到 {other}")
    # 超容量：把能合法进入目标组的学生不断移入，直到超过容量
    target = gids[0]
    r = copy.deepcopy(res)
    cnt = sum(1 for v in r["assignments"].values() if v == target)
    for st in data["students"]:
        if cnt > groups[target]["capacity"]:
            break
        if r["assignments"][st["id"]] != target and "locked" not in st and \
                st["advisor"] not in groups[target]["teachers"]:
            r["assignments"][st["id"]] = target
            cnt += 1
    put("capacity_exceeded", r, 1, f"组 {target} 塞入 {cnt} 人，超过容量")
    r = copy.deepcopy(res); r["moved"] = [sid]
    put("moved_extra", r, 1, "moved 列出没有旧安排/没有变组的学生")
    put("fake_infeasible", {"status": "infeasible", "assignments": {}, "moved": [],
                            "issues": ["模拟：声称无解"]}, 1, "可解输入却声称无解")
    put("fake_invalid", {"status": "invalid", "assignments": {}, "moved": [],
                         "issues": ["模拟：声称数据错误"]}, 1, "输入无错却声称 invalid")
    r = copy.deepcopy(res); r["status"] = "infeasible"; r["issues"] = ["无解"]
    put("fail_with_assignments", r, 1, "失败状态却仍带 assignments")
    put("fail_no_issues", {"status": "unknown", "assignments": {}, "moved": [], "issues": []}, 1,
        "unknown 但没有给出原因")
    put("honest_unknown", {"status": "unknown", "assignments": {}, "moved": [],
                           "issues": [f"求解超时，组 {gids[0]} 等未能判定"]}, 3,
        "如实报告 unknown：不是有效排组，退出码 3")
    r = copy.deepcopy(res); r["status"] = "OK"
    put("bad_status", r, 1, "status 大小写错误")
    # 重复键：JSON 文本层面造一个重复学号
    text = json.dumps(res, ensure_ascii=False)
    dup = text.replace(f"\"{sid}\": ", f"\"{sid}\": \"{gids[-1]}\", \"{sid}\": ", 1)
    w.case(f"{tag}_duplicate_key", inp_rel, w.raw(f"tampered/{tag}_duplicate_key.json", dup), 2,
           f"结果 JSON 中学号 {sid} 出现两次，读取时必须拒绝")
    # 非最优但合法：从最小组挪一个学生到最大组
    inst, _ = validate_input(data)
    sizes = {g: sum(1 for v in res["assignments"].values() if v == g) for g in gids}
    big = max(gids, key=lambda g: sizes[g])
    if sizes[big] < groups[big]["capacity"]:
        s = _pick(data, res, lambda s, g: g != big and "locked" not in s and
                  s["advisor"] not in groups[big]["teachers"])
        r = copy.deepcopy(res); r["assignments"][s["id"]] = big
        prev = data.get("previous", {})
        r["moved"] = [x["id"] for x in data["students"]
                      if x["id"] in prev and r["assignments"][x["id"]] != prev[x["id"]]]
        put("suboptimal", r, 0, "合法但不均衡：默认警告、退出码 0")
        w.case(f"{tag}_suboptimal_strict", inp_rel, f"tampered/{tag}_suboptimal.json", 1,
               "同上，加 --require-optimal 时判为错误", ["--require-optimal"])


def build(out, seed):
    rng = random.Random(seed)
    w = Writer(out)
    base = {}
    for tag, n, G in SCALES:
        data, res = balanced_instance(rng, n, G, formula_names=(tag == "s58_g3"), tight=(tag == "s519_g15"))
        inp = w.json(f"{tag}/input.json", data)
        rr = w.json(f"{tag}/expected.json", res)
        w.case(f"{tag}_reference", inp, rr, 0, f"{n} 人 {G} 组虚构样例，参考结果应通过且最优")
        base[tag] = (inp, data, res)

    # ---- 教师调换：519 人，G01 的 T001 与 G02 的 T004 对调 ----
    _, d519, r519 = base["s519_g15"]
    sw = copy.deepcopy(d519)
    sw["previous"] = dict(r519["assignments"])
    g1, g2 = sw["groups"][0], sw["groups"][1]
    g1["teachers"][0], g2["teachers"][0] = g2["teachers"][0], g1["teachers"][0]
    sw_res, _ = reference_result(sw)
    assert sw_res["status"] == "ok"
    inp = w.json("scenarios/swap_teacher/input.json", sw)
    rr = w.json("scenarios/swap_teacher/expected.json", sw_res)
    w.case("swap_teacher_reference", inp, rr, 0, f"对调 T001/T004 后局部修复，参考变动 {len(sw_res['moved'])} 人")
    tamper_cases(w, "swap", inp, sw, sw_res)
    r = copy.deepcopy(sw_res); r["moved"] = r["moved"][1:]
    w.case("swap_moved_missing", inp, w.json("tampered/swap_moved_missing.json", r), 1, "moved 漏掉一名变组学生")
    r = copy.deepcopy(sw_res); r["moved"] = r["moved"] + r["moved"][:1]
    w.case("swap_moved_dup", inp, w.json("tampered/swap_moved_dup.json", r), 1, "moved 学号重复")
    stale = {"status": "ok", "assignments": dict(sw["previous"]), "moved": [], "issues": []}
    w.case("swap_stale_previous", inp, w.json("tampered/swap_stale_previous.json", stale), 1,
           "调换后照搬旧安排，应定位到回避冲突学生")
    # 全量重排（合法但变动多）：应提示变动不是最少
    full = copy.deepcopy(r519)
    sw_inst, _ = validate_input(sw)
    fresh = solver.flow_optimum(validate_input({k: v for k, v in sw.items() if k != "previous"})[0])
    full["assignments"] = {s.id: fresh["assignment"][s.id] for s in sw_inst.students}
    full["moved"] = [s for s in full["assignments"] if full["assignments"][s] != sw["previous"][s]]
    if len(full["moved"]) > len(sw_res["moved"]):
        w.case("swap_full_reshuffle", inp, w.json("tampered/swap_full_reshuffle.json", full), 0,
               "不看旧安排整体重排：合法但变动非最少，默认警告")
        w.case("swap_full_reshuffle_strict", inp, "tampered/swap_full_reshuffle.json", 1,
               "同上，加 --require-optimal 判错", ["--require-optimal"])

    # ---- 场外教师替换：G03 的一名评委换成场外教师 W01 ----
    ex = copy.deepcopy(d519)
    ex["previous"] = dict(r519["assignments"])
    ex["groups"][2]["teachers"][1] = "W01"
    ex_res, _ = reference_result(ex)
    inp = w.json("scenarios/external_replace/input.json", ex)
    rr = w.json("scenarios/external_replace/expected.json", ex_res)
    w.case("external_replace_reference", inp, rr, 0, f"场外教师 W01 进入 G03，参考变动 {len(ex_res['moved'])} 人")

    # ---- 58/3 反例 ----
    inp58, d58, r58 = base["s58_g3"]
    tamper_cases(w, "s58", inp58, d58, r58)
    _, d321, r321 = base["s321_g15"]
    tamper_cases(w, "s321", base["s321_g15"][0], d321, r321)

    lc = copy.deepcopy(d58)
    s = next(s for s in lc["students"] if "locked" not in s and s["advisor"].startswith("T"))
    s["locked"] = next(g["id"] for g in lc["groups"] if s["advisor"] in g["teachers"])
    lc_res, _ = reference_result(lc)
    inp = w.json("scenarios/lock_conflict/input.json", lc)
    w.case("lock_conflict_infeasible", inp, w.json("scenarios/lock_conflict/expected.json", lc_res), 3,
           f"学生 {s['id']} 锁定在其指导教师所在组，如实报告 infeasible")
    w.case("lock_conflict_invalid", inp, w.json("scenarios/lock_conflict/as_invalid.json",
           {"status": "invalid", "assignments": {}, "moved": [], "issues": [f"学生 {s['id']} 锁定与回避冲突"]}), 3,
           "同一冲突报 invalid 也可接受")
    fake = copy.deepcopy(r58); fake["assignments"][s["id"]] = s["locked"]
    w.case("lock_conflict_fake_ok", inp, w.json("scenarios/lock_conflict/fake_ok.json", fake), 1,
           "锁定与回避冲突却给出 ok")
    fake2 = copy.deepcopy(r58)
    w.case("lock_conflict_silent_relax", inp, w.json("scenarios/lock_conflict/silent_relax.json", fake2), 1,
           "静默解除锁定给出 ok")

    lo = copy.deepcopy(d58)
    tgt = lo["groups"][0]
    cand = [s for s in lo["students"] if s["advisor"] not in tgt["teachers"] and "locked" not in s]
    for s in cand[:tgt["capacity"] + 1]:
        s["locked"] = tgt["id"]
    lo_res, _ = reference_result(lo)
    inp = w.json("scenarios/lock_overflow/input.json", lo)
    w.case("lock_overflow_infeasible", inp, w.json("scenarios/lock_overflow/expected.json", lo_res), 3,
           f"锁定到 {tgt['id']} 的人数超过容量")

    hall = {"groups": [{"id": "G1", "room": "模拟楼B1", "teachers": ["T01", "T02", "T03"], "capacity": 3},
                       {"id": "G2", "room": "模拟楼B2", "teachers": ["T04", "T05", "T06"], "capacity": 3},
                       {"id": "G3", "room": "模拟楼B3", "teachers": ["T07", "T08", "T09"], "capacity": 3}],
            "students": [{"id": f"{i:03d}", "name": f"模拟霍{i}", "advisor": "T01" if i <= 7 else "T05"}
                         for i in range(1, 10)]}
    h_res, _ = reference_result(hall)
    inp = w.json("scenarios/hall_infeasible/input.json", hall)
    w.case("hall_infeasible", inp, w.json("scenarios/hall_infeasible/expected.json", h_res), 3,
           "7 名 T01 学生只能去 G2/G3（共 6 个位置），无解")

    unb = {"groups": [{"id": "G1", "room": "模拟楼C1", "teachers": ["T1", "T2", "T3"], "capacity": 5},
                      {"id": "G2", "room": "模拟楼C2", "teachers": ["T4", "T5", "T6"], "capacity": 5}],
           "students": [{"id": f"00{i}", "name": f"模拟偏{i}", "advisor": "T1"} for i in range(1, 5)]
           + [{"id": "005", "name": "模拟偏5", "advisor": "W1"}]}
    u_res, u_opt = reference_result(unb)
    inp = w.json("scenarios/unbalanced_only/input.json", unb)
    w.case("unbalanced_only_reference", inp, w.json("scenarios/unbalanced_only/expected.json", u_res), 0,
           f"只能非均衡才有解，最优极差 {u_opt['span']}")
    w.case("unbalanced_only_fake_infeasible", inp, w.json("scenarios/unbalanced_only/fake_infeasible.json",
           {"status": "infeasible", "assignments": {}, "moved": [], "issues": ["无法均衡，组 G1 无解"]}), 1,
           "不能因为无法均衡就宣称无解")

    # ---- 错误输入 ----
    ok_res_58 = base["s58_g3"][2]
    inv_res = {"status": "invalid", "assignments": {}, "moved": [], "issues": ["模拟：输入数据错误"]}
    bads = {}
    d = copy.deepcopy(d58); d["students"][1]["id"] = d["students"][0]["id"]; bads["dup_student"] = d
    d = copy.deepcopy(d58); d["students"][0]["id"] = 1; bads["numeric_student_id"] = d
    d = copy.deepcopy(d58); d["groups"][1]["id"] = d["groups"][0]["id"]; bads["dup_group"] = d
    d = copy.deepcopy(d58); d["groups"][1]["room"] = d["groups"][0]["room"]; bads["dup_room"] = d
    d = copy.deepcopy(d58); d["groups"][1]["teachers"][0] = d["groups"][0]["teachers"][0]; bads["teacher_two_groups"] = d
    d = copy.deepcopy(d58); d["groups"][0]["teachers"] = []; bads["empty_teachers"] = d
    d = copy.deepcopy(d58); d["groups"][0]["capacity"] = 0; bads["capacity_zero"] = d
    d = copy.deepcopy(d58); d["groups"][0]["capacity"] = "20"; bads["capacity_string"] = d
    d = copy.deepcopy(d58); d["students"][0]["locked"] = "G99"; bads["locked_unknown"] = d
    d = copy.deepcopy(d58); del d["students"][0]["name"]; bads["missing_name"] = d
    d = copy.deepcopy(d58); d["previous"] = {"88888": "G01"}; bads["previous_unknown_student"] = d
    for name, d in bads.items():
        inp = w.json(f"invalid_input/{name}.json", d)
        w.case(f"invalid_{name}_reported", inp, w.json(f"invalid_input/{name}.result_invalid.json", inv_res), 3,
               f"错误输入 {name}，结果如实报 invalid")
        w.case(f"invalid_{name}_fake_ok", inp, "s58_g3/expected.json", 1, f"错误输入 {name}，结果却给出 ok")
    text = json.dumps(d58, ensure_ascii=False).replace("\"groups\": ", "\"groups\": [], \"groups\": ", 1)
    inp = w.raw("invalid_input/duplicate_key.json", text)
    w.case("invalid_duplicate_key", inp, "s58_g3/expected.json", 2, "输入 JSON 存在重复键，拒绝读取")
    w.raw("invalid_input/nan.json", json.dumps(d58, ensure_ascii=False).replace(
        f"\"capacity\": {d58['groups'][0]['capacity']}", "\"capacity\": NaN", 1))
    w.case("invalid_nan", "invalid_input/nan.json", "s58_g3/expected.json", 2, "输入含 NaN，拒绝读取")
    with open(os.path.join(out, "invalid_input/gbk.json"), "xb") as fh:
        fh.write(json.dumps(d58, ensure_ascii=False).encode("gbk"))
    w.case("invalid_gbk", "invalid_input/gbk.json", "s58_g3/expected.json", 2, "输入不是 UTF-8，拒绝读取")
    w.case("missing_file", "invalid_input/not_exist.json", "s58_g3/expected.json", 2, "输入文件不存在")

    w.json("manifest.json", {"seed": seed, "note": "完全虚构数据，仅供审计自测；路径相对本文件所在目录",
                             "cases": w.manifest})
    return w.manifest


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m audit.fixtures", description="生成完全虚构的审计样例")
    ap.add_argument("--out", default=os.path.join("audit", "samples"), help="输出目录（必须不存在或为空）")
    ap.add_argument("--seed", type=int, default=20261221)
    a = ap.parse_args(argv)
    if os.path.exists(a.out) and os.listdir(a.out):
        print(f"拒绝覆盖：输出目录 {a.out} 已存在且非空。请换 --out 或先自行确认后移走。")
        return 2
    os.makedirs(a.out, exist_ok=True)
    cases = build(a.out, a.seed)
    print(f"已生成 {len(cases)} 个审计样例到 {a.out}（清单：{os.path.join(a.out, 'manifest.json')}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
