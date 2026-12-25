"""审计用的独立求解证明工具（纯标准库，不依赖 engine）。

两种互相独立的方法：
1. 网络流（带下界的最小费用流，原始-对偶 + Dinic 阻塞流）：
   对任意规模给出精确的可行性判定和最优目标值，结论有严格证明。
2. 穷举回溯：只用于小规模，作为网络流结果的第二套独立验证。

目标定义（按 docs/ROUND-01.md 理解）：
- 无旧安排：最小化 组人数最大值 - 组人数最小值（含空组）。
- 有旧安排：先最小化变动人数（仅统计 previous 中出现的学生），再最小化上述极差。
"""
from __future__ import annotations

import sys
import time
from collections import deque

from .model import Instance

INF = float("inf")


# --------------------------------------------------------------------------
# 最小费用流（支持 0 费用即纯最大流）
# --------------------------------------------------------------------------
class MinCostFlow:
    def __init__(self, n):
        self.n = n
        self.to, self.cap, self.cost, self.head, self.nxt = [], [], [], [-1] * n, []

    def add(self, u, v, cap, cost=0):
        eid = len(self.to)
        for a, b, c, w in ((u, v, cap, cost), (v, u, 0, -cost)):
            self.to.append(b)
            self.cap.append(c)
            self.cost.append(w)
            self.nxt.append(self.head[a])
            self.head[a] = len(self.to) - 1
        return eid

    def _spfa(self, s):
        dist = [INF] * self.n
        dist[s] = 0
        inq = [False] * self.n
        q = deque([s])
        inq[s] = True
        to, cap, cost, head, nxt = self.to, self.cap, self.cost, self.head, self.nxt
        while q:
            u = q.popleft()
            inq[u] = False
            du = dist[u]
            e = head[u]
            while e != -1:
                if cap[e] > 0:
                    v = to[e]
                    nd = du + cost[e]
                    if nd < dist[v]:
                        dist[v] = nd
                        if not inq[v]:
                            inq[v] = True
                            q.append(v)
                e = nxt[e]
        return dist

    def flow(self, s, t, limit=INF, deadline=None):
        """原始-对偶：每个阶段按最短路距离取零约化费用子图，在其上做 Dinic 阻塞流。"""
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old, 10 * self.n + 1000))
        try:
            total_flow, total_cost = 0, 0
            to, cap, cost, head, nxt = self.to, self.cap, self.cost, self.head, self.nxt
            while total_flow < limit:
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError
                dist = self._spfa(s)
                if dist[t] == INF:
                    break
                while total_flow < limit:
                    # 零约化费用子图上的分层 BFS
                    level = [-1] * self.n
                    level[s] = 0
                    q = deque([s])
                    while q:
                        u = q.popleft()
                        e = head[u]
                        while e != -1:
                            v = to[e]
                            if cap[e] > 0 and level[v] < 0 and dist[u] != INF and dist[u] + cost[e] == dist[v]:
                                level[v] = level[u] + 1
                                q.append(v)
                            e = nxt[e]
                    if level[t] < 0:
                        break
                    it = list(head)

                    def dfs(u, f):
                        if u == t:
                            return f
                        while it[u] != -1:
                            e = it[u]
                            v = to[e]
                            if cap[e] > 0 and level[v] == level[u] + 1 and dist[u] + cost[e] == dist[v]:
                                d = dfs(v, min(f, cap[e]))
                                if d > 0:
                                    cap[e] -= d
                                    cap[e ^ 1] += d
                                    return d
                            it[u] = nxt[e]
                        return 0

                    pushed_any = False
                    while total_flow < limit:
                        f = dfs(s, limit - total_flow)
                        if f <= 0:
                            break
                        pushed_any = True
                        total_flow += f
                        total_cost += f * dist[t]
                    if not pushed_any:
                        break
            return total_flow, total_cost
        finally:
            sys.setrecursionlimit(old)

    def reachable(self, s):
        seen = [False] * self.n
        seen[s] = True
        q = deque([s])
        while q:
            u = q.popleft()
            e = self.head[u]
            while e != -1:
                v = self.to[e]
                if self.cap[e] > 0 and not seen[v]:
                    seen[v] = True
                    q.append(v)
                e = self.nxt[e]
        return seen


# --------------------------------------------------------------------------
# 学生按（可选组集合, 旧组）压缩成类型，降低规模
# --------------------------------------------------------------------------
GONE = -1  # 旧组已不存在


def _student_types(inst: Instance):
    types = {}
    for s in inst.students:
        allowed = tuple(inst.allowed_groups(s))
        if s.id in inst.previous:
            prev = inst.group_index.get(inst.previous[s.id], GONE)
        else:
            prev = None
        types.setdefault((allowed, prev), []).append(s.id)
    return [(k[0], k[1], ids) for k, ids in sorted(types.items(), key=lambda kv: kv[1][0])]


def _move_cost(prev, g):
    if prev is None:
        return 0
    return 0 if prev == g else 1


def solve_with_bounds(inst: Instance, lo=0, hi=None, types=None, deadline=None):
    """在每组人数 ∈ [lo, min(容量, hi)] 下求最小变动人数。

    返回 (是否可行, 最小变动数, 分配字典)。
    """
    types = types if types is not None else _student_types(inst)
    G = len(inst.groups)
    n = len(inst.students)
    ups = [g.capacity if hi is None else min(g.capacity, hi) for g in inst.groups]
    if any(u < lo for u in ups):
        return False, None, None
    S, T, SS, TT = 0, 1, 2, 3
    base = 4
    gbase = base + len(types)
    net = MinCostFlow(gbase + G)
    net.add(T, S, n + G * lo + 1)
    net.add(S, TT, n)
    if lo > 0:
        net.add(SS, T, G * lo)
    tedges = []
    for ti, (allowed, prev, ids) in enumerate(types):
        net.add(SS, base + ti, len(ids))
        row = []
        for g in allowed:
            row.append((g, net.add(base + ti, gbase + g, len(ids), _move_cost(prev, g))))
        tedges.append(row)
    for g in range(G):
        if ups[g] - lo > 0:
            net.add(gbase + g, T, ups[g] - lo)
        if lo > 0:
            net.add(gbase + g, TT, lo)
    need = n + G * lo
    f, c = net.flow(SS, TT, need, deadline)
    if f < need:
        return False, None, None
    assign = {}
    for (allowed, prev, ids), row in zip(types, tedges):
        queue = list(ids)
        # 优先把“留在旧组”的流量分给学生，保证分配与费用一致
        row_sorted = sorted(row, key=lambda x: _move_cost(prev, x[0]))
        k = 0
        for g, eid in row_sorted:
            amount = net.cap[eid ^ 1]
            for sid in queue[k:k + amount]:
                assign[sid] = inst.groups[g].id
            k += amount
    return True, c, assign


def objective(inst: Instance, assign: dict):
    """返回 (变动人数, 极差, 各组人数列表)。assign 必须覆盖全部学生且组号有效。"""
    sizes = [0] * len(inst.groups)
    for sid, gid in assign.items():
        sizes[inst.group_index[gid]] += 1
    moves = sum(1 for sid, old in inst.previous.items() if assign.get(sid) != old)
    span = (max(sizes) - min(sizes)) if sizes else 0
    return moves, span, sizes


def flow_optimum(inst: Instance, time_limit=60.0):
    """用网络流精确求最优目标。返回字典：
    feasible: True/False/None(超时)
    moves / span: 最优值（有旧安排才有 moves 意义）
    assignment: 一组最优参考分配
    """
    deadline = time.monotonic() + time_limit
    n, G = len(inst.students), len(inst.groups)
    types = _student_types(inst)
    try:
        ok, best_moves, assign = solve_with_bounds(inst, types=types, deadline=deadline)
        if not ok:
            return {"feasible": False, "method": "网络流（最大流）"}
        if n == 0:
            return {"feasible": True, "moves": 0, "span": 0, "assignment": {}, "method": "网络流"}

        def feasible_span(d):
            hi_need = -(-n // G)
            for lo in range(max(0, hi_need - d), n // G + 1):
                ok2, c2, a2 = solve_with_bounds(inst, lo, lo + d, types, deadline)
                if ok2 and c2 == best_moves:
                    return a2
            return None

        d0 = 0 if n % G == 0 else 1
        found = None
        d = d0
        while d <= d0 + 2:
            found = feasible_span(d)
            if found is not None:
                break
            d += 1
        if found is None:
            lo_d, hi_d = d0 + 3, n  # d=n 时等价于无界约束，必然可行
            best = None
            while lo_d <= hi_d:
                mid = (lo_d + hi_d) // 2
                a = feasible_span(mid)
                if a is not None:
                    best, hi_d = (mid, a), mid - 1
                else:
                    lo_d = mid + 1
            d, found = best
        return {"feasible": True, "moves": best_moves, "span": d, "assignment": found,
                "method": "网络流（带下界最小费用流）"}
    except TimeoutError:
        return {"feasible": None, "method": "网络流（超时）"}


def explain_infeasible(inst: Instance, limit_ids=12):
    """给出无解的具体中文原因（基于 Hall 定理的最小割证据）。"""
    reasons = []
    for s in inst.students:
        if s.locked is not None:
            g = inst.groups[inst.group_index[s.locked]]
            if s.advisor in g.teachers:
                reasons.append(f"学生 {s.id} 锁定在组 {g.id}，但其指导教师 {s.advisor} 是该组评委（锁定与回避冲突）")
        elif not inst.allowed_groups(s):
            reasons.append(f"学生 {s.id} 的指导教师 {s.advisor} 出现在所有组，没有可回避的组")
    total_cap = sum(g.capacity for g in inst.groups)
    if total_cap < len(inst.students):
        reasons.append(f"总容量 {total_cap} 小于学生人数 {len(inst.students)}")
    locked_count = {}
    for s in inst.students:
        if s.locked is not None:
            locked_count[s.locked] = locked_count.get(s.locked, 0) + 1
    for g in inst.groups:
        if locked_count.get(g.id, 0) > g.capacity:
            reasons.append(f"组 {g.id} 锁定了 {locked_count[g.id]} 名学生，超过容量 {g.capacity}")
    if reasons:
        return reasons
    # Hall 违反集合：残量网络中从源点可达的学生类型
    types = _student_types(inst)
    G = len(inst.groups)
    S, T, base = 0, 1, 2
    gbase = base + len(types)
    net = MinCostFlow(gbase + G)
    for ti, (allowed, prev, ids) in enumerate(types):
        net.add(S, base + ti, len(ids))
        for g in allowed:
            net.add(base + ti, gbase + g, len(ids))
    for g in range(G):
        net.add(gbase + g, T, inst.groups[g].capacity)
    net.flow(S, T)
    seen = net.reachable(S)
    stu = [sid for ti, (_, _, ids) in enumerate(types) if seen[base + ti] for sid in ids]
    grp = [inst.groups[g] for g in range(G) if seen[gbase + g]]
    cap = sum(g.capacity for g in grp)
    shown = "、".join(stu[:limit_ids]) + ("等" if len(stu) > limit_ids else "")
    reasons.append(
        f"{len(stu)} 名学生（{shown}）在回避和锁定后只能进入组 "
        f"{'、'.join(g.id for g in grp) or '（无）'}，这些组总容量只有 {cap}，容纳不下"
    )
    return reasons


# --------------------------------------------------------------------------
# 穷举（小规模独立验证）
# --------------------------------------------------------------------------
def search_space(inst: Instance):
    size = 1
    for s in inst.students:
        size *= max(1, len(inst.allowed_groups(s)))
    return size


def describe_space(size):
    return str(size) if size < 10**12 else f"约 10^{len(str(size)) - 1}"


def exhaustive_optimum(inst: Instance, max_leaves=500_000):
    """穷举全部满足硬约束的分配，返回最优目标；空间过大返回 None。"""
    if search_space(inst) > max_leaves:
        return None
    G = len(inst.groups)
    studs = inst.students
    allowed = [inst.allowed_groups(s) for s in studs]
    prev = [inst.group_index.get(inst.previous[s.id], GONE) if s.id in inst.previous else None
            for s in studs]
    caps = [g.capacity for g in inst.groups]
    sizes = [0] * G
    cur = [0] * len(studs)
    best = {"key": None, "assign": None, "count": 0}

    def rec(i, moves):
        if i == len(studs):
            best["count"] += 1
            key = (moves, max(sizes) - min(sizes)) if G else (moves, 0)
            if best["key"] is None or key < best["key"]:
                best["key"] = key
                best["assign"] = {studs[j].id: inst.groups[cur[j]].id for j in range(len(studs))}
            return
        for g in allowed[i]:
            if sizes[g] < caps[g]:
                sizes[g] += 1
                cur[i] = g
                rec(i + 1, moves + (0 if prev[i] is None or prev[i] == g else 1))
                sizes[g] -= 1

    rec(0, 0)
    if best["key"] is None:
        return {"feasible": False, "solutions": 0, "method": "穷举"}
    return {"feasible": True, "moves": best["key"][0], "span": best["key"][1],
            "assignment": best["assign"], "solutions": best["count"], "method": "穷举"}
