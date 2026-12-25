"""最小费用最大流求解器（纯 Python 标准库实现）。

采用 Successive Shortest Path（Dijkstra + Johnson 势能），要求初始边费用均非负。
特点：
1. 100% 确定性（按固定索引建图与出队顺序，无随机性）。
2. 内置超时检查，超时抛出 SolverTimeoutError，绝不冒充无解。
3. 支持残余网络最小割可达集合提取，用于无解归因诊断。
"""

from __future__ import annotations

from collections import deque
import heapq
import time


class SolverTimeoutError(TimeoutError):
    """求解过程超过时间限制。"""


class _Edge:
    __slots__ = ("to", "rev", "cap", "cost")

    def __init__(self, to: int, rev: int, cap: int, cost: int) -> None:
        self.to = to
        self.rev = rev
        self.cap = cap
        self.cost = cost


class MinCostMaxFlow:
    """支持非负初始费用的最小费用最大流网络。"""

    def __init__(self, num_nodes: int) -> None:
        self.num_nodes = num_nodes
        self.graph: list[list[_Edge]] = [[] for _ in range(num_nodes)]

    def add_edge(self, src: int, dst: int, cap: int, cost: int = 0) -> tuple[int, int]:
        """添加有向边，返回正向边索引 (src, edge_idx) 便于回溯流量。"""
        if cap < 0:
            raise ValueError(f"边容量不能为负数：{cap}")
        if cost < 0:
            raise ValueError(f"初始边费用不能为负数：{cost}")
        fwd_idx = len(self.graph[src])
        rev_idx = len(self.graph[dst])
        self.graph[src].append(_Edge(dst, rev_idx, cap, cost))
        self.graph[dst].append(_Edge(src, fwd_idx, 0, -cost))
        return src, fwd_idx

    def edge_remaining_cap(self, src: int, edge_idx: int) -> int:
        return self.graph[src][edge_idx].cap

    def solve(
        self,
        source: int,
        sink: int,
        max_flow_limit: int | None = None,
        deadline: float | None = None,
    ) -> tuple[int, int]:
        """求解从 source 到 sink 的最小费用最大流，返回 (total_flow, total_cost)。"""
        n = self.num_nodes
        graph = self.graph
        potential = [0] * n
        total_flow = 0
        total_cost = 0

        # 预先计算一个安全的大整数作为无穷大（Python 支持任意精度整数）
        max_edge_cost = 1
        for edges in graph:
            for e in edges:
                if e.cost > max_edge_cost:
                    max_edge_cost = e.cost
        inf = max_edge_cost * (n + 1) * 4 + 10**18

        while max_flow_limit is None or total_flow < max_flow_limit:
            if deadline is not None and time.monotonic() >= deadline:
                raise SolverTimeoutError("最小费用最大流求解超时")

            dist = [inf] * n
            prev_node = [-1] * n
            prev_edge = [-1] * n
            dist[source] = 0
            heap: list[tuple[int, int]] = [(0, source)]

            while heap:
                d, u = heapq.heappop(heap)
                if d != dist[u]:
                    continue
                pot_u = potential[u]
                for idx, edge in enumerate(graph[u]):
                    if edge.cap <= 0:
                        continue
                    v = edge.to
                    nd = d + edge.cost + pot_u - potential[v]
                    if nd < dist[v]:
                        dist[v] = nd
                        prev_node[v] = u
                        prev_edge[v] = idx
                        heapq.heappush(heap, (nd, v))

            if dist[sink] == inf:
                break

            for v in range(n):
                if dist[v] < inf:
                    potential[v] += dist[v]

            # 沿最短增广路找瓶颈流量
            push = inf if max_flow_limit is None else (max_flow_limit - total_flow)
            v = sink
            while v != source:
                u = prev_node[v]
                e = graph[u][prev_edge[v]]
                if e.cap < push:
                    push = e.cap
                v = u

            # 沿路径更新残余容量
            v = sink
            while v != source:
                u = prev_node[v]
                e = graph[u][prev_edge[v]]
                e.cap -= push
                graph[v][e.rev].cap += push
                v = u

            total_flow += push
            total_cost += push * potential[sink]

        return total_flow, total_cost

    def reachable_from(self, source: int) -> set[int]:
        """返回残余网络中从 source 沿剩余容量 > 0 的边可达的所有节点。"""
        visited: set[int] = {source}
        queue: deque[int] = deque([source])
        while queue:
            u = queue.popleft()
            for edge in self.graph[u]:
                if edge.cap > 0 and edge.to not in visited:
                    visited.add(edge.to)
                    queue.append(edge.to)
        return visited
