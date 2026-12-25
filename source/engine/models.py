"""核心数据模型定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ResultStatus = Literal["ok", "invalid", "infeasible", "unknown"]


@dataclass(frozen=True)
class Group:
    """答辩组信息。"""

    id: str
    room: str
    teachers: tuple[str, ...]
    capacity: int

    @property
    def teacher_set(self) -> frozenset[str]:
        return frozenset(self.teachers)


@dataclass(frozen=True)
class Student:
    """待排组学生信息。"""

    id: str
    name: str
    advisor: str
    locked: str | None = None


@dataclass(frozen=True)
class ProblemInput:
    """经过完整校验的排组问题输入。"""

    groups: tuple[Group, ...]
    students: tuple[Student, ...]
    previous: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SolveResult:
    """符合项目共同格式的排组输出结果。"""

    status: ResultStatus
    assignments: dict[str, str] = field(default_factory=dict)
    moved: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "assignments": dict(self.assignments),
            "moved": list(self.moved),
            "issues": list(self.issues),
        }
