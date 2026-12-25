"""经管学院毕业论文答辩管理系统 —— 核心分组引擎。

本模块仅使用 Python 标准库实现离线、确定性、全局精确的答辩学生排组算法。
"""

from __future__ import annotations

from .models import Group, ProblemInput, SolveResult, Student
from .solver import solve_assignment, solve_from_dict

__all__ = [
    "Group",
    "Student",
    "ProblemInput",
    "SolveResult",
    "solve_assignment",
    "solve_from_dict",
]
