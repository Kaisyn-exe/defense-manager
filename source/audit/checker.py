"""排组结果独立审计（纯标准库，不导入 engine）。"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import solver
from .model import ERROR, INFO, UNPROVEN, WARN, Finding, Instance, validate_input

RESULT_KEYS = {"status", "assignments", "moved", "issues"}
STATUSES = {"ok", "invalid", "infeasible", "unknown"}

EXIT_PASS = 0          # 结果有效，全部检查通过
EXIT_RESULT_BAD = 1    # 结果存在错误（违反约束、格式不符、与事实矛盾）
EXIT_USAGE = 2         # 文件无法读取或命令用法错误
EXIT_NOT_VALID = 3     # 结果是失败状态（invalid/infeasible/unknown），且与审计结论不矛盾，不是有效排组


@dataclass
class Report:
    findings: list = field(default_factory=list)
    status: str | None = None
    input_ok: bool = False
    instance: Instance | None = None
    distribution: list = field(default_factory=list)
    proof: dict = field(default_factory=dict)
    exit_code: int = EXIT_PASS

    def add(self, level, code, msg):
        self.findings.append(Finding(level, code, msg))

    def errors(self):
        return [x for x in self.findings if x.level == ERROR]

    def by_level(self, level):
        return [x for x in self.findings if x.level == level]

    def as_dict(self):
        return {
            "exit_code": self.exit_code,
            "verdict": VERDICT_TEXT[self.exit_code],
            "result_status": self.status,
            "input_ok": self.input_ok,
            "distribution": self.distribution,
            "proof": self.proof,
            "findings": [x.as_dict() for x in self.findings],
        }


VERDICT_TEXT = {
    EXIT_PASS: "通过：排组结果有效",
    EXIT_RESULT_BAD: "不通过：结果存在错误",
    EXIT_USAGE: "无法审计：文件或命令错误",
    EXIT_NOT_VALID: "不通过：结果为失败状态，不是有效排组",
}


def _ids_in_text(inst_ids, text):
    return any(i in text for i in inst_ids)


def audit(input_data, result_data, *, require_optimal=False, exhaustive_limit=500_000,
          flow_time_limit=60.0) -> Report:
    rep = Report()

    # ---------------- 1. 输入 ----------------
    inst, inf = validate_input(input_data)
    rep.findings.extend(inf)
    rep.input_ok = inst is not None
    rep.instance = inst

    # ---------------- 2. 结果外形 ----------------
    if not isinstance(result_data, dict):
        rep.add(ERROR, "RESULT_NOT_OBJECT", "结果文件顶层必须是 JSON 对象")
        rep.exit_code = EXIT_RESULT_BAD
        return rep
    for k in sorted(RESULT_KEYS - set(result_data)):
        rep.add(ERROR, "RESULT_MISSING", f"结果缺少必填字段 \"{k}\"")
    for k in sorted(set(result_data) - RESULT_KEYS):
        rep.add(WARN, "RESULT_EXTRA_KEY", f"结果含未定义字段 \"{k}\"")
    status = result_data.get("status")
    rep.status = status if isinstance(status, str) else None
    if status not in STATUSES:
        rep.add(ERROR, "RESULT_BAD_STATUS", f"status 必须是 ok/invalid/infeasible/unknown 之一，实际为 {status!r}")
    assignments = result_data.get("assignments")
    moved = result_data.get("moved")
    issues = result_data.get("issues")
    if "assignments" in result_data and not isinstance(assignments, dict):
        rep.add(ERROR, "ASSIGN_NOT_OBJECT", "assignments 必须是对象（学号 → 组号）")
        assignments = None
    if "moved" in result_data and not isinstance(moved, list):
        rep.add(ERROR, "MOVED_NOT_LIST", "moved 必须是数组")
        moved = None
    if "issues" in result_data:
        if not isinstance(issues, list):
            rep.add(ERROR, "ISSUES_NOT_LIST", "issues 必须是数组")
            issues = None
        else:
            for x in issues:
                if not isinstance(x, str) or not x.strip():
                    rep.add(ERROR, "ISSUE_NOT_TEXT", f"issues 中的每一项必须是非空中文原因字符串，发现 {x!r}")

    # ---------------- 3. 可行性事实（独立判定） ----------------
    truth = None
    if inst is not None:
        truth = solver.flow_optimum(inst, time_limit=flow_time_limit)
        small = solver.exhaustive_optimum(inst, exhaustive_limit)
        rep.proof = {
            "flow_method": truth["method"],
            "feasible": truth["feasible"],
            "optimal_moves": truth.get("moves") if inst.has_previous else None,
            "optimal_span": truth.get("span"),
            "exhaustive": None,
            "search_space": solver.describe_space(solver.search_space(inst)),
        }
        if small is not None:
            rep.proof["exhaustive"] = {k: small.get(k) for k in ("feasible", "moves", "span", "solutions")}
            if truth["feasible"] is not None and (
                small["feasible"] != truth["feasible"]
                or (small["feasible"] and (small["span"] != truth["span"] or small["moves"] != truth["moves"]))
            ):
                rep.add(ERROR, "AUDIT_SELF_MISMATCH", "审计器内部两种证明方法结论不一致，请把输入文件交给维护者排查")
        if truth["feasible"] is None:
            rep.add(UNPROVEN, "FEASIBILITY_UNPROVEN", f"网络流在 {flow_time_limit:g} 秒内未完成，无法证明是否有解")
        # 旧安排失效（必须调整）的学生
        if inst.has_previous:
            forced = []
            for s in inst.students:
                old = inst.previous.get(s.id)
                if old is None:
                    continue
                gi = inst.group_index.get(old)
                if gi is None:
                    forced.append(f"{s.id}（旧组 {old} 已不存在）")
                elif s.advisor in inst.groups[gi].teachers:
                    forced.append(f"{s.id}（指导教师 {s.advisor} 现为组 {old} 评委）")
                elif s.locked is not None and s.locked != old:
                    forced.append(f"{s.id}（锁定到 {s.locked}，旧组 {old}）")
            if forced:
                rep.add(INFO, "PREVIOUS_BROKEN",
                        f"旧安排中有 {len(forced)} 名学生因规则变化必须调整：" + "；".join(forced))

    # ---------------- 4. 失败状态 ----------------
    if status in STATUSES - {"ok"}:
        if isinstance(assignments, dict) and assignments:
            rep.add(ERROR, "FAIL_HAS_ASSIGN", f"status 为 {status} 时 assignments 必须为空对象，实际有 {len(assignments)} 条")
        if isinstance(moved, list) and moved:
            rep.add(ERROR, "FAIL_HAS_MOVED", f"status 为 {status} 时 moved 必须为空数组")
        if isinstance(issues, list) and not issues:
            rep.add(ERROR, "FAIL_NO_ISSUES", f"status 为 {status} 时 issues 必须给出至少一条中文原因")
        if isinstance(issues, list) and issues and inst is not None:
            all_ids = [s.id for s in inst.students] + [g.id for g in inst.groups] + \
                [t for g in inst.groups for t in g.teachers] + [s.advisor for s in inst.students]
            if not any(isinstance(x, str) and _ids_in_text(all_ids, x) for x in issues):
                rep.add(WARN, "ISSUES_NO_ID", "issues 中没有出现任何相关学号、组号或教师编号，原因不够具体")
        lock_conflict = inst is not None and any(
            s.locked is not None and not inst.allowed_groups(s) for s in inst.students)
        if status == "invalid":
            if inst is not None and not lock_conflict:
                rep.add(ERROR, "STATUS_CONTRADICT",
                        "结果声称输入数据错误（invalid），但审计未发现任何数据错误")
        elif status == "infeasible":
            if inst is None:
                rep.add(ERROR, "STATUS_CONTRADICT", "输入数据本身有错误，结果应为 invalid 而不是 infeasible")
            elif truth["feasible"] is True:
                rep.add(ERROR, "STATUS_CONTRADICT",
                        "结果声称无解（infeasible），但审计找到了满足全部硬约束的分配，不能把可解说成无解")
            elif truth["feasible"] is None:
                rep.add(UNPROVEN, "STATUS_UNVERIFIED", "结果声称无解，审计在时限内无法确认")
        elif status == "unknown":
            if inst is None:
                rep.add(WARN, "STATUS_IMPRECISE", "输入数据本身有错误，结果更适合标为 invalid")
            elif truth["feasible"] is True:
                rep.add(INFO, "STATUS_UNKNOWN_FEASIBLE", "结果未能判定（unknown）；审计证明本输入有解")
            elif truth["feasible"] is False:
                rep.add(INFO, "STATUS_UNKNOWN_INFEASIBLE", "结果未能判定（unknown）；审计证明本输入无解")
        if inst is not None and truth["feasible"] is False:
            for r in solver.explain_infeasible(inst):
                rep.add(INFO, "INFEASIBLE_REASON", "无解原因：" + r)
        rep.add(INFO, "NOT_A_GROUPING", f"结果状态为 {status}，不能当作有效排组使用")
        rep.exit_code = EXIT_RESULT_BAD if rep.errors() else EXIT_NOT_VALID
        return rep

    if status != "ok":
        rep.exit_code = EXIT_RESULT_BAD
        return rep

    # ---------------- 5. status = ok ----------------
    if inst is None:
        rep.add(ERROR, "OK_ON_INVALID_INPUT", "输入数据有错误，结果却给出 ok，不能当作有效排组")
        rep.exit_code = EXIT_RESULT_BAD
        return rep
    if truth["feasible"] is False:
        rep.add(ERROR, "OK_ON_INFEASIBLE", "审计证明本输入无解，结果却给出 ok")
        for r in solver.explain_infeasible(inst):
            rep.add(INFO, "INFEASIBLE_REASON", "无解原因：" + r)
    if isinstance(issues, list) and issues:
        rep.add(WARN, "OK_WITH_ISSUES", f"status 为 ok 但 issues 非空（{len(issues)} 条），请人工查看")
    if assignments is None:
        rep.exit_code = EXIT_RESULT_BAD
        return rep

    groups = {g.id: g for g in inst.groups}
    studs = {s.id: s for s in inst.students}
    clean = {}
    for sid, gid in assignments.items():
        if sid not in studs:
            rep.add(ERROR, "ASSIGN_EXTRA_STUDENT", f"结果中出现名单外的学号 {sid}")
            continue
        if not isinstance(gid, str):
            rep.add(ERROR, "ASSIGN_BAD_GROUP_TYPE", f"学生 {sid} 的组号必须是字符串，实际为 {gid!r}")
            continue
        if gid not in groups:
            rep.add(ERROR, "ASSIGN_UNKNOWN_GROUP", f"学生 {sid} 被分到不存在的组 {gid}")
            continue
        clean[sid] = gid
    missing = [s.id for s in inst.students if s.id not in assignments]
    if missing:
        rep.add(ERROR, "ASSIGN_MISSING", f"有 {len(missing)} 名学生未被分组：{'、'.join(missing[:30])}"
                + ("等" if len(missing) > 30 else ""))

    sizes = {g.id: 0 for g in inst.groups}
    for sid, gid in clean.items():
        sizes[gid] += 1
        s, g = studs[sid], groups[gid]
        if s.advisor in g.teachers:
            rep.add(ERROR, "ADVISOR_CONFLICT", f"学生 {sid} 被分到组 {gid}，但其指导教师 {s.advisor} 是该组评委")
        if s.locked is not None and s.locked != gid:
            rep.add(ERROR, "LOCK_VIOLATED", f"学生 {sid} 锁定在组 {s.locked}，结果却分到 {gid}")
    for g in inst.groups:
        if sizes[g.id] > g.capacity:
            rep.add(ERROR, "CAPACITY_EXCEEDED", f"组 {g.id} 安排了 {sizes[g.id]} 人，超过容量 {g.capacity}")
    rep.distribution = [
        {"group": g.id, "room": g.room, "count": sizes[g.id], "capacity": g.capacity,
         "teachers": list(g.teachers)} for g in inst.groups]

    # 变动名单
    expected_moved = [sid for sid in (s.id for s in inst.students)
                      if sid in inst.previous and clean.get(sid) != inst.previous[sid]]
    if isinstance(moved, list):
        bad = [m for m in moved if not isinstance(m, str)]
        for m in bad:
            rep.add(ERROR, "MOVED_BAD_TYPE", f"moved 中的学号必须是字符串，发现 {m!r}")
        ms = [m for m in moved if isinstance(m, str)]
        dup = sorted({m for m in ms if ms.count(m) > 1})
        if dup:
            rep.add(ERROR, "MOVED_DUP", f"moved 中学号重复：{'、'.join(dup)}")
        got, exp = set(ms), set(expected_moved)
        extra = sorted(got - exp)
        lack = [m for m in expected_moved if m not in got]
        if extra:
            rep.add(ERROR, "MOVED_EXTRA", f"moved 中列出了实际没有变组（或没有旧安排）的学号：{'、'.join(extra[:30])}")
        if lack:
            rep.add(ERROR, "MOVED_MISSING", f"以下学生实际变组但 moved 未列出：{'、'.join(lack[:30])}")

    if not rep.errors():
        counts = [sizes[g.id] for g in inst.groups]
        mv, sp, _ = solver.objective(inst, clean)
        rep.add(INFO, "DISTRIBUTION",
                f"共 {len(inst.students)} 人、{len(inst.groups)} 组；各组人数最多 {max(counts) if counts else 0}，"
                f"最少 {min(counts) if counts else 0}，极差 {sp}" + (f"；变动 {mv} 人" if inst.has_previous else ""))
        _judge_optimality(rep, inst, truth, mv, sp, require_optimal)

    rep.add(UNPROVEN, "SCOPE", "未检查：相同输入多次运行是否稳定复现、求解耗时；"
            "目标函数按 ROUND-01 文字理解（先最少变动、再均衡），学院正式规则尚待核实")
    rep.exit_code = EXIT_RESULT_BAD if rep.errors() else EXIT_PASS
    return rep


def _judge_optimality(rep, inst, truth, mv, sp, require_optimal):
    level = ERROR if require_optimal else WARN
    if truth["feasible"] is None:
        rep.add(UNPROVEN, "OPTIMALITY_UNPROVEN", "网络流超时，未能证明当前结果是否最优")
        return
    method = "穷举与网络流" if rep.proof.get("exhaustive") else "网络流"
    if inst.has_previous:
        if mv > truth["moves"]:
            rep.add(level, "NOT_OPTIMAL_MOVES", f"变动 {mv} 人，审计证明最少只需变动 {truth['moves']} 人（{method}）")
            return
        if sp > truth["span"]:
            rep.add(level, "NOT_OPTIMAL_SPAN",
                    f"在最少变动 {mv} 人的前提下，极差可降到 {truth['span']}，当前为 {sp}（{method}）")
            return
    elif sp > truth["span"]:
        rep.add(level, "NOT_OPTIMAL_SPAN", f"组人数极差为 {sp}，审计证明最优极差为 {truth['span']}（{method}）")
        return
    rep.add(INFO, "OPTIMAL", f"已证明目标最优（{method}）："
            + (f"最少变动 {mv} 人，" if inst.has_previous else "") + f"极差 {sp}")
