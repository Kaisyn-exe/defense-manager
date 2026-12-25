"""核心答辩排组求解器。

算法概述（多项式时间全局精确求解）：
1. 显式预检：先捕获所有明显的硬约束冲突（总容量不足、锁定与回避冲突、
   无可用组、单组锁定超容量），直接证实无解并输出精准中文原因。
2. 无损等价类聚合：按 (允许组集合, 旧安排组别) 聚合学生，大幅压缩网络规模且保持完全等价。
3. 阶段一（可行性判定与最少移动数 M*）：
   构建二分图最小费用最大流网络（学生类 -> 允许组 -> 汇点），旧安排不变费用为 0、
   变动费用为 1。若最大流 < 学生总数，数学上严格证实无解，并通过最小割定位瓶颈子集；
   若满流，则得到全局严格最少移动人数 M*（首排无旧安排时 M* = 0）。
4. 阶段二（全局最小化最大组与最小组人数之差）：
   在固定移动数等于 M* 的前提下，利用带上下界费用惩罚的 MCMF 判定区间 [L, U] 可行性，
   先快速检验理论最小极差（0 或 1），否则通过最大可行下界 L_max、最小可行上界 U_min
   与剪枝双指针/二分精确求得全局最小极差 d* = U* - L*。
5. 阶段三（同极差下精细方差均衡与确定性还原）：
   在最优极差 d* 对应的可行区间上，叠加严格凸费用 sum(n_g^2)（拆分为单位增量 2k-1），
   保持层级优先级：下界满足 > 最少移动 M* > 最小极差 d* > 最小组人数方差，
   最后按确定性学号顺序还原每个学生的组别，并执行独立硬约束自检。
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from .flow import MinCostMaxFlow, SolverTimeoutError
from .models import Group, ProblemInput, SolveResult, Student
from .validator import validate_input


@dataclass(frozen=True)
class _StudentBucket:
    """具有相同允许组集合和旧安排的学生等价类。"""

    allowed_group_indices: tuple[int, ...]
    prev_group_index: int | None
    student_ids: tuple[str, ...]
    advisors: tuple[str, ...]
    locked_group_id: str | None


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise SolverTimeoutError("求解超过时间限制")


def _precheck_hard_constraints(
    groups: tuple[Group, ...],
    students: tuple[Student, ...],
) -> list[str]:
    """显式预检可直接判定的硬约束无解情形，收集所有冲突原因。"""
    issues: list[str] = []
    group_map = {g.id: g for g in groups}

    total_capacity = sum(g.capacity for g in groups)
    if total_capacity < len(students):
        deficit = len(students) - total_capacity
        issues.append(
            f"总容量不足：待排学生共 {len(students)} 人，所有答辩组总容量仅 {total_capacity} 人（缺口 {deficit} 人）"
        )

    locked_by_group: dict[str, list[str]] = {g.id: [] for g in groups}

    for student in students:
        if student.locked is not None:
            target_group = group_map[student.locked]
            locked_by_group[student.locked].append(student.id)
            if student.advisor in target_group.teacher_set:
                issues.append(
                    f"锁定与回避冲突：学生 {student.id}（{student.name}）锁定在组 {student.locked}，"
                    f"但其指导教师 {student.advisor} 为该组评委"
                )
        else:
            allowed = [g.id for g in groups if student.advisor not in g.teacher_set]
            if not allowed:
                issues.append(
                    f"回避冲突导致无可用组：学生 {student.id}（{student.name}）的指导教师 "
                    f"{student.advisor} 出现在全部可选答辩组评委中"
                )

    for group in groups:
        locked_sids = locked_by_group[group.id]
        if len(locked_sids) > group.capacity:
            preview = "、".join(locked_sids[:10])
            suffix = f" 等 {len(locked_sids)} 人" if len(locked_sids) > 10 else ""
            issues.append(
                f"锁定人数超容量：组 {group.id} 容量上限为 {group.capacity}，"
                f"但已锁定 {len(locked_sids)} 名学生（{preview}{suffix}）"
            )

    return issues


def _build_buckets(
    groups: tuple[Group, ...],
    students: tuple[Student, ...],
    previous: dict[str, str],
) -> list[_StudentBucket]:
    """按确定性规则将学生无损聚合为等价类。"""
    group_idx_map = {g.id: idx for idx, g in enumerate(groups)}
    grouped: dict[
        tuple[tuple[int, ...], int | None, str | None],
        list[Student],
    ] = {}

    for student in students:
        if student.locked is not None:
            allowed_indices = (group_idx_map[student.locked],)
        else:
            allowed_indices = tuple(
                idx
                for idx, g in enumerate(groups)
                if student.advisor not in g.teacher_set
            )
        prev_gid = previous.get(student.id)
        prev_idx = group_idx_map[prev_gid] if prev_gid is not None else None
        key = (allowed_indices, prev_idx, student.locked)
        grouped.setdefault(key, []).append(student)

    buckets: list[_StudentBucket] = []
    for key in sorted(
        grouped.keys(),
        key=lambda k: (k[0], -1 if k[1] is None else k[1], "" if k[2] is None else k[2]),
    ):
        members = grouped[key]
        allowed_indices, prev_idx, locked_gid = key
        student_ids = tuple(s.id for s in members)
        advisors = tuple(sorted({s.advisor for s in members}))
        buckets.append(
            _StudentBucket(
                allowed_group_indices=allowed_indices,
                prev_group_index=prev_idx,
                student_ids=student_ids,
                advisors=advisors,
                locked_group_id=locked_gid,
            )
        )
    return buckets


def _run_stage1_min_moves(
    groups: tuple[Group, ...],
    buckets: list[_StudentBucket],
    total_students: int,
    deadline: float | None,
) -> tuple[bool, int, list[int], MinCostMaxFlow, int, int, list[tuple[int, int]]]:
    """阶段一：求最大流（可行性）与全局最少移动人数 M*。

    返回:
        feasible, min_moves, group_counts, mcmf, source, bucket_offset, src_to_bucket_edges
    """
    _check_deadline(deadline)
    num_buckets = len(buckets)
    num_groups = len(groups)
    source = 0
    bucket_offset = 1
    group_offset = 1 + num_buckets
    sink = group_offset + num_groups

    mcmf = MinCostMaxFlow(sink + 1)
    src_to_bucket_edges: list[tuple[int, int]] = []
    group_to_sink_edges: list[tuple[int, int]] = []

    for b_idx, bucket in enumerate(buckets):
        b_node = bucket_offset + b_idx
        count = len(bucket.student_ids)
        src_to_bucket_edges.append(mcmf.add_edge(source, b_node, count, 0))
        for g_idx in bucket.allowed_group_indices:
            move_cost = (
                0
                if (bucket.prev_group_index is None or bucket.prev_group_index == g_idx)
                else 1
            )
            mcmf.add_edge(b_node, group_offset + g_idx, count, move_cost)

    for g_idx, group in enumerate(groups):
        group_to_sink_edges.append(
            mcmf.add_edge(group_offset + g_idx, sink, group.capacity, 0)
        )

    flow, cost = mcmf.solve(
        source=source,
        sink=sink,
        max_flow_limit=total_students,
        deadline=deadline,
    )
    group_counts = [
        groups[g_idx].capacity - mcmf.edge_remaining_cap(u, e_idx)
        for g_idx, (u, e_idx) in enumerate(group_to_sink_edges)
    ]
    return (
        flow == total_students,
        cost,
        group_counts,
        mcmf,
        source,
        bucket_offset,
        src_to_bucket_edges,
    )


def _diagnose_min_cut_infeasibility(
    groups: tuple[Group, ...],
    buckets: list[_StudentBucket],
    mcmf: MinCostMaxFlow,
    source: int,
    bucket_offset: int,
    src_to_bucket_edges: list[tuple[int, int]],
) -> list[str]:
    """利用最大流结束后的残余网络最小割，定位导致无解的精确约束瓶颈。"""
    reachable = mcmf.reachable_from(source)
    blocked_buckets: list[_StudentBucket] = []
    unassigned_count = 0

    for b_idx, bucket in enumerate(buckets):
        b_node = bucket_offset + b_idx
        u, e_idx = src_to_bucket_edges[b_idx]
        rem = mcmf.edge_remaining_cap(u, e_idx)
        if b_node in reachable:
            blocked_buckets.append(bucket)
        if rem > 0:
            unassigned_count += rem

    if not blocked_buckets:
        return [
            f"在满足回避、锁定与容量上限约束下无法完成全部学生分配（尚有 {unassigned_count} 人无法排入）"
        ]

    # 收集最小割 S 侧的所有学生及其允许组集合（根据最小割性质，这些组必然全部满载）
    blocked_students: list[str] = []
    involved_advisors: set[str] = set()
    allowed_g_indices: set[int] = set()
    for bucket in blocked_buckets:
        blocked_students.extend(bucket.student_ids)
        involved_advisors.update(bucket.advisors)
        allowed_g_indices.update(bucket.allowed_group_indices)

    allowed_groups = [groups[idx] for idx in sorted(allowed_g_indices)]
    allowed_cap = sum(g.capacity for g in allowed_groups)
    demand = len(blocked_students)
    deficit = demand - allowed_cap

    group_desc = "、".join(f"{g.id}(容量{g.capacity})" for g in allowed_groups) or "无"
    advisor_list = sorted(involved_advisors)
    advisor_preview = "、".join(advisor_list[:8])
    if len(advisor_list) > 8:
        advisor_preview += f" 等 {len(advisor_list)} 位导师"

    student_preview = "、".join(sorted(blocked_students)[:8])
    if len(blocked_students) > 8:
        student_preview += f" 等 {len(blocked_students)} 人"

    return [
        (
            f"容量与回避/锁定组合冲突（最小割证实无解）：涉及指导教师 {advisor_preview} 的 "
            f"{demand} 名学生（{student_preview}）受回避或锁定限制仅可排入组 [{group_desc}]，"
            f"但这些组总容量仅 {allowed_cap}，缺少 {deficit} 个名额"
        )
    ]


def _solve_interval(
    groups: tuple[Group, ...],
    buckets: list[_StudentBucket],
    total_students: int,
    min_moves: int,
    low: int,
    high: int,
    optimize_variance: bool,
    deadline: float | None,
) -> tuple[bool, list[int], list[list[tuple[int, int, int]]], MinCostMaxFlow | None, int]:
    """检验区间 [low, high] 在固定最小移动数 min_moves 下是否可行。

    当 optimize_variance=True 时，叠加严格凸费用 sum(n_g^2) 以最小化组人数方差。

    返回:
        feasible, group_counts, bucket_group_edges, mcmf, sum_squares
        其中 bucket_group_edges[b_idx] 为列表 [(g_idx, edge_idx, orig_cap), ...]
    """
    _check_deadline(deadline)
    num_groups = len(groups)
    if low < 0 or low > high or low * num_groups > total_students:
        return False, [], [], None, 0

    upper_caps: list[int] = []
    total_upper = 0
    for g in groups:
        if low > g.capacity:
            return False, [], [], None, 0
        ug = high if high < g.capacity else g.capacity
        upper_caps.append(ug)
        total_upper += ug

    if total_upper < total_students:
        return False, [], [], None, 0

    num_buckets = len(buckets)
    source = 0
    bucket_offset = 1
    group_offset = 1 + num_buckets
    sink = group_offset + num_groups

    if optimize_variance:
        # 严格权重层级：下界满足 (w_lb) > 最少移动 (w_move) > 组人数平方和 (2k-1)
        w_move = total_students * total_students + 1
        w_lb = (total_students + 1) * w_move
    else:
        w_move = 1
        w_lb = total_students + 1

    mcmf = MinCostMaxFlow(sink + 1)
    bucket_group_edges: list[list[tuple[int, int, int]]] = []

    for b_idx, bucket in enumerate(buckets):
        b_node = bucket_offset + b_idx
        count = len(bucket.student_ids)
        mcmf.add_edge(source, b_node, count, 0)
        edges_for_bucket: list[tuple[int, int, int]] = []
        for g_idx in bucket.allowed_group_indices:
            move_cost = (
                0
                if (bucket.prev_group_index is None or bucket.prev_group_index == g_idx)
                else w_move
            )
            _, e_idx = mcmf.add_edge(b_node, group_offset + g_idx, count, move_cost)
            edges_for_bucket.append((g_idx, e_idx, count))
        bucket_group_edges.append(edges_for_bucket)

    group_sink_edges: list[list[tuple[int, int, int]]] = []
    for g_idx in range(num_groups):
        g_node = group_offset + g_idx
        ug = upper_caps[g_idx]
        g_edges: list[tuple[int, int, int]] = []
        if low > 0:
            # 所有组均必须满足 >= low，前 low 单位对 sum(n_g^2) 的增量恒为常数 low^2
            u, e_idx = mcmf.add_edge(g_node, sink, low, 0)
            g_edges.append((u, e_idx, low))
        extra = ug - low
        if extra > 0:
            if optimize_variance:
                for k in range(low + 1, ug + 1):
                    u, e_idx = mcmf.add_edge(g_node, sink, 1, w_lb + (2 * k - 1))
                    g_edges.append((u, e_idx, 1))
            else:
                u, e_idx = mcmf.add_edge(g_node, sink, extra, w_lb)
                g_edges.append((u, e_idx, extra))
        group_sink_edges.append(g_edges)

    flow, cost = mcmf.solve(
        source=source,
        sink=sink,
        max_flow_limit=total_students,
        deadline=deadline,
    )
    if flow != total_students:
        return False, [], [], None, 0

    expected_excess = total_students - num_groups * low
    actual_excess = cost // w_lb
    if actual_excess != expected_excess:
        return False, [], [], None, 0

    rem_after_lb = cost % w_lb
    actual_moves = rem_after_lb // w_move
    if actual_moves != min_moves:
        return False, [], [], None, 0

    group_counts: list[int] = []
    for g_edges in group_sink_edges:
        used = 0
        for u, e_idx, orig_cap in g_edges:
            used += orig_cap - mcmf.edge_remaining_cap(u, e_idx)
        group_counts.append(used)

    sum_squares = sum(c * c for c in group_counts)
    return True, group_counts, bucket_group_edges, mcmf, sum_squares


def _reconstruct_assignments(
    groups: tuple[Group, ...],
    buckets: list[_StudentBucket],
    bucket_offset: int,
    bucket_group_edges: list[list[tuple[int, int, int]]],
    mcmf: MinCostMaxFlow,
    previous: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """根据网络流结果按确定性顺序还原每个学生的组别与变动名单。"""
    assignments_raw: dict[str, str] = {}

    for b_idx, bucket in enumerate(buckets):
        b_node = bucket_offset + b_idx
        student_cursor = 0
        for g_idx, e_idx, orig_cap in bucket_group_edges[b_idx]:
            sent = orig_cap - mcmf.edge_remaining_cap(b_node, e_idx)
            if sent <= 0:
                continue
            gid = groups[g_idx].id
            for offset in range(sent):
                sid = bucket.student_ids[student_cursor + offset]
                assignments_raw[sid] = gid
            student_cursor += sent
        if student_cursor != len(bucket.student_ids):
            raise RuntimeError(
                f"内部流量守恒异常：学生等价类 {b_idx} 应分配 {len(bucket.student_ids)} 人，"
                f"实际还原 {student_cursor} 人"
            )

    # 按学号字典序稳定输出
    assignments = {sid: assignments_raw[sid] for sid in sorted(assignments_raw.keys())}
    moved = [
        sid
        for sid in assignments
        if sid in previous and assignments[sid] != previous[sid]
    ]
    return assignments, moved


def _self_verify(
    problem: ProblemInput,
    assignments: dict[str, str],
    moved: list[str],
) -> None:
    """内部兜底硬约束自检，杜绝静默输出违规排组。"""
    group_map = {g.id: g for g in problem.groups}
    expected_sids = {s.id for s in problem.students}

    if set(assignments.keys()) != expected_sids:
        raise RuntimeError("内部自检失败：分配学号集合与输入学生不一致")

    counts: dict[str, int] = {g.id: 0 for g in problem.groups}
    for student in problem.students:
        gid = assignments[student.id]
        if gid not in group_map:
            raise RuntimeError(f"内部自检失败：学生 {student.id} 被分配到未知组 {gid}")
        group = group_map[gid]
        if student.advisor in group.teacher_set:
            raise RuntimeError(
                f"内部自检失败：学生 {student.id} 违反指导教师 {student.advisor} 回避规则"
            )
        if student.locked is not None and gid != student.locked:
            raise RuntimeError(
                f"内部自检失败：学生 {student.id} 未保留锁定组 {student.locked}"
            )
        counts[gid] += 1

    for group in problem.groups:
        if counts[group.id] > group.capacity:
            raise RuntimeError(
                f"内部自检失败：组 {group.id} 人数 {counts[group.id]} 超过容量 {group.capacity}"
            )

    expected_moved = sorted(
        sid
        for sid, prev_gid in problem.previous.items()
        if assignments[sid] != prev_gid
    )
    if moved != expected_moved:
        raise RuntimeError("内部自检失败：变动名单 moved 与实际分配不一致")


def solve_assignment(
    problem: ProblemInput,
    timeout_seconds: float | None = 30.0,
) -> SolveResult:
    """求解已通过校验的排组问题。

    参数:
        problem: 已通过 validate_input 校验的 ProblemInput。
        timeout_seconds: 最大求解时间（秒），None 表示不限时；超时返回 status="unknown"。
    """
    deadline = (
        time.monotonic() + timeout_seconds if timeout_seconds is not None else None
    )

    try:
        _check_deadline(deadline)

        # 按组号、学号字典序标准化，确保完全确定性复现
        groups = tuple(sorted(problem.groups, key=lambda g: g.id))
        students = tuple(sorted(problem.students, key=lambda s: s.id))
        previous = dict(problem.previous)

        # 0 名学生边界情形
        if len(students) == 0:
            return SolveResult(status="ok", assignments={}, moved=[], issues=[])

        # 显式硬约束预检
        precheck_issues = _precheck_hard_constraints(groups, students)
        if precheck_issues:
            return SolveResult(
                status="infeasible",
                assignments={},
                moved=[],
                issues=precheck_issues,
            )

        # 仅 1 个答辩组边界情形（预检已保证无回避冲突且容量足够）
        if len(groups) == 1:
            only_gid = groups[0].id
            assignments = {s.id: only_gid for s in students}
            moved = [
                sid
                for sid in assignments
                if sid in previous and assignments[sid] != previous[sid]
            ]
            _self_verify(problem, assignments, moved)
            return SolveResult(
                status="ok",
                assignments=assignments,
                moved=moved,
                issues=[],
            )

        total_students = len(students)
        num_groups = len(groups)
        buckets = _build_buckets(groups, students, previous)

        # 阶段一：判定可行性与全局最少移动人数 M*
        (
            feasible,
            min_moves,
            init_counts,
            stage1_mcmf,
            stage1_source,
            bucket_offset,
            src_to_bucket_edges,
        ) = _run_stage1_min_moves(groups, buckets, total_students, deadline)

        if not feasible:
            issues = _diagnose_min_cut_infeasibility(
                groups=groups,
                buckets=buckets,
                mcmf=stage1_mcmf,
                source=stage1_source,
                bucket_offset=bucket_offset,
                src_to_bucket_edges=src_to_bucket_edges,
            )
            return SolveResult(
                status="infeasible",
                assignments={},
                moved=[],
                issues=issues,
            )

        # 阶段二：在保持最少移动数 M* 的前提下，精确最小化 max(n_g) - min(n_g)
        ideal_low = total_students // num_groups
        ideal_high = (total_students + num_groups - 1) // num_groups
        ideal_diff = ideal_high - ideal_low

        max_possible_low = min(ideal_low, min(g.capacity for g in groups))
        max_possible_high = min(total_students, max(g.capacity for g in groups))

        best_low = min(init_counts)
        best_high = max(init_counts)
        best_diff = best_high - best_low

        # 快速路径：直接检验理论最小极差 (0 或 1)
        if best_diff == ideal_diff:
            best_low, best_high = ideal_low, ideal_high
            l_max, u_min = ideal_low, ideal_high
        else:
            ok_ideal, _, _, _, _ = _solve_interval(
                groups=groups,
                buckets=buckets,
                total_students=total_students,
                min_moves=min_moves,
                low=ideal_low,
                high=ideal_high,
                optimize_variance=False,
                deadline=deadline,
            )
            if ok_ideal:
                best_low, best_high, best_diff = ideal_low, ideal_high, ideal_diff
                l_max, u_min = ideal_low, ideal_high
            else:
                # 二分求最大可行下界 L_max
                lo, hi = 0, max_possible_low
                l_max = 0
                while lo <= hi:
                    mid = (lo + hi) // 2
                    ok, counts, _, _, _ = _solve_interval(
                        groups,
                        buckets,
                        total_students,
                        min_moves,
                        mid,
                        max_possible_high,
                        False,
                        deadline,
                    )
                    if ok:
                        l_max = mid
                        cur_low, cur_high = min(counts), max(counts)
                        if cur_high - cur_low < best_diff:
                            best_diff = cur_high - cur_low
                            best_low, best_high = cur_low, cur_high
                        lo = mid + 1
                    else:
                        hi = mid - 1

                # 二分求最小可行上界 U_min
                lo, hi = ideal_high, max_possible_high
                u_min = max_possible_high
                while lo <= hi:
                    mid = (lo + hi) // 2
                    ok, counts, _, _, _ = _solve_interval(
                        groups,
                        buckets,
                        total_students,
                        min_moves,
                        0,
                        mid,
                        False,
                        deadline,
                    )
                    if ok:
                        u_min = mid
                        cur_low, cur_high = min(counts), max(counts)
                        if cur_high - cur_low < best_diff:
                            best_diff = cur_high - cur_low
                            best_low, best_high = cur_low, cur_high
                        hi = mid - 1
                    else:
                        lo = mid + 1

                lower_bound_diff = max(ideal_diff, u_min - l_max)

                # 先检查理论下界组合 [L_max, U_min]
                if best_diff > lower_bound_diff:
                    ok_lb, counts, _, _, _ = _solve_interval(
                        groups,
                        buckets,
                        total_students,
                        min_moves,
                        l_max,
                        u_min,
                        False,
                        deadline,
                    )
                    if ok_lb:
                        best_low, best_high = l_max, u_min
                        best_diff = u_min - l_max

                # 若 L_max 与 U_min 存在耦合不可同时达成，用剪枝扫描 + 二分精确搜索全局最小极差
                if best_diff > lower_bound_diff:
                    for cand_low in range(l_max, -1, -1):
                        u_cap = min(max_possible_high, cand_low + best_diff - 1)
                        if u_cap < u_min:
                            break
                        ok_cap, counts, _, _, _ = _solve_interval(
                            groups,
                            buckets,
                            total_students,
                            min_moves,
                            cand_low,
                            u_cap,
                            False,
                            deadline,
                        )
                        if not ok_cap:
                            continue

                        # 在 [max(cand_low, u_min), u_cap] 内二分最小可行上界
                        sub_lo = max(cand_low, u_min)
                        sub_hi = min(u_cap, max(counts))
                        opt_high = sub_hi
                        while sub_lo <= sub_hi:
                            mid = (sub_lo + sub_hi) // 2
                            ok_mid, _, _, _, _ = _solve_interval(
                                groups,
                                buckets,
                                total_students,
                                min_moves,
                                cand_low,
                                mid,
                                False,
                                deadline,
                            )
                            if ok_mid:
                                opt_high = mid
                                sub_hi = mid - 1
                            else:
                                sub_lo = mid + 1

                        if opt_high - cand_low < best_diff:
                            best_diff = opt_high - cand_low
                            best_low, best_high = cand_low, opt_high
                            if best_diff == lower_bound_diff:
                                break

        # 阶段三：在全局最小极差 best_diff 的所有可行区间中，求方差 sum(n_g^2) 最小的确定性最优解
        cand_start = max(0, u_min - best_diff)
        cand_end = min(l_max, max_possible_high - best_diff)
        candidate_lows = list(range(cand_start, cand_end + 1))
        if best_low not in candidate_lows:
            candidate_lows.append(best_low)
            candidate_lows.sort()

        # 若候选区间过多（极端大极差耦合），优先保留围绕 best_low 与均值的候选区间，保证极速收敛
        if len(candidate_lows) > 15:
            candidate_lows = sorted(
                set(candidate_lows),
                key=lambda lv: (abs(lv - best_low), lv),
            )[:15]
            candidate_lows.sort()

        best_final_sq: int | None = None
        best_final_edges: list[list[tuple[int, int, int]]] | None = None
        best_final_mcmf: MinCostMaxFlow | None = None

        for cand_low in candidate_lows:
            cand_high = cand_low + best_diff
            ok, _, b_edges, mcmf_obj, sum_sq = _solve_interval(
                groups=groups,
                buckets=buckets,
                total_students=total_students,
                min_moves=min_moves,
                low=cand_low,
                high=cand_high,
                optimize_variance=True,
                deadline=deadline,
            )
            if ok and mcmf_obj is not None:
                if best_final_sq is None or sum_sq < best_final_sq:
                    best_final_sq = sum_sq
                    best_final_edges = b_edges
                    best_final_mcmf = mcmf_obj

        if best_final_edges is None or best_final_mcmf is None:
            raise RuntimeError("内部求解异常：已证实可行的最优区间未能还原最终流")

        assignments, moved = _reconstruct_assignments(
            groups=groups,
            buckets=buckets,
            bucket_offset=1,
            bucket_group_edges=best_final_edges,
            mcmf=best_final_mcmf,
            previous=previous,
        )
        _self_verify(problem, assignments, moved)

        return SolveResult(
            status="ok",
            assignments=assignments,
            moved=moved,
            issues=[],
        )

    except SolverTimeoutError:
        limit_desc = (
            f"{timeout_seconds:g} 秒" if timeout_seconds is not None else "设定时限"
        )
        return SolveResult(
            status="unknown",
            assignments={},
            moved=[],
            issues=[f"求解超时（超过时间限制 {limit_desc}），未能判定是否存在可行排组方案"],
        )


def solve_from_dict(
    data: Any,
    timeout_seconds: float | None = 30.0,
) -> SolveResult:
    """从原始 JSON 解析对象直接校验并求解。"""
    problem, issues = validate_input(data)
    if problem is None:
        return SolveResult(
            status="invalid",
            assignments={},
            moved=[],
            issues=issues,
        )
    return solve_assignment(problem, timeout_seconds=timeout_seconds)
