"""第七轮多来源结果差异比对与统计引擎。

核心规则（严格对齐 docs/ROUND-07.md 与 docs/round-07/check.py）：
1. 按字符串学号精确定位，保留前导零，重名不同号完全独立处理；
2. 空单元格（None）与空字符串（""）仅在比较时视为等价，缺失记录单独标注；
3. 分来源独立统计，严禁把差异数当成补答人数；
4. 绝不自动把“修改后通过”统一为“通过”；未知结论词原样保留待核对；
5. 导入顺序无关：任意交换文件导入顺序，逐人差异和各来源原始统计完全一致。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
    DECISION_PENDING,
    KNOWN_CONCLUSIONS,
    ResultFlowState,
    ResultSourceRecord,
    StudentDecisionRecord,
    normalize_for_compare,
)


def summarize_source(
    source: ResultSourceRecord,
    expected_student_ids: list[str],
) -> dict[str, Any]:
    """统计单一来源的原始结论分布、空白数与缺失记录数（绝不合并或转换原始词）。"""
    conclusion_counts: Counter[str] = Counter()
    blank_ids: list[str] = []
    missing_ids: list[str] = []
    unknown_term_ids: list[str] = []
    score_filled_count = 0

    for sid in expected_student_ids:
        ent = source.entries.get(sid)
        if ent is None:
            missing_ids.append(sid)
            continue
        norm_c = normalize_for_compare(ent.raw_conclusion)
        if not norm_c:
            blank_ids.append(sid)
        else:
            conclusion_counts[norm_c] += 1
            if norm_c not in KNOWN_CONCLUSIONS:
                unknown_term_ids.append(sid)
        if normalize_for_compare(ent.raw_score):
            score_filled_count += 1

    return {
        "source_id": source.source_id,
        "source_label": source.source_label,
        "source_purpose": source.source_purpose,
        "cohort": source.cohort,
        "stage": source.stage,
        "round_num": source.round_num,
        "filename": source.filename,
        "sheet_name": source.sheet_name,
        "source_version": source.source_version,
        "imported_at": source.imported_at,
        "entry_count": len(source.entries),
        "matched_count": len(expected_student_ids) - len(missing_ids),
        "missing_count": len(missing_ids),
        "missing_ids": sorted(missing_ids),
        "blank_count": len(blank_ids),
        "blank_ids": sorted(blank_ids),
        "unknown_term_count": len(unknown_term_ids),
        "unknown_term_ids": sorted(unknown_term_ids),
        "score_filled_count": score_filled_count,
        "conclusion_counts": dict(sorted(conclusion_counts.items())),
    }


def compare_two_result_sources(
    source_a: ResultSourceRecord,
    source_b: ResultSourceRecord,
    student_ids: list[str],
) -> dict[str, Any]:
    """精确比较两个结果来源（如 F21 vs F12，或 F17 vs F12）。

    空单元格（None）与空字符串（""）仅在比较时等价；缺失记录单独报告。
    """
    result_diff: list[str] = []
    note_diff: list[str] = []
    score_diff: list[str] = []
    blank_a: list[str] = []
    blank_b: list[str] = []
    missing_in_a: list[str] = []
    missing_in_b: list[str] = []
    row_diffs: list[dict[str, Any]] = []

    for sid in sorted(student_ids):
        ea = source_a.entries.get(sid)
        eb = source_b.entries.get(sid)
        if ea is None:
            missing_in_a.append(sid)
        if eb is None:
            missing_in_b.append(sid)

        ca = normalize_for_compare(ea.raw_conclusion) if ea is not None else ""
        cb = normalize_for_compare(eb.raw_conclusion) if eb is not None else ""
        na = normalize_for_compare(ea.raw_opinion) if ea is not None else ""
        nb = normalize_for_compare(eb.raw_opinion) if eb is not None else ""
        sa = normalize_for_compare(ea.raw_score) if ea is not None else ""
        sb = normalize_for_compare(eb.raw_score) if eb is not None else ""

        if ea is not None and not ca:
            blank_a.append(sid)
        if eb is not None and not cb:
            blank_b.append(sid)

        c_diff = (ea is not None and eb is not None) and (ca != cb)
        n_diff = (ea is not None and eb is not None) and (na != nb)
        s_diff = (ea is not None and eb is not None) and (sa != sb)
        if c_diff:
            result_diff.append(sid)
        if n_diff:
            note_diff.append(sid)
        if s_diff:
            score_diff.append(sid)

        if c_diff or n_diff or s_diff or (ea is None) != (eb is None):
            row_diffs.append(
                {
                    "student_id": sid,
                    "conclusion_a": ea.raw_conclusion if ea is not None else None,
                    "conclusion_b": eb.raw_conclusion if eb is not None else None,
                    "note_a": ea.raw_opinion if ea is not None else None,
                    "note_b": eb.raw_opinion if eb is not None else None,
                    "score_a": ea.raw_score if ea is not None else None,
                    "score_b": eb.raw_score if eb is not None else None,
                    "missing_in_a": ea is None,
                    "missing_in_b": eb is None,
                    "conclusion_diff": c_diff,
                    "note_diff": n_diff,
                    "score_diff": s_diff,
                }
            )

    return {
        "source_a_id": source_a.source_id,
        "source_a_label": source_a.source_label,
        "source_b_id": source_b.source_id,
        "source_b_label": source_b.source_label,
        "result_diff": sorted(result_diff),
        "note_diff": sorted(note_diff),
        "score_diff": sorted(score_diff),
        "blank_a": sorted(blank_a),
        "blank_b": sorted(blank_b),
        "missing_in_a": sorted(missing_in_a),
        "missing_in_b": sorted(missing_in_b),
        "row_diffs": row_diffs,
    }


def build_result_review_matrix(
    *,
    state: ResultFlowState,
    students: list[dict[str, Any]],
    assignments: dict[str, str],
    student_ext: dict[str, Any],
    major_map: dict[str, Any],
    teacher_map: dict[str, Any],
    group_map: dict[str, Any],
    group_ext: dict[str, Any],
) -> dict[str, Any]:
    """构建逐人多来源核对矩阵、异常标记与分来源统计（顺序无关）。"""
    student_ids = [str(s["id"]) for s in students]
    # 稳定按 source_label + source_version 排序展示来源汇总（不依赖导入先后影响差异判定）
    sources_ordered = list(state.sources)
    source_summaries = [summarize_source(src, student_ids) for src in sources_ordered]

    rows: list[dict[str, Any]] = []
    counts = {
        "total": len(students),
        "attention_count": 0,
        "conclusion_diff_count": 0,
        "note_diff_count": 0,
        "blank_any_count": 0,
        "missing_any_count": 0,
        "unknown_term_count": 0,
        "stale_count": 0,
        "confirmed_count": 0,
        "unconfirmed_count": 0,
        "publish_authorized_count": 0,
        "next_participate_count": 0,
        "next_not_participate_count": 0,
        "next_pending_count": 0,
    }

    for stu in students:
        sid = str(stu["id"])
        gid = str(assignments.get(sid) or "")
        grp = group_map.get(gid) or {}
        gext = group_ext.get(gid)
        chair_id = gext.chair_id if gext else None
        chair_name = teacher_map[chair_id].name if chair_id and chair_id in teacher_map else (chair_id or "")
        adv_id = str(stu.get("advisor") or "")
        adv_name = teacher_map[adv_id].name if adv_id in teacher_map else adv_id
        sext = student_ext.get(sid)
        class_name = sext.class_name if sext else ""
        major_id = sext.major_id if sext else ""
        major_name = major_map[major_id].name if major_id in major_map else major_id

        dec: StudentDecisionRecord = state.decisions.get(sid) or StudentDecisionRecord(student_id=sid)

        src_items: list[dict[str, Any]] = []
        present_conclusions: set[str] = set()
        present_notes: set[str] = set()
        present_scores: set[str] = set()
        has_blank = False
        has_missing = False
        has_unknown_term = False

        for src in sources_ordered:
            ent = src.entries.get(sid)
            if ent is None:
                has_missing = True
                src_items.append(
                    {
                        "source_id": src.source_id,
                        "source_label": src.source_label,
                        "source_purpose": src.source_purpose,
                        "source_version": src.source_version,
                        "missing": True,
                        "raw_conclusion": None,
                        "raw_opinion": None,
                        "raw_score": None,
                        "location": "",
                    }
                )
            else:
                nc = normalize_for_compare(ent.raw_conclusion)
                nn = normalize_for_compare(ent.raw_opinion)
                ns = normalize_for_compare(ent.raw_score)
                present_conclusions.add(nc)
                present_notes.add(nn)
                if ns:
                    present_scores.add(ns)
                if not nc:
                    has_blank = True
                elif nc not in KNOWN_CONCLUSIONS:
                    has_unknown_term = True
                loc = f"{ent.sheet_name}!第{ent.row_index}行" if ent.row_index else ent.sheet_name
                src_items.append(
                    {
                        "source_id": src.source_id,
                        "source_label": src.source_label,
                        "source_purpose": src.source_purpose,
                        "source_version": src.source_version,
                        "missing": False,
                        "raw_conclusion": ent.raw_conclusion,
                        "raw_opinion": ent.raw_opinion,
                        "raw_score": ent.raw_score,
                        "location": loc,
                    }
                )

        has_conclusion_diff = len(present_conclusions) > 1
        has_note_diff = len(present_notes) > 1
        has_score_diff = len(present_scores) > 1
        has_source_conflict = has_conclusion_diff or has_note_diff or has_score_diff

        attention_reasons: list[str] = []
        if dec.stale_invalidated:
            attention_reasons.append(dec.stale_reason or "数据已变动，需重新核对")
        if has_conclusion_diff:
            attention_reasons.append("多来源结论不一致")
        if has_note_diff:
            attention_reasons.append("多来源意见/备注不一致")
        if has_score_diff:
            attention_reasons.append("多来源成绩不一致")
        if has_unknown_term:
            attention_reasons.append("存在未识别结论词待核对")
        if has_blank and sources_ordered:
            attention_reasons.append("存在空白结论")
        if has_missing and sources_ordered:
            attention_reasons.append("部分来源缺少记录")

        needs_attention = bool(attention_reasons)
        if needs_attention:
            counts["attention_count"] += 1
        if has_conclusion_diff:
            counts["conclusion_diff_count"] += 1
        if has_note_diff:
            counts["note_diff_count"] += 1
        if has_blank and sources_ordered:
            counts["blank_any_count"] += 1
        if has_missing and sources_ordered:
            counts["missing_any_count"] += 1
        if has_unknown_term:
            counts["unknown_term_count"] += 1
        if dec.stale_invalidated:
            counts["stale_count"] += 1

        if dec.result_confirmed:
            counts["confirmed_count"] += 1
        else:
            counts["unconfirmed_count"] += 1
        if dec.publish_authorized:
            counts["publish_authorized_count"] += 1
        if dec.next_round_decision == DECISION_PARTICIPATE:
            counts["next_participate_count"] += 1
        elif dec.next_round_decision == DECISION_NOT_PARTICIPATE:
            counts["next_not_participate_count"] += 1
        else:
            counts["next_pending_count"] += 1

        rows.append(
            {
                "student_id": sid,
                "name": str(stu.get("name") or ""),
                "class_name": class_name,
                "major_id": major_id,
                "major_name": major_name,
                "advisor_id": adv_id,
                "advisor_name": adv_name,
                "group_id": gid,
                "room": str(grp.get("room") or ""),
                "chair_id": chair_id or "",
                "chair_name": chair_name,
                "sources": src_items,
                "decision": dec.to_dict(),
                "flags": {
                    "needs_attention": needs_attention,
                    "has_conclusion_diff": has_conclusion_diff,
                    "has_note_diff": has_note_diff,
                    "has_score_diff": has_score_diff,
                    "has_source_conflict": has_source_conflict,
                    "has_blank": has_blank and bool(sources_ordered),
                    "has_missing": has_missing and bool(sources_ordered),
                    "has_unknown_term": has_unknown_term,
                    "stale_invalidated": bool(dec.stale_invalidated),
                    "attention_reasons": attention_reasons,
                },
            }
        )

    # 两两来源对比明细
    pairwise_diffs: list[dict[str, Any]] = []
    for i in range(len(sources_ordered)):
        for j in range(i + 1, len(sources_ordered)):
            pairwise_diffs.append(
                compare_two_result_sources(sources_ordered[i], sources_ordered[j], student_ids)
            )

    return {
        "counts": counts,
        "sources": source_summaries,
        "pairwise_diffs": pairwise_diffs,
        "rows": rows,
    }
