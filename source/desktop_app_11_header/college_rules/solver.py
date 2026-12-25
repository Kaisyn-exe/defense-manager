"""学院答辩教师自动分组与学生联合排组求解器（ROUND-04B V3）。

核心原则：
1. 纯离线运行（仅依赖 Python 标准库与根目录 engine.flow 最小费用最大流），无硬编码专业名或专业数；
2. 严格区分硬性规则与四级优化目标（人数均衡 > 同班集中 > 同专业集中 > 历史组长回避）；
3. 教师分组与学生分组联合协调：
   - 先从锁定学生和导师分布反推教师禁用约束，并依据教师专业供给规划可行主专业蓝图；
   - 对 2+1 混合专业组（2 位主专业/替代评委 + 1 位少数专业评委），在学生最小费用最大流中
     严格联动主专业占优人数与第 3 位评委对应少数专业学生的最低配额，杜绝“教师放了少数专业
     评委但组内没有该专业学生”或“少数专业反超主专业”的隐蔽冲突；
4. 禁止自动放宽任何硬限制（最大人数差、导师回避、锁定、教师硬限制、专业匹配、组长资格、预备隔离）；
5. 最终结果强制经由独立校验器 validator.validate_college_assignment 复核通过后才返回 ok。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import heapq
import math
import time
from typing import Any, Callable

from engine.flow import MinCostMaxFlow


class _BoundedEdge:
    __slots__ = ("to", "rev", "cap", "cost")

    def __init__(self, to: int, rev: int, cap: int, cost: int) -> None:
        self.to = to
        self.rev = rev
        self.cap = cap
        self.cost = cost


class _BoundedMinCostMaxFlow:
    """带截止时间与取消检查点的最小费用最大流（不修改 engine/flow.py，确保大规模与取消严守预算）。"""

    def __init__(self, n: int) -> None:
        self.n = n
        self.graph: list[list[_BoundedEdge]] = [[] for _ in range(n)]

    def add_edge(self, u: int, v: int, cap: int, cost: int) -> None:
        if cap <= 0:
            return
        fwd = _BoundedEdge(v, len(self.graph[v]), cap, cost)
        bwd = _BoundedEdge(u, len(self.graph[u]), 0, -cost)
        self.graph[u].append(fwd)
        self.graph[v].append(bwd)

    def solve(
        self,
        source: int,
        sink: int,
        *,
        max_flow_limit: int,
        deadline: float,
        clock: Callable[[], float],
        cancel_event: Any = None,
    ) -> tuple[int, int, str]:
        """返回 (flow, total_cost, status)，status ∈ {'ok', 'timeout', 'cancelled'}。"""
        n = self.n
        graph = self.graph
        INF = 10**18
        potential = [0] * n
        flow = 0
        total_cost = 0
        ops_counter = 0

        while flow < max_flow_limit:
            if cancel_event is not None and cancel_event.is_set():
                return flow, total_cost, "cancelled"
            if clock() > deadline:
                return flow, total_cost, "timeout"

            dist = [INF] * n
            parent_v = [-1] * n
            parent_e = [-1] * n
            dist[source] = 0
            pq: list[tuple[int, int]] = [(0, source)]

            while pq:
                d, u = heapq.heappop(pq)
                if d != dist[u]:
                    continue
                ops_counter += 1
                if (ops_counter & 511) == 0:
                    if cancel_event is not None and cancel_event.is_set():
                        return flow, total_cost, "cancelled"
                    if clock() > deadline:
                        return flow, total_cost, "timeout"
                pu = potential[u]
                for ei, e in enumerate(graph[u]):
                    if e.cap > 0:
                        nd = d + e.cost + pu - potential[e.to]
                        if nd < dist[e.to]:
                            dist[e.to] = nd
                            parent_v[e.to] = u
                            parent_e[e.to] = ei
                            heapq.heappush(pq, (nd, e.to))

            if dist[sink] == INF:
                break

            for v in range(n):
                if dist[v] < INF:
                    potential[v] += dist[v]

            add_f = max_flow_limit - flow
            v = sink
            while v != source:
                pv = parent_v[v]
                pe = graph[pv][parent_e[v]]
                if pe.cap < add_f:
                    add_f = pe.cap
                v = pv

            v = sink
            while v != source:
                pv = parent_v[v]
                pe = graph[pv][parent_e[v]]
                pe.cap -= add_f
                graph[v][pe.rev].cap += add_f
                v = pv

            flow += add_f
            total_cost += add_f * potential[sink]

        return flow, total_cost, "ok"

from .models import (
    CollegeRulesConfig,
    GroupExtDef,
    MajorDef,
    TeacherDef,
)
from .validator import (
    analyze_teacher_constraints,
    effective_allowed_majors,
    evaluate_group_major_match,
    validate_college_assignment,
    validate_major_catalog,
    validate_max_size_diff_setting,
    validate_teacher_groups,
)


def _teacher_matches_major_direct_or_sub(
    teacher: TeacherDef,
    main_major_id: str,
    allowed_list: list[str],
) -> tuple[str, int]:
    """返回教师对主专业的匹配类型与代价值：(kind, cost)。"""
    if main_major_id in teacher.major_ids and main_major_id in allowed_list:
        return "direct", 0
    for rank, cand_mid in enumerate(allowed_list):
        if cand_mid != main_major_id and cand_mid in teacher.major_ids:
            return "substitute", 100 * rank
    return "none", 10_000


def _evaluate_triple_for_spec(
    triple: list[str],
    teacher_by_id: dict[str, TeacherDef],
    spec: dict[str, Any],
    major_map: dict[str, MajorDef],
    must_chair_ids: set[str],
    member_only_ids: set[str],
) -> tuple[bool, int, str | None, list[str]]:
    """检查 3 位教师是否满足某组 spec（含角色分配与专业匹配），返回 (ok, cost, chair_id, member_ids)。"""
    if len(triple) != 3 or len(set(triple)) != 3:
        return False, 0, None, []

    must_chairs = [t for t in triple if t in must_chair_ids]
    if len(must_chairs) > 1:
        return False, 0, None, []

    if must_chairs:
        chair_candidates = must_chairs
    else:
        chair_candidates = [
            t
            for t in triple
            if teacher_by_id[t].can_chair and t not in member_only_ids
        ]
    if not chair_candidates:
        return False, 0, None, []

    preferred_chairs: set[str] = spec.get("preferred_chairs", set())
    avoid_chairs: dict[str, int] = spec.get("chair_penalty", {})

    def _chair_sort_key(tid: str) -> tuple[int, int, str]:
        return (
            avoid_chairs.get(tid, 0),
            0 if tid in preferred_chairs else 1,
            tid,
        )

    chair_id = min(chair_candidates, key=_chair_sort_key)
    member_ids = [t for t in triple if t != chair_id]

    forbidden_t: set[str] = spec.get("forbidden_teachers", set())
    if forbidden_t and any(t in forbidden_t for t in triple):
        return False, 0, None, []

    main_mid: str | None = spec.get("main_major_id")
    if not main_mid:
        enabled_mids = [m.major_id for m in major_map.values() if m.enabled]
        best_cost = 10**9
        found_pure = False
        for cand_mid in enabled_mids:
            allowed = effective_allowed_majors(cand_mid, major_map)
            m_cnt = 0
            c_sum = 0
            for tid in triple:
                kind, cost = _teacher_matches_major_direct_or_sub(
                    teacher_by_id[tid], cand_mid, allowed
                )
                if kind != "none":
                    m_cnt += 1
                    c_sum += cost
            if m_cnt == 3:
                found_pure = True
                if c_sum < best_cost:
                    best_cost = c_sum
            elif m_cnt == 2 and not found_pure:
                cand_cost = c_sum + 250
                if cand_cost < best_cost:
                    best_cost = cand_cost
        if best_cost >= 10**9:
            return False, 0, None, []
        return True, best_cost + avoid_chairs.get(chair_id, 0), chair_id, member_ids

    allowed = effective_allowed_majors(main_mid, major_map)
    is_mixed = bool(spec.get("is_mixed", False))
    minority_majors: set[str] = set(spec.get("minority_majors", set()))

    main_matches = 0
    total_cost = 0
    non_main_tids: list[str] = []

    for tid in triple:
        t = teacher_by_id[tid]
        kind, cost = _teacher_matches_major_direct_or_sub(t, main_mid, allowed)
        if kind != "none":
            main_matches += 1
            total_cost += cost
        else:
            non_main_tids.append(tid)

    if main_matches < 2:
        return False, 0, None, []

    if not is_mixed:
        if main_matches < 3:
            return False, 0, None, []
    else:
        for tid in non_main_tids:
            t = teacher_by_id[tid]
            if not any(m in minority_majors for m in t.major_ids):
                return False, 0, None, []
            total_cost += 20

    total_cost += avoid_chairs.get(chair_id, 0)
    return True, total_cost, chair_id, member_ids


# ---------------------------------------------------------------------------
# 1. 带四种硬限制与专业供给前向剪枝的精确教师自动编组求解器
# ---------------------------------------------------------------------------


def solve_teacher_groups(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    *,
    group_specs: list[dict[str, Any]] | None = None,
    time_limit_sec: float = 3.0,
    clock: Callable[[], float] = time.perf_counter,
    cancel_event: Any = None,
    deadline_override: float | None = None,
) -> dict[str, Any]:
    """根据正式教师名单、四种硬限制与目标组专业规格自动编排各组 1 组长 + 2 组员。"""
    t0 = clock()
    major_issues = validate_major_catalog(config.majors)
    if any(f.severity == "error" for f in major_issues):
        return {
            "status": "invalid",
            "reason": "invalid_input",
            "issues": [f.to_dict() for f in major_issues if f.severity == "error"],
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    G = len(groups)
    analysis = analyze_teacher_constraints(config, G)
    if not analysis["ok"]:
        return {
            "status": "infeasible",
            "reason": "proven_infeasible",
            "issues": [f.to_dict() for f in analysis["findings"] if f.severity == "error"],
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    major_map = config.major_map()
    teacher_by_id: dict[str, TeacherDef] = analysis["teacher_by_id"]
    must_chair_ids: set[str] = analysis["must_chair_ids"]
    member_only_ids: set[str] = analysis["member_only_ids"]
    forbid_pairs: set[tuple[str, str]] = analysis["forbid_pairs"]

    blocks: list[list[str]] = sorted(
        analysis["same_components"],
        key=lambda b: (-len(b), -int(any(t in must_chair_ids for t in b)), b[0]),
    )
    B = len(blocks)
    block_size = [len(b) for b in blocks]
    block_has_must_chair = [any(t in must_chair_ids for t in b) for b in blocks]
    block_has_eligible_chair = [
        any(teacher_by_id[t].can_chair and t not in member_only_ids for t in b)
        for b in blocks
    ]

    block_forbid: list[set[int]] = [set() for _ in range(B)]
    for i in range(B):
        for j in range(i + 1, B):
            conflict = False
            for ti in blocks[i]:
                for tj in blocks[j]:
                    if (min(ti, tj), max(ti, tj)) in forbid_pairs:
                        conflict = True
                        break
                if conflict:
                    break
            if conflict:
                block_forbid[i].add(j)
                block_forbid[j].add(i)

    specs: list[dict[str, Any]]
    if group_specs is not None and len(group_specs) == G:
        specs = group_specs
    else:
        specs = [{"group_id": str(g["id"])} for g in groups]

    # 预计算每个块对每个启用主专业的匹配人数（加速专业供给前向剪枝）
    enabled_mids = [m.major_id for m in config.majors if m.enabled]
    allowed_by_mid = {m: effective_allowed_majors(m, major_map) for m in enabled_mids}
    block_match_cnt_by_mid: dict[str, list[int]] = {}
    for mid in enabled_mids:
        al = set(allowed_by_mid[mid])
        block_match_cnt_by_mid[mid] = [
            sum(1 for tid in b if any(tm in al for tm in teacher_by_id[tid].major_ids))
            for b in blocks
        ]

    group_allowed_blocks: list[list[int]] = []
    for gi in range(G):
        sp = specs[gi]
        forb_t: set[str] = sp.get("forbidden_teachers", set())
        main_mid: str | None = sp.get("main_major_id")
        is_mixed = bool(sp.get("is_mixed", False))
        minority_majors: set[str] = set(sp.get("minority_majors", set()))
        allowed_m = allowed_by_mid.get(main_mid, []) if main_mid else []

        cand: list[int] = []
        for bi in range(B):
            members = blocks[bi]
            if forb_t and any(t in forb_t for t in members):
                continue
            if main_mid:
                non_main = 0
                bad = False
                for tid in members:
                    kind, _ = _teacher_matches_major_direct_or_sub(
                        teacher_by_id[tid], main_mid, allowed_m
                    )
                    if kind == "none":
                        non_main += 1
                        if not is_mixed:
                            bad = True
                            break
                        if not any(m in minority_majors for m in teacher_by_id[tid].major_ids):
                            bad = True
                            break
                if bad or non_main > 1:
                    continue
            cand.append(bi)
        group_allowed_blocks.append(cand)

    deadline = deadline_override if deadline_override is not None else (t0 + max(0.0, float(time_limit_sec)))
    timed_out = False
    cancelled = False
    search_truncated = False

    def _check_stop() -> bool:
        nonlocal timed_out, cancelled
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            return True
        if clock() > deadline:
            timed_out = True
            return True
        return False

    def _enumerate_group_triples(
        gi: int, used: list[bool]
    ) -> list[tuple[int, tuple[int, ...], str, list[str]]]:
        nonlocal search_truncated
        if _check_stop():
            return []
        sp = specs[gi]
        avail = [bi for bi in group_allowed_blocks[gi] if not used[bi]]
        by_size: dict[int, list[int]] = {1: [], 2: [], 3: []}
        for bi in avail:
            by_size[block_size[bi]].append(bi)

        main_mid: str | None = sp.get("main_major_id")
        allowed_m = allowed_by_mid.get(main_mid, []) if main_mid else []

        # 优先选择“专属于当前主专业”或“直接匹配且多专业度更低”的教师，避免顺手抢走其他稀缺专业的教师
        def _block_affinity(bi: int) -> tuple[int, int, int, int]:
            if not main_mid:
                first_m = (
                    teacher_by_id[blocks[bi][0]].major_ids[0]
                    if teacher_by_id[blocks[bi][0]].major_ids
                    else ""
                )
                return (
                    0 if block_has_must_chair[bi] else 1,
                    len(teacher_by_id[blocks[bi][0]].major_ids),
                    hash(first_m) & 0xFFFF,
                    bi,
                )
            cost = 0
            flex = 0
            for tid in blocks[bi]:
                _, c = _teacher_matches_major_direct_or_sub(
                    teacher_by_id[tid], main_mid, allowed_m
                )
                cost += c
                flex += len(teacher_by_id[tid].major_ids)
            return (cost, 0 if block_has_must_chair[bi] else 1, flex, bi)

        for sz in (1, 2, 3):
            by_size[sz].sort(key=_block_affinity)

        combos: list[tuple[int, tuple[int, ...], str, list[str]]] = []

        for b3 in by_size[3]:
            ok, cost, ch, mems = _evaluate_triple_for_spec(
                blocks[b3], teacher_by_id, sp, major_map, must_chair_ids, member_only_ids
            )
            if ok and ch is not None:
                combos.append((cost, (b3,), ch, mems))

        for b2 in by_size[2]:
            for b1 in by_size[1]:
                if b1 in block_forbid[b2]:
                    continue
                if block_has_must_chair[b2] and block_has_must_chair[b1]:
                    continue
                if not (block_has_eligible_chair[b2] or block_has_eligible_chair[b1]):
                    continue
                triple = blocks[b2] + blocks[b1]
                ok, cost, ch, mems = _evaluate_triple_for_spec(
                    triple, teacher_by_id, sp, major_map, must_chair_ids, member_only_ids
                )
                if ok and ch is not None:
                    combos.append((cost, (b2, b1), ch, mems))

        s1 = by_size[1]
        n1 = len(s1)
        # 在单人块较多时保留“低代价（主专业匹配）”与“非主专业（混合组第 3 人）”两类代表，避免截断遗漏第 3 人！
        if n1 > 22 and main_mid and sp.get("is_mixed"):
            search_truncated = True
            main_s1 = [bi for bi in s1 if block_match_cnt_by_mid[main_mid][bi] > 0]
            other_s1 = [bi for bi in s1 if block_match_cnt_by_mid[main_mid][bi] == 0]
            # 对 other_s1 按教师专业去重采样，每个专业保留若干代表
            sampled_other: list[int] = []
            seen_m_cnt: Counter[str] = Counter()
            for bi in other_s1:
                mkey = ",".join(teacher_by_id[blocks[bi][0]].major_ids)
                if seen_m_cnt[mkey] < 3:
                    sampled_other.append(bi)
                    seen_m_cnt[mkey] += 1
            s1_work = main_s1[:18] + sampled_other[:12]
        else:
            if n1 > 24:
                search_truncated = True
            s1_work = s1[:24] if n1 > 24 else s1

        nw = len(s1_work)
        for i in range(nw):
            if _check_stop():
                break
            bi = s1_work[i]
            forb_i = block_forbid[bi]
            mc_i = block_has_must_chair[bi]
            ec_i = block_has_eligible_chair[bi]
            for j in range(i + 1, nw):
                if (j & 7) == 0 and _check_stop():
                    break
                bj = s1_work[j]
                if bj in forb_i:
                    continue
                if mc_i and block_has_must_chair[bj]:
                    continue
                forb_ij = forb_i | block_forbid[bj]
                mc_ij = mc_i or block_has_must_chair[bj]
                ec_ij = ec_i or block_has_eligible_chair[bj]
                for k in range(j + 1, nw):
                    bk = s1_work[k]
                    if bk in forb_ij:
                        continue
                    if mc_ij and block_has_must_chair[bk]:
                        continue
                    if not (ec_ij or block_has_eligible_chair[bk]):
                        continue
                    triple = blocks[bi] + blocks[bj] + blocks[bk]
                    ok, cost, ch, mems = _evaluate_triple_for_spec(
                        triple, teacher_by_id, sp, major_map, must_chair_ids, member_only_ids
                    )
                    if ok and ch is not None:
                        combos.append((cost, (bi, bj, bk), ch, mems))
                        if len(combos) >= 90 and cost == 0:
                            search_truncated = True
                            break
                if len(combos) >= 140:
                    search_truncated = True
                    break
            if len(combos) >= 180:
                search_truncated = True
                break

        combos.sort(key=lambda x: (x[0], x[1]))
        return combos

    used = [False] * B
    current_assign: dict[int, tuple[tuple[int, ...], str, list[str]]] = {}
    best_solution: dict[int, tuple[tuple[int, ...], str, list[str]]] | None = None
    best_cost = 10**9

    def _forward_feasible(rem_gis: list[int]) -> bool:
        rem_groups = len(rem_gis)
        if rem_groups == 0:
            return True
        rem_mc = 0
        rem_ec = 0
        rem_s2 = 0
        rem_s1 = 0
        for bi in range(B):
            if not used[bi]:
                if block_has_must_chair[bi]:
                    rem_mc += 1
                if block_has_eligible_chair[bi]:
                    rem_ec += 1
                if block_size[bi] == 2:
                    rem_s2 += 1
                elif block_size[bi] == 1:
                    rem_s1 += 1
        if rem_mc > rem_groups or rem_ec < rem_groups or rem_s2 > rem_s1:
            return False

        # 专业供给前向剪枝：统计剩余各主专业组的最低主专业教师需求（纯组 3 人，混合组 2 人）
        need_by_mid: Counter[str] = Counter()
        for gi in rem_gis:
            mm = specs[gi].get("main_major_id")
            if mm:
                need_by_mid[mm] += 2 if specs[gi].get("is_mixed") else 3
        for mm, req_cnt in need_by_mid.items():
            supply = sum(
                block_match_cnt_by_mid[mm][bi] for bi in range(B) if not used[bi]
            )
            if supply < req_cnt:
                return False

        # 确保每个未用块至少还有 1 个未分配组可以接纳它（防止最后剩下无法放置的孤立专业教师！）
        rem_set = set(rem_gis)
        for bi in range(B):
            if not used[bi]:
                can_place = any(bi in group_allowed_blocks[gi] for gi in rem_set)
                if not can_place:
                    return False

        return True

    def _dfs(step: int, acc_cost: int) -> None:
        nonlocal best_solution, best_cost, timed_out, cancelled, search_truncated
        if acc_cost >= best_cost:
            return
        if _check_stop():
            return
        if step == G:
            best_cost = acc_cost
            best_solution = dict(current_assign)
            return

        rem_gis = [gi for gi in range(G) if gi not in current_assign]
        if not _forward_feasible(rem_gis):
            return

        # 动态 MRV：优先选纯专业组 / 候选块最少的组
        gi = min(
            rem_gis,
            key=lambda g_idx: (
                sum(1 for bi in group_allowed_blocks[g_idx] if not used[bi]),
                0 if not specs[g_idx].get("is_mixed") else 1,
                g_idx,
            ),
        )
        combos = _enumerate_group_triples(gi, used)
        if cancelled or timed_out or not combos:
            return

        max_branch = 16 if step < G - 3 else 36
        if len(combos) > max_branch:
            search_truncated = True
        for cost, b_tuple, chair_id, mem_ids in combos[:max_branch]:
            if _check_stop():
                return
            if acc_cost + cost >= best_cost:
                break
            for bi in b_tuple:
                used[bi] = True
            current_assign[gi] = (b_tuple, chair_id, mem_ids)

            _dfs(step + 1, acc_cost + cost)

            del current_assign[gi]
            for bi in b_tuple:
                used[bi] = False

            if best_cost == 0 or cancelled:
                return
            if timed_out and best_solution is not None:
                return

    _dfs(0, 0)

    if cancelled:
        return {
            "status": "cancelled",
            "reason": "cancelled",
            "issues": [],
            "timed_out": False,
            "cancelled": True,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    if best_solution is None:
        if timed_out or search_truncated:
            return {
                "status": "unknown",
                "reason": "timeout" if timed_out else "search_incomplete",
                "issues": [
                    {
                        "severity": "warning",
                        "code": "TEACHER_GROUPING_TIMEOUT" if timed_out else "TEACHER_GROUPING_INCOMPLETE",
                        "message": (
                            "本次计算时间已到，暂未找到可用方案。可重试或检查限制。"
                            if timed_out
                            else "在当前搜索范围内暂未找到满足全部专业与限制条件的评委组合，建议重试或检查限制。"
                        ),
                    }
                ],
                "timed_out": timed_out,
                "search_truncated": search_truncated,
                "elapsed_ms": round((clock() - t0) * 1000.0, 2),
            }
        return {
            "status": "infeasible",
            "reason": "proven_infeasible",
            "issues": [
                {
                    "severity": "error",
                    "code": "TEACHER_GROUPING_INFEASIBLE",
                    "message": (
                        f"在当前教师专业构成、组长资格与硬性限制下，无法凑齐全部 {G} 个合法 3 人评委组"
                        "（请核对各专业教师数量、组长资格及同组/禁同组限制）"
                    ),
                }
            ],
            "timed_out": False,
            "search_truncated": False,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    out_groups = deepcopy(groups)
    out_group_ext = deepcopy(config.group_ext)
    for gi, grp in enumerate(out_groups):
        gid = str(grp["id"])
        _, chair_id, member_ids = best_solution[gi]
        grp["teachers"] = [chair_id, member_ids[0], member_ids[1]]
        ge = out_group_ext.get(gid) or GroupExtDef(group_id=gid)
        ge.chair_id = chair_id
        ge.member_ids = list(member_ids)
        out_group_ext[gid] = ge

    check_cfg = deepcopy(config)
    check_cfg.group_ext = out_group_ext
    verify_res = validate_teacher_groups(check_cfg, out_groups)
    if not verify_res["ok"]:
        return {
            "status": "infeasible",
            "reason": "validation_rejected",
            "issues": [f.to_dict() for f in verify_res["findings"] if f.severity == "error"],
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    return {
        "status": "ok",
        "reason": "ok",
        "groups": out_groups,
        "group_ext": out_group_ext,
        "cost": best_cost,
        "proved_optimal": (best_cost == 0) or (not timed_out and not search_truncated),
        "timed_out": timed_out,
        "search_truncated": search_truncated,
        "elapsed_ms": round((clock() - t0) * 1000.0, 2),
    }


# ---------------------------------------------------------------------------
# 2. 目标人数向量、主专业蓝图与 2+1 联动学生精确求解
# ---------------------------------------------------------------------------


def _compute_min_possible_size_diff(
    total_students: int, capacities: list[int]
) -> int | None:
    G = len(capacities)
    if G == 0 or sum(capacities) < total_students:
        return None
    if total_students == 0:
        return 0
    min_cap = min(capacities)
    for d in range(0, total_students + 1):
        for L in range(0, min_cap + 1):
            hi_sum = sum(min(c, L + d) for c in capacities)
            if G * L <= total_students <= hi_sum:
                return d
    return None


def _build_target_sizes(
    total_students: int,
    capacities: list[int],
    target_diff: int,
    locked_counts: list[int],
) -> list[int] | None:
    G = len(capacities)
    if G == 0 or sum(capacities) < total_students:
        return None
    min_cap = min(capacities)
    max_locked = max(locked_counts) if locked_counts else 0

    for L in range(min_cap, -1, -1):
        U = L + target_diff
        if max_locked > U:
            continue
        lows = [max(L, locked_counts[g]) for g in range(G)]
        highs = [min(capacities[g], U) for g in range(G)]
        if any(lows[g] > highs[g] for g in range(G)):
            continue
        if sum(lows) <= total_students <= sum(highs):
            sizes = list(lows)
            rem = total_students - sum(sizes)
            idx = 0
            while rem > 0:
                if sizes[idx] < highs[idx]:
                    sizes[idx] += 1
                    rem -= 1
                idx = (idx + 1) % G
            return sizes
    return None


def _plan_group_major_blueprints(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """结合学生人数与各专业教师供给，生成多套候选主专业蓝图（兼顾纯组与 2+1 混合组）。"""
    G = len(groups)
    N = len(students)
    major_map = config.major_map()
    formal_teachers = [t for t in config.teachers if t.status == "formal"]
    gid_to_idx = {str(g["id"]): i for i, g in enumerate(groups)}

    stu_by_major: dict[str, list[dict[str, Any]]] = defaultdict(list)
    locked_by_group_major: dict[int, Counter[str]] = defaultdict(Counter)
    locked_advisors_by_group: dict[int, set[str]] = defaultdict(set)

    for s in students:
        sid = str(s["id"])
        mid = config.student_ext[sid].major_id if sid in config.student_ext else ""
        stu_by_major[mid].append(s)
        lk = s.get("locked")
        if lk and str(lk) in gid_to_idx:
            gi = gid_to_idx[str(lk)]
            if mid:
                locked_by_group_major[gi][mid] += 1
            locked_advisors_by_group[gi].add(str(s["advisor"]))

    active_majors = sorted(
        [m for m in stu_by_major.keys() if m and m in major_map],
        key=lambda m: (-len(stu_by_major[m]), m),
    )
    avg_size = max(1.0, N / max(1, G))

    # 每个专业依靠允许范围内正式教师最多能支撑的组数（每组至少 2 名主专业/替代教师）
    major_max_groups: dict[str, int] = {}
    for m in active_majors:
        allowed = effective_allowed_majors(m, major_map)
        avail_t = sum(1 for t in formal_teachers if any(am in t.major_ids for am in allowed))
        major_max_groups[m] = avail_t // 2

    # 计算每个专业按学生人数最自然的组数配额（最大余数法，受限于教师供给）
    def _compute_quotas(prefer_teacher_supply: bool) -> dict[str, int]:
        quotas: dict[str, int] = {}
        assigned_lock = Counter(
            locked_by_group_major[gi].most_common(1)[0][0]
            for gi in locked_by_group_major
            if locked_by_group_major[gi]
        )
        raw_q: dict[str, float] = {}
        for m in active_majors:
            if prefer_teacher_supply:
                direct_t = sum(1 for t in formal_teachers if m in t.major_ids)
                raw_q[m] = 0.65 * (len(stu_by_major[m]) / avg_size) + 0.35 * (direct_t / 3.0)
            else:
                raw_q[m] = len(stu_by_major[m]) / avg_size

        for m in active_majors:
            q0 = max(assigned_lock[m], int(math.floor(raw_q[m])))
            quotas[m] = min(q0, max(assigned_lock[m], major_max_groups.get(m, 0)))

        rem = G - sum(quotas.values())
        while rem > 0:
            cands = [m for m in active_majors if quotas[m] < major_max_groups.get(m, 0)]
            if not cands:
                cands = active_majors
            pick = max(cands, key=lambda m: (raw_q[m] - quotas[m], len(stu_by_major[m]), m))
            quotas[pick] += 1
            rem -= 1

        while sum(quotas.values()) > G:
            cands = [m for m in active_majors if quotas[m] > assigned_lock[m]]
            pick = max(cands, key=lambda m: (quotas[m] - raw_q[m], quotas[m]))
            quotas[pick] -= 1

        return quotas

    def _build_specs(quotas: dict[str, int], all_mixed: bool) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = [
            {
                "group_id": str(groups[gi]["id"]),
                "main_major_id": None,
                "is_mixed": False,
                "minority_majors": set(),
                "forbidden_teachers": set(locked_advisors_by_group.get(gi, set())),
            }
            for gi in range(G)
        ]
        used_q: Counter[str] = Counter()
        for gi in range(G):
            if locked_by_group_major.get(gi):
                mm = locked_by_group_major[gi].most_common(1)[0][0]
                specs[gi]["main_major_id"] = mm
                used_q[mm] += 1
                if len(locked_by_group_major[gi]) > 1:
                    specs[gi]["is_mixed"] = True
                    specs[gi]["minority_majors"].update(
                        m for m in locked_by_group_major[gi] if m != mm
                    )

        free_gis = [gi for gi in range(G) if specs[gi]["main_major_id"] is None]
        fi = 0
        for m in active_majors:
            need = max(0, quotas.get(m, 0) - used_q[m])
            for _ in range(need):
                if fi < len(free_gis):
                    specs[free_gis[fi]]["main_major_id"] = m
                    fi += 1

        if all_mixed:
            for gi in range(G):
                mm = specs[gi]["main_major_id"]
                specs[gi]["is_mixed"] = True
                specs[gi]["minority_majors"] = {m for m in active_majors if m != mm}
        else:
            # 仅对每个专业最后 1 组开放混合（保持绝大多数组为纯专业组，同时允许吸收跨簇余数教师）
            last_gi_by_major: dict[str, int] = {}
            for gi, sp in enumerate(specs):
                if sp["main_major_id"]:
                    last_gi_by_major[sp["main_major_id"]] = gi
            for mm, gi in last_gi_by_major.items():
                specs[gi]["is_mixed"] = True
                specs[gi]["minority_majors"] = {m for m in active_majors if m != mm}

        return specs

    blueprints: list[list[dict[str, Any]]] = []
    q1 = _compute_quotas(prefer_teacher_supply=False)
    q2 = _compute_quotas(prefer_teacher_supply=True)
    # 优先放高可行性的按专业尾组混合与全混合蓝图，兼顾纯专业组质量与求解速度
    blueprints.append(_build_specs(q2, all_mixed=False))
    blueprints.append(_build_specs(q2, all_mixed=True))
    if q1 != q2:
        blueprints.append(_build_specs(q1, all_mixed=False))
        blueprints.append(_build_specs(q1, all_mixed=True))
    return blueprints


def _inspect_group_teacher_structure(
    chair_id: str,
    member_ids: list[str],
    main_major_id: str,
    teacher_by_id: dict[str, TeacherDef],
    major_map: dict[str, MajorDef],
) -> tuple[bool, set[str]]:
    """检查一组 3 位评委对主专业的覆盖模式。

    返回 (all_three_match_main, third_teacher_major_ids)：
    - 若 all_three_match_main=True：3 位教师都在主专业允许范围内，只要组内主专业人数严格最多即可；
    - 若 all_three_match_main=False：恰好 2 位匹配主专业，第 3 位教师专业为 third_teacher_major_ids，
      组内必须至少包含 1 名属于 third_teacher_major_ids 的学生，且主专业人数严格最多！
    """
    allowed_main = effective_allowed_majors(main_major_id, major_map)
    triple = [chair_id] + list(member_ids)
    non_main = [
        tid
        for tid in triple
        if _teacher_matches_major_direct_or_sub(
            teacher_by_id[tid], main_major_id, allowed_main
        )[0]
        == "none"
    ]
    if not non_main:
        return True, set()
    if len(non_main) == 1:
        return False, set(teacher_by_id[non_main[0]].major_ids)
    return False, set()


def _solve_students_for_fixed_teachers(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    group_ext: dict[str, GroupExtDef],
    students: list[dict[str, Any]],
    target_diff: int,
    main_majors_by_gi: list[str],
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.perf_counter,
    cancel_event: Any = None,
) -> tuple[dict[str, str] | None, str]:
    """在固定教师编组与目标极差下，用带截止/取消检查点的最小费用最大流求解学生分组。

    返回 (assignments | None, status)，其中 status ∈ {'ok', 'infeasible', 'timeout', 'cancelled'}：
    - 大规模（N*G > 10000）先走稀疏高亲和子图快速求解，再按需在剩余预算内兜底完整图；
    - 严守共享 deadline 与 cancel_event，绝不超预算卡死。
    """
    eff_deadline = deadline if deadline is not None else (clock() + 60.0)
    if cancel_event is not None and cancel_event.is_set():
        return None, "cancelled"
    if clock() > eff_deadline:
        return None, "timeout"

    G = len(groups)
    N = len(students)
    if N == 0:
        return {}, "ok"

    major_map = config.major_map()
    teacher_by_id = config.teacher_map()
    gid_to_idx = {str(g["id"]): i for i, g in enumerate(groups)}

    capacities = [int(g["capacity"]) for g in groups]
    locked_counts = [0] * G
    for s in students:
        lk = s.get("locked")
        if lk and str(lk) in gid_to_idx:
            locked_counts[gid_to_idx[str(lk)]] += 1

    target_sizes = _build_target_sizes(N, capacities, target_diff, locked_counts)
    if target_sizes is None:
        return None, "infeasible"

    group_teachers = [set(str(t) for t in g["teachers"]) for g in groups]
    group_chairs = [group_ext[str(g["id"])].chair_id or "" for g in groups]

    # 分析每组教师结构（是否 2+1 混合组、需要哪种少数专业学生）
    all3_match: list[bool] = []
    third_majors_req: list[set[str]] = []
    for gi, g in enumerate(groups):
        gid = str(g["id"])
        ge = group_ext[gid]
        a3, t3m = _inspect_group_teacher_structure(
            ge.chair_id or "",
            ge.member_ids,
            main_majors_by_gi[gi],
            teacher_by_id,
            major_map,
        )
        all3_match.append(a3)
        third_majors_req.append(t3m)

    # 为每个 2+1 组预选至少 1 名不与该组导师冲突的、属于 third_majors_req[gi] 的“锚定代表学生”
    stu_count_by_major = Counter(
        config.student_ext[str(s["id"])].major_id
        for s in students
        if str(s["id"]) in config.student_ext
    )
    pinned_for_third: dict[int, int] = {}  # stu_idx -> gi
    pinned_group_count: Counter[int] = Counter()

    for gi in range(G):
        if all3_match[gi]:
            continue
        t3m = third_majors_req[gi]
        if not t3m:
            return None, "infeasible"
        already = any(
            s.get("locked") == str(groups[gi]["id"])
            and str(s["id"]) in config.student_ext
            and config.student_ext[str(s["id"])].major_id in t3m
            for s in students
        )
        if already:
            continue
        cands: list[tuple[int, int]] = []
        for si, s in enumerate(students):
            if si in pinned_for_third or s.get("locked") is not None:
                continue
            sid = str(s["id"])
            smid = config.student_ext[sid].major_id if sid in config.student_ext else ""
            if smid in t3m and str(s["advisor"]) not in group_teachers[gi]:
                cands.append((-stu_count_by_major[smid], si))
        if not cands:
            return None, "infeasible"
        cands.sort()
        chosen_si = cands[0][1]
        pinned_for_third[chosen_si] = gi
        pinned_group_count[gi] += 1

    # 规划每个班级的首选目标组（同班集中引导）
    class_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    class_major: dict[str, str] = {}
    for s in students:
        sid = str(s["id"])
        sext = config.student_ext.get(sid)
        cls_name = sext.class_name if sext and sext.class_name else f"__solo_{sid}"
        mid = sext.major_id if sext else ""
        class_members[cls_name].append(s)
        if mid and cls_name not in class_major:
            class_major[cls_name] = mid

    rem_cap_plan = list(target_sizes)
    class_preferred_groups: dict[str, list[int]] = {}
    groups_by_main_major: dict[str, list[int]] = defaultdict(list)
    for gi in range(G):
        groups_by_main_major[main_majors_by_gi[gi]].append(gi)

    history_checked = bool(config.history_link.checked)
    history_map = config.history_link.chair_by_student if history_checked else {}

    for cls_name, members in sorted(
        class_members.items(), key=lambda kv: (-len(kv[1]), kv[0])
    ):
        cmid = class_major.get(cls_name, "")
        locked_votes = Counter(
            gid_to_idx[str(s["locked"])]
            for s in members
            if s.get("locked") and str(s["locked"]) in gid_to_idx
        )
        same_major_gis = list(groups_by_main_major.get(cmid, []))
        if not same_major_gis:
            t3_gis = [
                gi
                for gi in range(G)
                if not all3_match[gi] and cmid in third_majors_req[gi]
            ]
            same_major_gis = t3_gis or [gi for gi in range(G) if all3_match[gi]] or list(range(G))

        def _cls_hist_hits(gi_cand: int) -> int:
            if not history_checked:
                return 0
            ch = group_chairs[gi_cand]
            if not ch:
                return 0
            return sum(1 for m_stu in members if history_map.get(str(m_stu["id"])) == ch)

        ordered = sorted(
            same_major_gis,
            key=lambda gi: (-locked_votes.get(gi, 0), _cls_hist_hits(gi), -rem_cap_plan[gi], gi),
        )
        pref_list = ordered[:2]
        class_preferred_groups[cls_name] = pref_list
        if pref_list:
            take1 = min(len(members), max(0, rem_cap_plan[pref_list[0]]))
            rem_cap_plan[pref_list[0]] = max(0, rem_cap_plan[pref_list[0]] - take1)
            leftover = len(members) - take1
            if leftover > 0 and len(pref_list) > 1:
                rem_cap_plan[pref_list[1]] = max(0, rem_cap_plan[pref_list[1]] - leftover)

    # 预计算每组锁定非主专业人数
    locked_non_main_by_gi = [0] * G
    for s in students:
        lk = s.get("locked")
        if lk and str(lk) in gid_to_idx:
            gi = gid_to_idx[str(lk)]
            smid = config.student_ext[str(s["id"])].major_id if str(s["id"]) in config.student_ext else ""
            if smid != main_majors_by_gi[gi]:
                locked_non_main_by_gi[gi] += 1

    def _run_flow_pass(sparse_mode: bool) -> tuple[dict[str, str] | None, str]:
        if cancel_event is not None and cancel_event.is_set():
            return None, "cancelled"
        if clock() > eff_deadline:
            return None, "timeout"

        source = 0
        stu_offset = 1
        main_slot_offset = 1 + N
        other_slot_offset = 1 + N + G
        grp_offset = 1 + N + 2 * G
        sink = 1 + N + 3 * G
        mcmf = _BoundedMinCostMaxFlow(sink + 1)

        for gi in range(G):
            sz = target_sizes[gi]
            max_other = max(locked_non_main_by_gi[gi], (sz - 1) // 2)
            mcmf.add_edge(main_slot_offset + gi, grp_offset + gi, sz, 0)
            mcmf.add_edge(other_slot_offset + gi, grp_offset + gi, max_other, 0)
            mcmf.add_edge(grp_offset + gi, sink, sz, 0)

        for si, s in enumerate(students):
            if (si & 255) == 0:
                if cancel_event is not None and cancel_event.is_set():
                    return None, "cancelled"
                if clock() > eff_deadline:
                    return None, "timeout"
            sid = str(s["id"])
            adv = str(s["advisor"])
            lk = s.get("locked")
            sext = config.student_ext.get(sid)
            cls_name = sext.class_name if sext and sext.class_name else f"__solo_{sid}"
            smid = sext.major_id if sext else ""
            pref_list = class_preferred_groups.get(cls_name, [])
            pref_gi1 = pref_list[0] if len(pref_list) >= 1 else -1
            pref_gi2 = pref_list[1] if len(pref_list) >= 2 else -1
            prev_chair = history_map.get(sid) if history_checked else None

            mcmf.add_edge(source, stu_offset + si, 1, 0)

            if si in pinned_for_third:
                gi = pinned_for_third[si]
                cost = 500 + (25 if prev_chair and group_chairs[gi] == prev_chair else 0)
                mcmf.add_edge(stu_offset + si, other_slot_offset + gi, 1, cost)
                continue

            if lk is not None:
                cand_gis = [gid_to_idx[str(lk)]] if str(lk) in gid_to_idx else []
            elif sparse_mode:
                same_gis = groups_by_main_major.get(smid, [])
                if same_gis:
                    # 优先纳入首选班组 + 最多 10 个同主专业组，将 2000×60 边数从 120,000 压缩至 ~20,000
                    picked: list[int] = []
                    for pg in pref_list:
                        if pg not in picked:
                            picked.append(pg)
                    for gi_c in same_gis:
                        if gi_c not in picked:
                            picked.append(gi_c)
                        if len(picked) >= 12:
                            break
                    cand_gis = picked
                else:
                    cand_gis = [
                        gi_c
                        for gi_c in range(G)
                        if all3_match[gi_c] or smid in third_majors_req[gi_c]
                    ][:12]
            else:
                cand_gis = list(range(G))

            has_edge = False
            for gi in cand_gis:
                gid = str(groups[gi]["id"])
                if lk is not None and str(lk) != gid:
                    continue
                if adv in group_teachers[gi]:
                    continue

                is_main = smid == main_majors_by_gi[gi]
                if is_main:
                    dst_node = main_slot_offset + gi
                    if gi == pref_gi1:
                        cost = 0
                    elif gi == pref_gi2:
                        cost = 240
                    else:
                        cost = 1800
                else:
                    if not all3_match[gi] and smid not in third_majors_req[gi]:
                        continue
                    dst_node = other_slot_offset + gi
                    if gi == pref_gi1:
                        cost = 2400
                    elif gi == pref_gi2:
                        cost = 3200
                    else:
                        cost = 18000

                if prev_chair and group_chairs[gi] == prev_chair:
                    cost += 25

                mcmf.add_edge(stu_offset + si, dst_node, 1, cost)
                has_edge = True

            if not has_edge:
                return None, "infeasible"

        flow, _, flow_status = mcmf.solve(
            source,
            sink,
            max_flow_limit=N,
            deadline=eff_deadline,
            clock=clock,
            cancel_event=cancel_event,
        )
        if flow_status in ("timeout", "cancelled"):
            return None, flow_status
        if flow < N:
            return None, "infeasible"

        assignments: dict[str, str] = {}
        for si, s in enumerate(students):
            sid = str(s["id"])
            u = stu_offset + si
            for edge in mcmf.graph[u]:
                if edge.cap == 0:
                    if main_slot_offset <= edge.to < other_slot_offset:
                        gi = edge.to - main_slot_offset
                        assignments[sid] = str(groups[gi]["id"])
                        break
                    if other_slot_offset <= edge.to < grp_offset:
                        gi = edge.to - other_slot_offset
                        assignments[sid] = str(groups[gi]["id"])
                        break
        if len(assignments) != N:
            return None, "infeasible"
        return assignments, "ok"

    # 大规模场景先跑稀疏高亲和子图，未满流时再在剩余预算内兜底完整图
    if N * G > 10_000:
        res_sparse, st_sparse = _run_flow_pass(sparse_mode=True)
        if st_sparse in ("ok", "timeout", "cancelled"):
            return res_sparse, st_sparse
    return _run_flow_pass(sparse_mode=False)


def _objective_tuple(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    group_ext: dict[str, GroupExtDef],
    students: list[dict[str, Any]],
    assignments: dict[str, str],
) -> tuple[int, int, int, int]:
    """严格四级词典序目标：(人数极差, 班级拆分数, 专业拆分数, 历史组长重复数)。"""
    counts: Counter[str] = Counter(assignments.values())
    for g in groups:
        counts.setdefault(str(g["id"]), 0)
    size_diff = (max(counts.values()) - min(counts.values())) if counts else 0

    class_groups: dict[str, set[str]] = defaultdict(set)
    major_groups: dict[str, set[str]] = defaultdict(set)
    for sid, gid in assignments.items():
        sext = config.student_ext.get(sid)
        if sext:
            if sext.class_name:
                class_groups[sext.class_name].add(gid)
            if sext.major_id:
                major_groups[sext.major_id].add(gid)

    class_splits = sum(max(0, len(gs) - 1) for gs in class_groups.values())
    major_splits = sum(max(0, len(gs) - 1) for gs in major_groups.values())

    hist_repeats = 0
    if config.history_link.checked:
        hmap = config.history_link.chair_by_student
        for sid, gid in assignments.items():
            pc = hmap.get(sid)
            if pc and group_ext[gid].chair_id == pc:
                hist_repeats += 1

    return (size_diff, class_splits, major_splits, hist_repeats)


def _optimize_chair_roles_for_history(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    group_ext: dict[str, GroupExtDef],
    students: list[dict[str, Any]],
    assignments: dict[str, str],
) -> None:
    """组内组长/组员角色合法互换以降低历史组长重复数（原组长改任组员不计重复）。"""
    if not config.history_link.checked:
        return
    analysis = analyze_teacher_constraints(config, len(groups))
    teacher_by_id = analysis["teacher_by_id"]
    must_chair_ids = analysis["must_chair_ids"]
    member_only_ids = analysis["member_only_ids"]
    hmap = config.history_link.chair_by_student

    by_group: dict[str, list[str]] = defaultdict(list)
    for sid, gid in assignments.items():
        by_group[gid].append(sid)

    for g in groups:
        gid = str(g["id"])
        ge = group_ext[gid]
        if not ge.chair_id:
            continue
        triple = [ge.chair_id] + list(ge.member_ids)
        if any(t in must_chair_ids for t in triple):
            continue
        cands = [
            t
            for t in triple
            if t in teacher_by_id
            and teacher_by_id[t].can_chair
            and t not in member_only_ids
        ]
        if len(cands) <= 1:
            continue
        sids = by_group.get(gid, [])
        best_chair = min(
            cands,
            key=lambda tid: (sum(1 for sid in sids if hmap.get(sid) == tid), tid),
        )
        if best_chair != ge.chair_id:
            ge.member_ids = [t for t in triple if t != best_chair]
            ge.chair_id = best_chair
            g["teachers"] = [ge.chair_id, ge.member_ids[0], ge.member_ids[1]]


def _local_search_refine(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    group_ext: dict[str, GroupExtDef],
    students: list[dict[str, Any]],
    assignments: dict[str, str],
    max_allowed_diff: int,
    deadline: float,
    *,
    clock: Callable[[], float] = time.perf_counter,
    cancel_event: Any = None,
) -> dict[str, str]:
    """四级词典序局部搜索：严守全部硬约束（含主专业重算校验）与截止/取消检查点。"""
    if (cancel_event is not None and cancel_event.is_set()) or clock() > deadline:
        return dict(assignments)

    major_map = config.major_map()
    teacher_by_id = config.teacher_map()
    group_by_id = {str(g["id"]): g for g in groups}
    group_teachers = {str(g["id"]): set(str(t) for t in g["teachers"]) for g in groups}
    stu_by_id = {str(s["id"]): s for s in students}
    cur = dict(assignments)

    group_members: dict[str, set[str]] = {str(g["id"]): set() for g in groups}
    for sid, gid in cur.items():
        group_members[gid].add(sid)

    def _group_major_ok(gid: str) -> bool:
        ge = group_ext[gid]
        stu_majors = [
            config.student_ext[sid].major_id if sid in config.student_ext else ""
            for sid in group_members[gid]
        ]
        ev = evaluate_group_major_match(
            group_id=gid,
            student_major_ids=stu_majors,
            chair_id=ge.chair_id,
            member_ids=ge.member_ids,
            preferred_main_major_id=ge.preferred_main_major_id,
            major_map=major_map,
            teacher_by_id=teacher_by_id,
        )
        return bool(ev["ok"]) and not bool(ev["main_major_tie"])

    cur_obj = _objective_tuple(config, groups, group_ext, students, cur)

    for _pass in range(3):
        if (cancel_event is not None and cancel_event.is_set()) or clock() > deadline:
            break
        improved = False

        cls_g_counts: dict[str, Counter[str]] = defaultdict(Counter)
        for sid, gid in cur.items():
            sext = config.student_ext.get(sid)
            if sext and sext.class_name:
                cls_g_counts[sext.class_name][gid] += 1

        hmap = config.history_link.chair_by_student if config.history_link.checked else {}
        candidates: list[str] = []
        for sid, stu in stu_by_id.items():
            if stu.get("locked"):
                continue
            gid = cur[sid]
            sext = config.student_ext.get(sid)
            in_split_cls = bool(
                sext and sext.class_name and len(cls_g_counts[sext.class_name]) > 1
            )
            is_hist_rep = bool(hmap.get(sid) and group_ext[gid].chair_id == hmap.get(sid))
            if in_split_cls or is_hist_rep:
                candidates.append(sid)

        if not candidates:
            break

        for sid in candidates:
            if (cancel_event is not None and cancel_event.is_set()) or clock() > deadline:
                break
            src_gid = cur[sid]
            stu_a = stu_by_id[sid]
            adv_a = str(stu_a["advisor"])
            sext_a = config.student_ext.get(sid)
            cls_a = sext_a.class_name if sext_a else ""
            maj_a = sext_a.major_id if sext_a else ""

            target_gids: list[str] = []
            if cls_a and cls_a in cls_g_counts:
                for g_cand, _ in cls_g_counts[cls_a].most_common():
                    if g_cand != src_gid:
                        target_gids.append(g_cand)
            for g in groups:
                gid = str(g["id"])
                if gid != src_gid and gid not in target_gids:
                    target_gids.append(gid)

            moved_this = False
            for dst_gid in target_gids:
                if (cancel_event is not None and cancel_event.is_set()) or clock() > deadline:
                    break
                if adv_a in group_teachers[dst_gid]:
                    continue

                if len(group_members[dst_gid]) + 1 <= int(group_by_id[dst_gid]["capacity"]):
                    group_members[src_gid].remove(sid)
                    group_members[dst_gid].add(sid)
                    sizes = [len(ms) for ms in group_members.values()]
                    if max(sizes) - min(sizes) <= max_allowed_diff:
                        if _group_major_ok(src_gid) and _group_major_ok(dst_gid):
                            cur[sid] = dst_gid
                            new_obj = _objective_tuple(config, groups, group_ext, students, cur)
                            if new_obj < cur_obj:
                                cur_obj = new_obj
                                if cls_a:
                                    cls_g_counts[cls_a][src_gid] -= 1
                                    if cls_g_counts[cls_a][src_gid] <= 0:
                                        del cls_g_counts[cls_a][src_gid]
                                    cls_g_counts[cls_a][dst_gid] += 1
                                improved = True
                                moved_this = True
                                break
                            cur[sid] = src_gid
                    group_members[dst_gid].remove(sid)
                    group_members[src_gid].add(sid)

                partner_cands = [
                    psid
                    for psid in group_members[dst_gid]
                    if not stu_by_id[psid].get("locked")
                    and str(stu_by_id[psid]["advisor"]) not in group_teachers[src_gid]
                ]
                partner_cands.sort(
                    key=lambda psid: (
                        0
                        if (config.student_ext.get(psid) and config.student_ext[psid].major_id == maj_a)
                        else 1,
                        0
                        if (
                            config.student_ext.get(psid)
                            and config.student_ext[psid].class_name != cls_a
                        )
                        else 1,
                        psid,
                    )
                )
                for psid in partner_cands[:12]:
                    if (cancel_event is not None and cancel_event.is_set()) or clock() > deadline:
                        break
                    group_members[src_gid].remove(sid)
                    group_members[dst_gid].remove(psid)
                    group_members[src_gid].add(psid)
                    group_members[dst_gid].add(sid)
                    if _group_major_ok(src_gid) and _group_major_ok(dst_gid):
                        cur[sid] = dst_gid
                        cur[psid] = src_gid
                        new_obj = _objective_tuple(config, groups, group_ext, students, cur)
                        if new_obj < cur_obj:
                            cur_obj = new_obj
                            sext_p = config.student_ext.get(psid)
                            cls_p = sext_p.class_name if sext_p else ""
                            if cls_a:
                                cls_g_counts[cls_a][src_gid] -= 1
                                if cls_g_counts[cls_a][src_gid] <= 0:
                                    del cls_g_counts[cls_a][src_gid]
                                cls_g_counts[cls_a][dst_gid] += 1
                            if cls_p:
                                cls_g_counts[cls_p][dst_gid] -= 1
                                if cls_g_counts[cls_p][dst_gid] <= 0:
                                    del cls_g_counts[cls_p][dst_gid]
                                cls_g_counts[cls_p][src_gid] += 1
                            improved = True
                            moved_this = True
                            break
                        cur[sid] = src_gid
                        cur[psid] = dst_gid
                    group_members[src_gid].remove(psid)
                    group_members[dst_gid].remove(sid)
                    group_members[src_gid].add(sid)
                    group_members[dst_gid].add(psid)
                if moved_this:
                    break

        if not improved:
            break

    return cur


# ---------------------------------------------------------------------------
# 3. 联合自动分组主入口：教师自动分组 + 学生四级优先级排组 + 独立校验器复核
# ---------------------------------------------------------------------------


def solve_college_joint(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
    *,
    keep_existing_teachers: bool = False,
    time_limit_sec: float = 8.0,
    clock: Callable[[], float] = time.perf_counter,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """学院规则联合自动排组主入口。

    严格区分：
    - status == 'ok'：通过独立规则校验的合规解（注明尚未证明全局最优，附分阶段耗时 solve_ms / verify_ms）；
    - status == 'infeasible'：仅当存在数学必要条件矛盾或完备无截断搜索证伪时返回；
    - status == 'unknown'：预算到期（reason='timeout'）或启发式/分支截断未完备（reason='search_incomplete'）
      暂未找到方案，严禁误报无解；
    - status == 'cancelled'：用户主动取消，绝不携带或应用任何候选分配。
    """
    t0 = clock()
    deadline = t0 + max(0.0, float(time_limit_sec))

    if cancel_event is not None and cancel_event.is_set():
        return {
            "status": "cancelled",
            "reason": "cancelled",
            "issues": [],
            "solve_ms": 0.0,
            "verify_ms": 0.0,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    pre_issues: list[dict[str, Any]] = []
    for f in validate_major_catalog(config.majors):
        if f.severity == "error":
            pre_issues.append(f.to_dict())

    max_diff, diff_err = validate_max_size_diff_setting(config.rule_settings.max_size_diff)
    if diff_err is not None:
        pre_issues.append(diff_err.to_dict())

    G = len(groups)
    N = len(students)
    if G == 0:
        pre_issues.append(
            {"severity": "error", "code": "NO_GROUPS", "message": "答辩组列表不能为空"}
        )

    analysis = analyze_teacher_constraints(config, G)
    if not analysis["ok"]:
        pre_issues.extend(
            f.to_dict() for f in analysis["findings"] if f.severity == "error"
        )

    enabled_major_ids = {m.major_id for m in config.majors if m.enabled}
    missing_stu_majors: list[str] = []
    disabled_stu_majors: list[str] = []
    gid_set = {str(g["id"]) for g in groups}
    gid_cap = {str(g["id"]): int(g["capacity"]) for g in groups}
    gid_teachers = {str(g["id"]): set(str(t) for t in g.get("teachers") or []) for g in groups}
    locked_per_gid: Counter[str] = Counter()

    for s in students:
        sid = str(s["id"])
        sext = config.student_ext.get(sid)
        if sext is None or not sext.major_id:
            missing_stu_majors.append(sid)
        elif sext.major_id not in enabled_major_ids:
            disabled_stu_majors.append(sid)
        lk = s.get("locked")
        if lk is not None:
            lk_s = str(lk)
            if lk_s not in gid_set:
                pre_issues.append(
                    {
                        "severity": "error",
                        "code": "LOCKED_GROUP_INVALID",
                        "message": f"学生 {s.get('name', sid)}（{sid}）锁定到了不存在的答辩组 {lk_s}",
                    }
                )
            else:
                locked_per_gid[lk_s] += 1
                if keep_existing_teachers and str(s.get("advisor", "")) in gid_teachers[lk_s]:
                    pre_issues.append(
                        {
                            "severity": "error",
                            "code": "LOCKED_ADVISOR_CONFLICT",
                            "message": f"锁定冲突：学生 {s.get('name', sid)}（{sid}）已锁定在组 {lk_s}，但该组固定评委包含其指导教师 {s.get('advisor', '')}",
                        }
                    )

    for gid, lcnt in locked_per_gid.items():
        if lcnt > gid_cap[gid]:
            pre_issues.append(
                {
                    "severity": "error",
                    "code": "LOCKED_EXCEEDS_CAPACITY",
                    "message": f"组 {gid} 已锁定 {lcnt} 名学生，超出容量上限 {gid_cap[gid]} 人",
                }
            )

    if missing_stu_majors:
        pre_issues.append(
            {
                "severity": "error",
                "code": "STUDENT_MAJOR_MISSING",
                "message": (
                    f"有 {len(missing_stu_majors)} 名学生尚未配置专业"
                    f"（如：{'、'.join(missing_stu_majors[:5])}），请先补录后再自动排组"
                ),
            }
        )
    if disabled_stu_majors:
        pre_issues.append(
            {
                "severity": "error",
                "code": "STUDENT_MAJOR_DISABLED",
                "message": (
                    f"有 {len(disabled_stu_majors)} 名学生关联了已停用或未知专业"
                    f"（如：{'、'.join(disabled_stu_majors[:5])}），请重新关联启用专业"
                ),
            }
        )

    capacities = [int(g["capacity"]) for g in groups] if groups else []
    total_cap = sum(capacities)
    if N > total_cap:
        pre_issues.append(
            {
                "severity": "error",
                "code": "TOTAL_CAPACITY_SHORTAGE",
                "message": f"总容量不足：共 {N} 名学生，全部 {G} 组总容量仅 {total_cap} 人（缺少 {N - total_cap} 个名额）",
            }
        )

    min_possible_diff = _compute_min_possible_size_diff(N, capacities) if G > 0 else None
    if (
        diff_err is None
        and max_diff is not None
        and min_possible_diff is not None
        and min_possible_diff > max_diff
    ):
        pre_issues.append(
            {
                "severity": "error",
                "code": "MAX_SIZE_DIFF_IMPOSSIBLE",
                "message": (
                    f"最大人数差设置无解：{N} 名学生分 {G} 组，在当前各组容量下"
                    f"理论最小人数差为 {min_possible_diff} 人，无法满足设定上限 {max_diff} 人"
                    f"（建议将“各组最多相差人数”调整为至少 {min_possible_diff}，或调整组数/人数）"
                ),
                "details": {
                    "student_count": N,
                    "group_count": G,
                    "theoretical_min_diff": min_possible_diff,
                    "max_size_diff": max_diff,
                },
            }
        )

    if pre_issues:
        return {
            "status": "infeasible",
            "reason": "proven_infeasible",
            "issues": pre_issues,
            "solve_ms": round((clock() - t0) * 1000.0, 2),
            "verify_ms": 0.0,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    if N == 0:
        if keep_existing_teachers:
            tg_val = validate_teacher_groups(config, groups)
            if not tg_val["ok"]:
                return {
                    "status": "infeasible",
                    "reason": "proven_infeasible",
                    "issues": [f.to_dict() for f in tg_val["findings"] if f.severity == "error"],
                    "solve_ms": round((clock() - t0) * 1000.0, 2),
                    "verify_ms": 0.0,
                    "elapsed_ms": round((clock() - t0) * 1000.0, 2),
                }
            out_groups, out_gext = deepcopy(groups), deepcopy(config.group_ext)
        else:
            tg_sol = solve_teacher_groups(
                config,
                groups,
                deadline_override=deadline,
                clock=clock,
                cancel_event=cancel_event,
            )
            if tg_sol["status"] != "ok":
                return tg_sol
            out_groups, out_gext = tg_sol["groups"], tg_sol["group_ext"]
        t_v0 = clock()
        cfg_chk = deepcopy(config)
        cfg_chk.group_ext = out_gext
        audit = validate_college_assignment(cfg_chk, out_groups, [], {})
        verify_ms = round((clock() - t_v0) * 1000.0, 2)
        return {
            "status": "ok" if audit["ok"] else "infeasible",
            "reason": "ok" if audit["ok"] else "validation_rejected",
            "groups": out_groups,
            "group_ext": out_gext,
            "assignments": {},
            "validation": audit,
            "proved_optimal": True,
            "solve_ms": round((t_v0 - t0) * 1000.0, 2),
            "verify_ms": verify_ms,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    assert min_possible_diff is not None
    upper_diff = max_diff if max_diff is not None else min(N, min_possible_diff + 4)

    candidate_teacher_plans: list[tuple[list[dict[str, Any]], dict[str, GroupExtDef], list[str]]] = []
    failure_diagnostics: list[str] = []
    timed_out = False
    cancelled = False
    incomplete_search = False

    if keep_existing_teachers:
        tg_val = validate_teacher_groups(config, groups)
        if not tg_val["ok"]:
            return {
                "status": "infeasible",
                "reason": "proven_infeasible",
                "issues": [f.to_dict() for f in tg_val["findings"] if f.severity == "error"],
                "solve_ms": round((clock() - t0) * 1000.0, 2),
                "verify_ms": 0.0,
                "elapsed_ms": round((clock() - t0) * 1000.0, 2),
            }
        t_by_id = config.teacher_map()
        major_map = config.major_map()
        inferred_mains: list[str] = []
        stu_m_cnt = Counter(
            config.student_ext[str(s["id"])].major_id
            for s in students
            if str(s["id"]) in config.student_ext
        )
        for g in groups:
            tids = [str(t) for t in g["teachers"]]
            best_m = None
            best_score = (-1, -1, "")
            for mid in enabled_major_ids:
                al = effective_allowed_majors(mid, major_map)
                direct_c = sum(1 for tid in tids if mid in t_by_id[tid].major_ids)
                match_c = sum(
                    1
                    for tid in tids
                    if _teacher_matches_major_direct_or_sub(t_by_id[tid], mid, al)[0] != "none"
                )
                if match_c >= 2:
                    sc = (match_c, direct_c, stu_m_cnt.get(mid, 0))
                    if sc > best_score:
                        best_score = sc
                        best_m = mid
            inferred_mains.append(best_m or "")
        candidate_teacher_plans.append((deepcopy(groups), deepcopy(config.group_ext), inferred_mains))
    else:
        # 联合求解仅启发式探索有限蓝图，未找到方案时除非触发数学必要条件矛盾，不可声称绝对无解
        incomplete_search = True
        blueprints = _plan_group_major_blueprints(config, groups, students)
        for bp_idx, bp in enumerate(blueprints):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            rem_total = deadline - clock()
            if rem_total <= 0:
                timed_out = True
                break
            # 严格在共享总截止时间内切分单套蓝图上限，绝不给子步骤超额续命
            bp_slice = min(rem_total, 0.85 if len(blueprints) > 1 else rem_total)
            tg_sol = solve_teacher_groups(
                config,
                groups,
                group_specs=bp,
                deadline_override=min(deadline, clock() + bp_slice),
                clock=clock,
                cancel_event=cancel_event,
            )
            if tg_sol["status"] == "cancelled":
                cancelled = True
                break
            if tg_sol["status"] == "ok":
                main_mids = [sp["main_major_id"] or "" for sp in bp]
                candidate_teacher_plans.append((tg_sol["groups"], tg_sol["group_ext"], main_mids))
                if len(candidate_teacher_plans) >= 2:
                    break
            else:
                if tg_sol.get("timed_out") or tg_sol.get("reason") == "timeout":
                    timed_out = True
                for iss in tg_sol.get("issues", []):
                    msg = iss.get("message")
                    if msg and msg not in failure_diagnostics:
                        failure_diagnostics.append(msg)

        # 自由教师编组兜底（严格共享剩余 deadline，绝不额外续命 1.0 秒）
        if not cancelled and not candidate_teacher_plans:
            if clock() >= deadline:
                timed_out = True
            else:
                free_specs = [
                    {
                        "group_id": str(groups[gi]["id"]),
                        "forbidden_teachers": blueprints[0][gi]["forbidden_teachers"],
                    }
                    for gi in range(G)
                ]
                tg_sol = solve_teacher_groups(
                    config,
                    groups,
                    group_specs=free_specs,
                    deadline_override=deadline,
                    clock=clock,
                    cancel_event=cancel_event,
                )
                if tg_sol["status"] == "cancelled":
                    cancelled = True
                elif tg_sol["status"] == "ok":
                    t_by_id = config.teacher_map()
                    major_map = config.major_map()
                    stu_m_cnt = Counter(
                        config.student_ext[str(s["id"])].major_id
                        for s in students
                        if str(s["id"]) in config.student_ext
                    )
                    inferred_mains = []
                    for g in tg_sol["groups"]:
                        tids = [str(t) for t in g["teachers"]]
                        best_m = ""
                        best_sc = (-1, -1, -1)
                        for mid in enabled_major_ids:
                            al = effective_allowed_majors(mid, major_map)
                            mc = sum(
                                1
                                for tid in tids
                                if _teacher_matches_major_direct_or_sub(t_by_id[tid], mid, al)[0] != "none"
                            )
                            dc = sum(1 for tid in tids if mid in t_by_id[tid].major_ids)
                            if mc >= 2 and (mc, dc, stu_m_cnt.get(mid, 0)) > best_sc:
                                best_sc = (mc, dc, stu_m_cnt.get(mid, 0))
                                best_m = mid
                        inferred_mains.append(best_m)
                    candidate_teacher_plans.append(
                        (tg_sol["groups"], tg_sol["group_ext"], inferred_mains)
                    )
                elif tg_sol.get("timed_out") or tg_sol.get("reason") == "timeout":
                    timed_out = True

    if cancelled:
        return {
            "status": "cancelled",
            "reason": "cancelled",
            "issues": [],
            "solve_ms": round((clock() - t0) * 1000.0, 2),
            "verify_ms": 0.0,
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    best_result: dict[str, Any] | None = None
    best_obj: tuple[int, int, int, int, int] | None = None
    total_verify_ms = 0.0

    for target_diff in range(min_possible_diff, upper_diff + 1):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if clock() > deadline:
            timed_out = True
            break
        found_at_this_diff = False

        for cand_groups, cand_gext, main_mids in candidate_teacher_plans:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if clock() > deadline:
                timed_out = True
                break
            work_groups = deepcopy(cand_groups)
            work_gext = deepcopy(cand_gext)

            assignments, flow_st = _solve_students_for_fixed_teachers(
                config,
                work_groups,
                work_gext,
                students,
                target_diff,
                main_mids,
                deadline=deadline,
                clock=clock,
                cancel_event=cancel_event,
            )
            if flow_st == "cancelled":
                cancelled = True
                break
            if flow_st == "timeout":
                timed_out = True
                break
            if assignments is None:
                continue

            _optimize_chair_roles_for_history(
                config, work_groups, work_gext, students, assignments
            )

            rem_for_refine = max(0.0, deadline - clock())
            refine_cap = min(1.0, rem_for_refine * 0.5) if N >= 500 else min(1.2, rem_for_refine)
            refine_deadline = min(deadline, clock() + refine_cap)
            assignments = _local_search_refine(
                config,
                work_groups,
                work_gext,
                students,
                assignments,
                target_diff,
                refine_deadline,
                clock=clock,
                cancel_event=cancel_event,
            )
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            _optimize_chair_roles_for_history(
                config, work_groups, work_gext, students, assignments
            )

            t_v0 = clock()
            check_cfg = deepcopy(config)
            check_cfg.group_ext = work_gext
            validation = validate_college_assignment(
                check_cfg, work_groups, students, assignments
            )
            total_verify_ms += (clock() - t_v0) * 1000.0

            if not validation["ok"]:
                for f in validation["findings"]:
                    if f.get("severity") == "error":
                        msg = f.get("message", "")
                        if msg and msg not in failure_diagnostics:
                            failure_diagnostics.append(msg)
                continue

            m = validation["metrics"]
            obj = (
                int(m["size_diff"]),
                int(m["class_split_count"]),
                int(m["major_split_count"]),
                int(m["history_chair_repeat_count"] or 0),
                int(m["borrow_count"]),
            )
            found_at_this_diff = True
            elapsed_ms = round((clock() - t0) * 1000.0, 2)
            verify_ms_round = round(total_verify_ms, 2)
            solve_ms_round = round(max(0.0, elapsed_ms - verify_ms_round), 2)
            if best_obj is None or obj < best_obj:
                best_obj = obj
                best_result = {
                    "status": "ok",
                    "reason": "ok",
                    "groups": work_groups,
                    "group_ext": work_gext,
                    "assignments": assignments,
                    "validation": validation,
                    "proved_optimal": False,
                    "timed_out": clock() > deadline,
                    "search_note": (
                        f"已在限定时间内找到通过独立规则核验的合规方案（人数极差 {target_diff}，尚未证明全局最优）"
                    ),
                    "solve_ms": solve_ms_round,
                    "verify_ms": verify_ms_round,
                    "elapsed_ms": elapsed_ms,
                }
                # 若在理论最小人数差下已达成零拆班、零历史组长重复、零跨专业借用，无需重复试探次优教师蓝图
                if (
                    best_obj[0] == min_possible_diff
                    and best_obj[1] == 0
                    and best_obj[3] == 0
                    and best_obj[4] == 0
                ):
                    break

        if cancelled or (found_at_this_diff and best_result is not None):
            break

    # 用户主动取消时不自动返回或应用任何候选方案
    if cancelled:
        return {
            "status": "cancelled",
            "reason": "cancelled",
            "issues": [],
            "solve_ms": round(max(0.0, (clock() - t0) * 1000.0 - total_verify_ms), 2),
            "verify_ms": round(total_verify_ms, 2),
            "elapsed_ms": round((clock() - t0) * 1000.0, 2),
        }

    if best_result is not None:
        return best_result

    elapsed_ms = round((clock() - t0) * 1000.0, 2)
    verify_ms_round = round(total_verify_ms, 2)
    solve_ms_round = round(max(0.0, elapsed_ms - verify_ms_round), 2)

    # 严格区分超时/非完备探索（unknown）与确定无解（infeasible）
    if timed_out or clock() > deadline or incomplete_search:
        reason = "timeout" if (timed_out or clock() > deadline) else "search_incomplete"
        msg_user = (
            "本次计算时间已到，暂未找到可用方案。可重试或检查限制。"
            if reason == "timeout"
            else "在当前启发式搜索范围内暂未找到可用方案（尚未证明数学无解）。可重试或检查限制。"
        )
        return {
            "status": "unknown",
            "reason": reason,
            "message": msg_user,
            "issues": [
                {
                    "severity": "warning",
                    "code": "JOINT_SOLVE_TIMEOUT" if reason == "timeout" else "JOINT_SOLVE_INCOMPLETE",
                    "message": msg_user,
                }
            ],
            "suggestions": [
                "可延长计算预算后重试，或检查过紧的教师限制、专业供给与人数差上限",
                "已完整保留上次有效分组与未保存编辑，系统未自动改动任何规则",
            ],
            "timed_out": reason == "timeout",
            "solve_ms": solve_ms_round,
            "verify_ms": verify_ms_round,
            "elapsed_ms": elapsed_ms,
        }

    if not failure_diagnostics:
        failure_diagnostics.append(
            "在当前固定评委、导师回避、锁定学生、容量与最大人数差共同约束下确定无解"
        )
    suggestions = [
        "检查是否存在指导教师与学生锁定组别冲突，或该专业教师/组长人数不足",
        "检查是否有过紧的教师同组/禁同组限制导致无法覆盖各组主专业",
    ]
    if max_diff is not None:
        suggestions.append(
            f"当前“各组最多相差人数”上限为 {max_diff}，可适当调大该上限后重试"
        )
    return {
        "status": "infeasible",
        "reason": "proven_infeasible",
        "issues": [
            {
                "severity": "error",
                "code": "JOINT_SOLVE_INFEASIBLE",
                "message": msg,
            }
            for msg in failure_diagnostics[:8]
        ],
        "suggestions": suggestions,
        "solve_ms": solve_ms_round,
        "verify_ms": verify_ms_round,
        "elapsed_ms": elapsed_ms,
    }
