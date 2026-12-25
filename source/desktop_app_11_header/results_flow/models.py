"""第七轮（ROUND-07）答辩结果采集、多来源核对、教师独立确认与子项目血缘数据模型。

核心设计原则：
1. 原始来源（ResultSourceRecord）与教师最终确认（StudentDecisionRecord）物理分离；
2. 确认结果（result_confirmed）、允许公开（publish_authorized）、参加下一轮（next_round_decision）
   三个状态严格独立，默认均保守（False / False / "pending"）；
3. 原始意见（raw_opinion）绝不自动成为可公开备注（public_note）；
4. 空单元格（None）与空字符串（""）仅在差异比较时等价，存储时严格保留原文与是否缺失记录；
5. 不自动将“修改后通过”统一为“通过”，未知结论词原样保留待核对。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

RESULT_FLOW_SCHEMA_VERSION = 1

DECISION_PENDING = "pending"
DECISION_PARTICIPATE = "participate"
DECISION_NOT_PARTICIPATE = "not_participate"
VALID_NEXT_ROUND_DECISIONS = frozenset(
    {DECISION_PENDING, DECISION_PARTICIPATE, DECISION_NOT_PARTICIPATE}
)
NEXT_ROUND_DECISION_LABELS = {
    DECISION_PENDING: "待定",
    DECISION_PARTICIPATE: "参加",
    DECISION_NOT_PARTICIPATE: "不参加",
}

VALID_SOURCE_PURPOSES = frozenset(
    {"raw_opinion", "organized_result", "score_sheet", "manual_entry", "other"}
)
SOURCE_PURPOSE_LABELS = {
    "raw_opinion": "原始意见收集表",
    "organized_result": "整理版结果表",
    "score_sheet": "成绩登记表",
    "manual_entry": "教师手工录入",
    "other": "其他核对来源",
}

# 学院常见已知结论词（仅用于提示是否属于常见词，绝不自动改写未知词）
KNOWN_CONCLUSIONS = frozenset(
    {
        "通过",
        "修改后通过",
        "暂缓通过",
        "不通过",
        "未通过",
        "优秀",
        "良好",
        "中等",
        "及格",
        "不及格",
        "待复核",
    }
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_opt_str(value: Any) -> str | None:
    """保留 None（空单元格）与空字符串的区别；非 None 转为去除首尾多余空白的字符串。"""
    if value is None:
        return None
    return str(value).strip()


def normalize_for_compare(value: str | None) -> str:
    """仅在差异比较时将 None 与空字符串视为等价。"""
    if value is None:
        return ""
    return str(value).strip()


@dataclass
class RawStudentResultEntry:
    """单一来源中某名学生的原始记录（按字符串学号定位，保留前导零与原始坐标）。"""

    student_id: str
    raw_conclusion: str | None = None
    raw_opinion: str | None = None
    raw_score: str | None = None
    sheet_name: str = ""
    row_index: int | None = None
    conclusion_col: int | None = None
    opinion_col: int | None = None
    score_col: int | None = None
    batch_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "student_id": str(self.student_id),
            "raw_conclusion": self.raw_conclusion,
            "raw_opinion": self.raw_opinion,
            "raw_score": self.raw_score,
            "sheet_name": str(self.sheet_name or ""),
            "row_index": self.row_index,
            "conclusion_col": self.conclusion_col,
            "opinion_col": self.opinion_col,
            "score_col": self.score_col,
            "batch_id": str(self.batch_id or ""),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RawStudentResultEntry":
        return cls(
            student_id=str(data.get("student_id") or "").strip(),
            raw_conclusion=_clean_opt_str(data.get("raw_conclusion")),
            raw_opinion=_clean_opt_str(data.get("raw_opinion")),
            raw_score=_clean_opt_str(data.get("raw_score")),
            sheet_name=str(data.get("sheet_name") or ""),
            row_index=int(data["row_index"]) if isinstance(data.get("row_index"), int) else None,
            conclusion_col=int(data["conclusion_col"]) if isinstance(data.get("conclusion_col"), int) else None,
            opinion_col=int(data["opinion_col"]) if isinstance(data.get("opinion_col"), int) else None,
            score_col=int(data["score_col"]) if isinstance(data.get("score_col"), int) else None,
            batch_id=str(data.get("batch_id") or ""),
        )


@dataclass
class ResultSourceRecord:
    """一份独立的结果/意见来源批次（重导幂等、更新追加版本，绝不互相覆盖）。"""

    source_id: str
    source_label: str
    source_purpose: str  # raw_opinion | organized_result | score_sheet | manual_entry | other
    cohort: int
    stage: str  # proposal | defense
    round_num: int
    filename: str = ""
    sheet_name: str = ""
    content_sha256: str = ""
    source_version: int = 1
    imported_at: str = field(default_factory=utc_now_iso)
    entries: dict[str, RawStudentResultEntry] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": str(self.source_id),
            "source_label": str(self.source_label),
            "source_purpose": str(self.source_purpose),
            "cohort": int(self.cohort),
            "stage": str(self.stage),
            "round_num": int(self.round_num),
            "filename": str(self.filename or ""),
            "sheet_name": str(self.sheet_name or ""),
            "content_sha256": str(self.content_sha256 or ""),
            "source_version": int(self.source_version),
            "imported_at": str(self.imported_at or ""),
            "entries": {
                str(sid): ent.to_dict() for sid, ent in sorted(self.entries.items())
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResultSourceRecord":
        raw_entries = data.get("entries") or {}
        entries: dict[str, RawStudentResultEntry] = {}
        if isinstance(raw_entries, dict):
            for sid, ent_d in raw_entries.items():
                if isinstance(ent_d, dict):
                    ent = RawStudentResultEntry.from_dict(ent_d)
                    key = ent.student_id or str(sid).strip()
                    if key:
                        ent.student_id = key
                        entries[key] = ent
        return cls(
            source_id=str(data.get("source_id") or ""),
            source_label=str(data.get("source_label") or ""),
            source_purpose=str(data.get("source_purpose") or "other"),
            cohort=int(data.get("cohort") or 2026),
            stage=str(data.get("stage") or "proposal"),
            round_num=int(data.get("round_num") or 1),
            filename=str(data.get("filename") or ""),
            sheet_name=str(data.get("sheet_name") or ""),
            content_sha256=str(data.get("content_sha256") or ""),
            source_version=int(data.get("source_version") or 1),
            imported_at=str(data.get("imported_at") or ""),
            entries=entries,
        )


@dataclass
class StudentDecisionRecord:
    """按学号独立保存的教师最终确认、公开授权与下轮去向决定。"""

    student_id: str
    final_conclusion: str = ""
    public_note: str = ""
    internal_note: str = ""
    result_confirmed: bool = False
    publish_authorized: bool = False
    next_round_decision: str = DECISION_PENDING  # pending | participate | not_participate
    decision_basis: str = ""
    adopted_source_id: str = ""
    updated_at: str = ""
    stale_invalidated: bool = False
    stale_reason: str = ""
    revision_log: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "student_id": str(self.student_id),
            "final_conclusion": str(self.final_conclusion or ""),
            "public_note": str(self.public_note or ""),
            "internal_note": str(self.internal_note or ""),
            "result_confirmed": bool(self.result_confirmed),
            "publish_authorized": bool(self.publish_authorized),
            "next_round_decision": str(self.next_round_decision or DECISION_PENDING),
            "decision_basis": str(self.decision_basis or ""),
            "adopted_source_id": str(self.adopted_source_id or ""),
            "updated_at": str(self.updated_at or ""),
            "stale_invalidated": bool(self.stale_invalidated),
            "stale_reason": str(self.stale_reason or ""),
            "revision_log": deepcopy(self.revision_log),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StudentDecisionRecord":
        dec = str(data.get("next_round_decision") or DECISION_PENDING)
        if dec not in VALID_NEXT_ROUND_DECISIONS:
            dec = DECISION_PENDING
        return cls(
            student_id=str(data.get("student_id") or "").strip(),
            final_conclusion=str(data.get("final_conclusion") or ""),
            public_note=str(data.get("public_note") or ""),
            internal_note=str(data.get("internal_note") or ""),
            result_confirmed=bool(data.get("result_confirmed", False)),
            publish_authorized=bool(data.get("publish_authorized", False)),
            next_round_decision=dec,
            decision_basis=str(data.get("decision_basis") or ""),
            adopted_source_id=str(data.get("adopted_source_id") or ""),
            updated_at=str(data.get("updated_at") or ""),
            stale_invalidated=bool(data.get("stale_invalidated", False)),
            stale_reason=str(data.get("stale_reason") or ""),
            revision_log=deepcopy(data.get("revision_log") or []),
        )


@dataclass
class ChildProjectRecord:
    """父项目中保存的已创建下一轮子项目只读记录（不与子项目联动修改）。"""

    child_project_id: str
    child_title: str
    child_path: str
    cohort: int
    stage: str
    round_num: int
    parent_grouping_rev: int
    parent_result_batch_rev: int
    student_count: int
    student_ids: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "child_project_id": str(self.child_project_id),
            "child_title": str(self.child_title),
            "child_path": str(self.child_path),
            "cohort": int(self.cohort),
            "stage": str(self.stage),
            "round_num": int(self.round_num),
            "parent_grouping_rev": int(self.parent_grouping_rev),
            "parent_result_batch_rev": int(self.parent_result_batch_rev),
            "student_count": int(self.student_count),
            "student_ids": [str(x) for x in self.student_ids],
            "created_at": str(self.created_at or ""),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChildProjectRecord":
        return cls(
            child_project_id=str(data.get("child_project_id") or ""),
            child_title=str(data.get("child_title") or ""),
            child_path=str(data.get("child_path") or ""),
            cohort=int(data.get("cohort") or 2026),
            stage=str(data.get("stage") or "proposal"),
            round_num=int(data.get("round_num") or 2),
            parent_grouping_rev=int(data.get("parent_grouping_rev") or 1),
            parent_result_batch_rev=int(data.get("parent_result_batch_rev") or 0),
            student_count=int(data.get("student_count") or 0),
            student_ids=[str(x) for x in (data.get("student_ids") or [])],
            created_at=str(data.get("created_at") or ""),
        )


@dataclass
class ResultFlowState:
    """绑定到特定已保存分组版本（bound_grouping_rev）的完整结果收集与确认状态。"""

    schema_version: int = RESULT_FLOW_SCHEMA_VERSION
    bound_grouping_rev: int = 0
    bound_grouping_fingerprint: str = ""
    sources: list[ResultSourceRecord] = field(default_factory=list)
    decisions: dict[str, StudentDecisionRecord] = field(default_factory=dict)
    created_children: list[ChildProjectRecord] = field(default_factory=list)

    def ensure_students(self, student_ids: list[str]) -> None:
        for sid in student_ids:
            s = str(sid)
            if s not in self.decisions:
                self.decisions[s] = StudentDecisionRecord(student_id=s)

    def get_source(self, source_id: str) -> ResultSourceRecord | None:
        for s in self.sources:
            if s.source_id == source_id:
                return s
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "bound_grouping_rev": int(self.bound_grouping_rev),
            "bound_grouping_fingerprint": str(self.bound_grouping_fingerprint or ""),
            "sources": [s.to_dict() for s in self.sources],
            "decisions": {
                str(sid): dec.to_dict() for sid, dec in sorted(self.decisions.items())
            },
            "created_children": [c.to_dict() for c in self.created_children],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResultFlowState":
        sources = [
            ResultSourceRecord.from_dict(s)
            for s in (data.get("sources") or [])
            if isinstance(s, dict)
        ]
        decisions: dict[str, StudentDecisionRecord] = {}
        raw_dec = data.get("decisions") or {}
        if isinstance(raw_dec, dict):
            for sid, d in raw_dec.items():
                if isinstance(d, dict):
                    rec = StudentDecisionRecord.from_dict(d)
                    key = rec.student_id or str(sid).strip()
                    if key:
                        rec.student_id = key
                        decisions[key] = rec
        children = [
            ChildProjectRecord.from_dict(c)
            for c in (data.get("created_children") or [])
            if isinstance(c, dict)
        ]
        return cls(
            schema_version=int(data.get("schema_version") or RESULT_FLOW_SCHEMA_VERSION),
            bound_grouping_rev=int(data.get("bound_grouping_rev") or 0),
            bound_grouping_fingerprint=str(data.get("bound_grouping_fingerprint") or ""),
            sources=sources,
            decisions=decisions,
            created_children=children,
        )
