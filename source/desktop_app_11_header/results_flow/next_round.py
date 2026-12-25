"""第七轮下一轮独立子项目生成、白名单复制、历史组长提取与父子版本差异检测。

核心要求（严格对齐 docs/ROUND-07.md P0 三 与 docs/round-07/ACCEPTANCE.md）：
1. 仅允许同届、同阶段次数加一（proposal 1->2、defense 1->2 等），严禁按开题补答名单直接创建毕业答辩项目；
2. 白名单复制必要学生资料（字符串学号保留前导零、姓名、精确导师编号、班级、专业）和经确认的专业目录配置；
   即使导师不担任本轮评委，也完整保留导师编号以便回避；
3. 严格清除：旧成绩、原始意见、公开/内部备注（PRIVATE-* 零泄露）、公开授权、确认状态、
   学生锁定、旧分组结果、旧教室/时间、答辩秘书与助理、整套预选评委；
4. 复用 extract_history_chairs_from_project 等价逻辑，从父项目指定分组版本的明确组长字段与分配关系提取历史组长，
   按入选学号过滤并保存单一生效来源；未知组长标为缺失，绝不按教师顺序猜；
5. 零人参加时只返回统计，绝不创建空项目；未全员明确去向（存在待定）默认拦截；
6. 独占创建新文件（同名拒绝覆盖），父项目完全只读不修改；已创建子项目绝不随父项目改变。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from ..college_rules.models import (
    STAGE_LABELS,
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    RuleSettings,
    StudentExtDef,
    TeacherDef,
)
from ..college_rules.storage import (
    create_college_project,
    extract_history_chairs_from_project,
    read_college_revision,
)
from .models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
    DECISION_PENDING,
    ResultFlowState,
    utc_now_iso,
)


def compute_next_round_plan(
    *,
    parent_snapshot: dict[str, Any],
    parent_cfg: CollegeRulesConfig,
    parent_rev: int,
    result_state: ResultFlowState,
    result_batch_rev: int,
) -> dict[str, Any]:
    """根据父项目当前已保存分组版本与教师确认的去向决定，计算下一轮候选名单与阻塞项（零写入）。"""
    meta = parent_snapshot.get("meta") or {}
    cohort = int(meta.get("cohort") or 2026)
    stage = str(meta.get("stage") or "proposal")
    cur_round = int(meta.get("round") or 1)
    next_round = cur_round + 1
    stage_cn = STAGE_LABELS.get(stage, stage)

    students = parent_snapshot.get("input", {}).get("students") or []
    assignments = (parent_snapshot.get("result") or {}).get("assignments") or {}
    teacher_map = parent_cfg.teacher_map()
    major_map = parent_cfg.major_map()

    participate_rows: list[dict[str, Any]] = []
    not_participate_ids: list[str] = []
    pending_ids: list[str] = []
    stale_ids: list[str] = []
    missing_chair_ids: list[str] = []
    blank_with_reason_ids: list[str] = []

    for stu in students:
        sid = str(stu["id"])
        dec = result_state.decisions.get(sid)
        decision_val = dec.next_round_decision if dec else DECISION_PENDING
        basis = (dec.decision_basis or "").strip() if dec else ""
        final_conc = (dec.final_conclusion or "").strip() if dec else ""
        stale = bool(dec.stale_invalidated) if dec else False

        if stale:
            stale_ids.append(sid)

        if decision_val == DECISION_PENDING:
            pending_ids.append(sid)
            continue
        if decision_val == DECISION_NOT_PARTICIPATE:
            not_participate_ids.append(sid)
            continue

        # 参加下一轮
        gid = str(assignments.get(sid) or "")
        gext = parent_cfg.group_ext.get(gid)
        prior_chair_id = gext.chair_id if (gext and gext.chair_id) else None
        if not prior_chair_id:
            missing_chair_ids.append(sid)
        if not final_conc and basis:
            blank_with_reason_ids.append(sid)

        sext = parent_cfg.student_ext.get(sid)
        major_id = sext.major_id if sext else ""
        major_name = major_map[major_id].name if major_id in major_map else major_id
        adv_id = str(stu.get("advisor") or "")
        adv_name = teacher_map[adv_id].name if adv_id in teacher_map else adv_id
        chair_name = (
            teacher_map[prior_chair_id].name
            if prior_chair_id and prior_chair_id in teacher_map
            else (prior_chair_id or "缺失（未记录组长）")
        )
        participate_rows.append(
            {
                "student_id": sid,
                "name": str(stu.get("name") or ""),
                "class_name": sext.class_name if sext else "",
                "major_id": major_id,
                "major_name": major_name,
                "advisor_id": adv_id,
                "advisor_name": adv_name,
                "parent_group_id": gid,
                "prior_chair_id": prior_chair_id or "",
                "prior_chair_name": chair_name,
                "final_conclusion": final_conc,
                "decision_basis": basis,
                "result_confirmed": bool(dec.result_confirmed) if dec else False,
            }
        )

    blockers: list[dict[str, Any]] = []
    if stale_ids:
        blockers.append(
            {
                "code": "STALE_DECISIONS_EXIST",
                "message": f"有 {len(stale_ids)} 名学生的确认已因分组或来源变动而失效，请先重新核对确认。",
                "student_ids": stale_ids[:20],
            }
        )
    if pending_ids:
        blockers.append(
            {
                "code": "PENDING_DECISIONS_EXIST",
                "message": f"仍有 {len(pending_ids)} 名学生的下一轮去向为“待定”，必须全员明确“参加”或“不参加”后才可创建下一轮项目。",
                "student_ids": pending_ids[:20],
            }
        )
    if len(participate_rows) == 0 and not pending_ids:
        blockers.append(
            {
                "code": "ZERO_PARTICIPANTS",
                "message": "本轮确认参加下一轮的学生为 0 人，仅展示统计，不创建空白答辩项目。",
                "student_ids": [],
            }
        )

    default_title = f"{cohort}届第{next_round}次{stage_cn}"
    return {
        "can_create": len(blockers) == 0 and len(participate_rows) > 0,
        "blockers": blockers,
        "parent_cohort": cohort,
        "parent_stage": stage,
        "parent_round": cur_round,
        "parent_grouping_rev": int(parent_rev),
        "parent_result_batch_rev": int(result_batch_rev),
        "target_cohort": cohort,
        "target_stage": stage,
        "target_round": next_round,
        "default_title": default_title,
        "counts": {
            "total": len(students),
            "participate": len(participate_rows),
            "not_participate": len(not_participate_ids),
            "pending": len(pending_ids),
            "stale": len(stale_ids),
            "missing_prior_chair": len(missing_chair_ids),
            "blank_conclusion_with_reason": len(blank_with_reason_ids),
        },
        "participants": participate_rows,
        "missing_chair_ids": missing_chair_ids,
    }


def build_and_create_next_round_project(
    *,
    parent_path: str | Path,
    parent_rev: int,
    parent_result_batch_rev: int,
    participant_ids: list[str],
    output_path: str | Path,
    title: str,
    group_count: int = 3,
    default_capacity: int | None = None,
    max_size_diff: int | None = 1,
    include_teacher_roster: bool = False,
    formal_teacher_ids: list[str] | None = None,
    reserve_teacher_ids: list[str] | None = None,
    chair_eligible_ids: list[str] | None = None,
    custom_teachers: list[dict[str, Any]] | None = None,
    link_parent_history: bool = True,
    note: str = "",
    expected_parent_project_id: str | None = None,
    expected_parent_batch_sha256: str | None = None,
    _before_publish_hook: Any = None,
) -> dict[str, Any]:
    """按严格白名单从父项目指定版本创建独立下一轮 .defense 项目。

    父项目仅以只读方式读取，绝不做任何改动；输出文件采用独占原子落盘，同名拒绝覆盖。
    在读取前与独占发布前两次核验父项目磁盘一致性（含跨进程锁），拦截过期名单。
    """
    from .storage import (
        StaleDiskStateError,
        project_cross_process_lock,
        verify_disk_consistency,
    )

    if not participant_ids:
        raise ValueError("参加下一轮的学生名单为空，禁止创建空白项目")
    if not isinstance(group_count, int) or isinstance(group_count, bool) or group_count < 1:
        raise ValueError("下一轮答辩组数必须为正整数")

    def _assert_parent_consistent_on_disk() -> None:
        chk = verify_disk_consistency(
            parent_path,
            expected_project_id=expected_parent_project_id,
            expected_grouping_rev=parent_rev,
            expected_batch_rev=parent_result_batch_rev,
            expected_batch_sha256=expected_parent_batch_sha256,
        )
        if not chk.get("ok"):
            raise StaleDiskStateError(str(chk.get("message") or "父项目磁盘状态已变化，已拦截建项"))
        disk_rf = chk.get("disk_result_state")
        if disk_rf is not None:
            disk_yes = {
                sid
                for sid, dec in disk_rf.decisions.items()
                if dec.next_round_decision == DECISION_PARTICIPATE
            }
            disk_pending = [
                sid
                for sid, dec in disk_rf.decisions.items()
                if dec.next_round_decision == DECISION_PENDING
            ]
            if disk_pending:
                raise StaleDiskStateError("父项目磁盘最新批次仍存在待定学生，已拦截建项")
            if disk_yes != set(str(x) for x in participant_ids):
                raise StaleDiskStateError(
                    "父项目磁盘最新批次的下一轮参加名单已发生变更，禁止按过期预览名单创建子项目"
                )

    with project_cross_process_lock(parent_path):
        _assert_parent_consistent_on_disk()
        loaded = read_college_revision(parent_path, rev=parent_rev)
    parent_snap = loaded["snapshot"]
    parent_cfg: CollegeRulesConfig | None = loaded["college_config"]
    if parent_cfg is None:
        raise ValueError("父项目缺少学院规则配置，无法创建下一轮项目")

    parent_meta = parent_snap.get("meta") or {}
    cohort = int(parent_meta.get("cohort") or 2026)
    stage = str(parent_meta.get("stage") or "proposal")
    parent_round = int(parent_meta.get("round") or 1)
    next_round = parent_round + 1
    stage_cn = STAGE_LABELS.get(stage, stage)

    # 1. 白名单复制学生基础身份与导师关联（绝不带入 locked、旧分组、旧成绩、意见或内部备注）
    parent_stu_by_id = {
        str(s["id"]): s for s in (parent_snap.get("input", {}).get("students") or [])
    }
    selected_set = set(str(x) for x in participant_ids)
    new_students: list[dict[str, Any]] = []
    new_student_ext: dict[str, StudentExtDef] = {}

    for sid in participant_ids:
        sid_s = str(sid)
        p_stu = parent_stu_by_id.get(sid_s)
        if p_stu is None:
            raise ValueError(f"入选学号 {sid_s} 不在父项目第 {parent_rev} 版学生名单中")
        # 严格白名单：仅 id / name / advisor，显式剔除 locked 及任何其他非白名单字段
        new_students.append(
            {
                "id": sid_s,
                "name": str(p_stu["name"]),
                "advisor": str(p_stu["advisor"]),
            }
        )
        p_ext = parent_cfg.student_ext.get(sid_s)
        if p_ext is not None:
            new_student_ext[sid_s] = StudentExtDef(
                student_id=sid_s,
                class_name=str(p_ext.class_name or ""),
                major_id=str(p_ext.major_id or ""),
            )
        else:
            new_student_ext[sid_s] = StudentExtDef(student_id=sid_s, class_name="", major_id="")

    # 2. 按设定组数生成干净的答辩组框架（不沿用旧教室、旧评委、旧秘书与旧助理）
    n_stu = len(new_students)
    if default_capacity is None:
        base_cap = (n_stu + group_count - 1) // group_count
        cap = max(1, base_cap + (int(max_size_diff) if isinstance(max_size_diff, int) and max_size_diff >= 0 else 1))
    else:
        cap = max(1, int(default_capacity))

    new_groups: list[dict[str, Any]] = []
    new_group_ext: dict[str, GroupExtDef] = {}
    for idx in range(1, group_count + 1):
        gid = f"G{idx:02d}"
        new_groups.append(
            {
                "id": gid,
                "room": f"待定教室{idx:02d}",
                "capacity": cap,
                "teachers": [f"待编{idx:02d}A", f"待编{idx:02d}B", f"待编{idx:02d}C"],
            }
        )
        new_group_ext[gid] = GroupExtDef(
            group_id=gid,
            chair_id=None,
            member_ids=[],
            secretary="",
            assistant="",
            preferred_main_major_id=None,
        )

    # 3. 教师名录处理：严禁默认预选整套评委！
    #    - 若提供 custom_teachers，使用显式传入教师；
    #    - 若显式勾选 include_teacher_roster=True，复制教师基本信息供老师挑选，但除非显式指定
    #      formal_teacher_ids / reserve_teacher_ids，否则全部默认为 excluded（未参评）；
    #    - 即使导师不在教师池中，学生对象上的 advisor 编号仍完整保留，保证回避生效。
    new_teachers: list[TeacherDef] = []
    if custom_teachers is not None:
        for td in custom_teachers:
            new_teachers.append(TeacherDef.from_dict(td))
    elif include_teacher_roster:
        formal_set = set(formal_teacher_ids or [])
        reserve_set = set(reserve_teacher_ids or [])
        chair_set = set(chair_eligible_ids) if chair_eligible_ids is not None else None
        for pt in parent_cfg.teachers:
            if pt.id in formal_set:
                st = "formal"
            elif pt.id in reserve_set:
                st = "reserve"
            else:
                st = "inactive"
            can_ch = (pt.id in chair_set) if chair_set is not None else bool(pt.can_chair)
            new_teachers.append(
                TeacherDef(
                    id=pt.id,
                    name=pt.name,
                    major_ids=list(pt.major_ids),
                    title=pt.title,
                    can_chair=can_ch,
                    status=st,
                )
            )

    # 4. 复用 extract_history_chairs_from_project 从父项目指定版本提取历史组长，并按入选学号精准过滤
    if link_parent_history:
        extracted = extract_history_chairs_from_project(parent_path, rev=parent_rev)
        if extracted.get("ok"):
            all_chairs: dict[str, str] = extracted.get("chair_by_student") or {}
            filtered_chairs = {
                sid: cid for sid, cid in all_chairs.items() if sid in selected_set and cid
            }
            history_link = HistoryLinkConfig(
                checked=True,
                source_label=str(extracted.get("source_label") or f"{cohort}届第{parent_round}次{stage_cn} · 第{parent_rev}版"),
                source_cohort=cohort,
                source_stage=stage,
                source_round=parent_round,
                source_rev=int(parent_rev),
                source_project_id=str(loaded.get("project_id") or ""),
                source_mixed_untraceable=False,
                chair_by_student=filtered_chairs,
            )
        else:
            # 父版本未记录明确组长：标记缺失/未核对，绝不按顺序猜测！
            history_link = HistoryLinkConfig(
                checked=False,
                source_label="",
                source_cohort=None,
                source_stage="",
                source_round=None,
                source_rev=None,
                source_project_id="",
                source_mixed_untraceable=False,
                chair_by_student={},
            )
    else:
        history_link = HistoryLinkConfig(checked=False)

    # 5. 组装独立子项目快照与规则配置（保留经确认的专业目录快照，记录血缘元数据）
    final_title = (title or "").strip() or f"{cohort}届第{next_round}次{stage_cn}"
    created_at = utc_now_iso()
    lineage = {
        "parent_project_id": str(loaded.get("project_id") or ""),
        "parent_title": str(parent_meta.get("title") or ""),
        "parent_path": str(Path(parent_path).resolve()),
        "parent_cohort": cohort,
        "parent_stage": stage,
        "parent_round": parent_round,
        "parent_grouping_rev": int(parent_rev),
        "parent_result_batch_rev": int(parent_result_batch_rev),
        "source_description": f"由 {parent_meta.get('title', '')}（第{parent_rev}版分组 / 第{parent_result_batch_rev}批决定）生成，入选 {n_stu} 人",
        "created_at": created_at,
    }

    child_snap = {
        "schema": 1,
        "meta": {
            "title": final_title,
            "cohort": cohort,
            "stage": stage,
            "round": next_round,
        },
        "input": {
            "groups": new_groups,
            "students": new_students,
        },
        "result": None,
    }

    child_cfg = CollegeRulesConfig(
        majors=deepcopy(parent_cfg.majors),
        teachers=new_teachers,
        constraints=[],  # 不沿用上一轮的特殊组合限制，由老师按本轮评委重设
        group_ext=new_group_ext,
        student_ext=new_student_ext,
        rule_settings=RuleSettings(
            max_size_diff=int(max_size_diff) if isinstance(max_size_diff, int) and not isinstance(max_size_diff, bool) else None
        ),
        history_link=history_link,
        last_solve_meta=None,
        lineage=lineage,
    )

    final_note = (note or "").strip() or lineage["source_description"]

    def _final_publish_guard() -> None:
        if _before_publish_hook is not None:
            _before_publish_hook()
        # 独占发布前在跨进程锁保护下做最终磁盘一致性终审，防止建项窗口期内父项目被其他窗口/进程修改
        with project_cross_process_lock(parent_path):
            _assert_parent_consistent_on_disk()

    created = create_college_project(
        output_path,
        child_snap,
        child_cfg,
        note=final_note,
        _before_publish_hook=_final_publish_guard,
    )
    return {
        "ok": True,
        "child_project_id": created["project_id"],
        "child_path": str(Path(output_path).resolve()),
        "child_title": final_title,
        "cohort": cohort,
        "stage": stage,
        "round": next_round,
        "student_count": n_stu,
        "group_count": group_count,
        "history_linked_count": len(history_link.chair_by_student),
        "history_missing_count": n_stu - len(history_link.chair_by_student),
        "lineage": lineage,
    }


def inspect_child_parent_diff(
    child_path: str | Path,
    parent_path: str | Path | None = None,
    *,
    parent_resolution_status: str = "",
    parent_resolution_message: str = "",
    candidate_paths: list[str] | None = None,
) -> dict[str, Any]:
    """只读检查子项目与父项目最新版本之间是否存在分组版本或结果批次差异（绝不修改子项目）。

    强身份与版本核验：
    - 若调用方已明确解析出非唯一/分叉/缺失状态（如 ambiguous_candidates / forked / missing），
      绝不回退读取旧电脑路径，也绝不按修改时间猜测；
    - 无论父路径来自解析结果还是 lineage 历史路径，均严格核对读取到的 project_id == parent_project_id
      及创建时记录的 parent_grouping_rev 有效存在，防止同名不同编号误关联；
    - 始终原样保留创建时记录的 parent_grouping_rev_at_creation 与 parent_result_batch_at_creation。
    """
    child_loaded = read_college_revision(child_path)
    child_cfg: CollegeRulesConfig | None = child_loaded.get("college_config")
    lineage = child_cfg.lineage if child_cfg else None
    if not lineage:
        return {"has_lineage": False, "has_parent_diff": False, "message": "该项目无父项目关联记录。"}

    snap_rev = int(lineage.get("parent_grouping_rev") or 0)
    snap_batch = int(lineage.get("parent_result_batch_rev") or 0)
    expected_pid = str(lineage.get("parent_project_id") or "").strip()

    # 若调用方已完成按编号解析并给出明确的不可用/多候选/分叉结论，直接如实汇报，绝不回退旧路径
    if parent_resolution_status and parent_resolution_status not in ("linked", "ok"):
        return {
            "has_lineage": True,
            "parent_accessible": False,
            "parent_status": parent_resolution_status,
            "has_parent_diff": False,
            "parent_grouping_rev_at_creation": snap_rev,
            "parent_result_batch_at_creation": snap_batch,
            "candidate_paths": list(candidate_paths or []),
            "lineage": lineage,
            "message": parent_resolution_message or "父项目当前无法唯一确认，子项目独立运行不受影响。",
        }

    p_path = Path(parent_path) if parent_path else Path(str(lineage.get("parent_path") or ""))
    if not str(p_path) or not p_path.is_file():
        return {
            "has_lineage": True,
            "parent_accessible": False,
            "parent_status": "missing",
            "has_parent_diff": False,
            "parent_grouping_rev_at_creation": snap_rev,
            "parent_result_batch_at_creation": snap_batch,
            "lineage": lineage,
            "message": "原父项目文件当前不可访问，子项目独立运行不受影响。",
        }

    from .storage import read_result_flow_state

    try:
        p_loaded = read_college_revision(p_path)
    except Exception as exc:
        return {
            "has_lineage": True,
            "parent_accessible": False,
            "parent_status": "error",
            "has_parent_diff": False,
            "parent_grouping_rev_at_creation": snap_rev,
            "parent_result_batch_at_creation": snap_batch,
            "lineage": lineage,
            "message": f"父项目文件读取失败（{exc}），子项目独立运行不受影响。",
        }

    actual_pid = str(p_loaded.get("project_id") or "").strip()
    if expected_pid and actual_pid != expected_pid:
        return {
            "has_lineage": True,
            "parent_accessible": False,
            "parent_status": "project_id_mismatch",
            "has_parent_diff": False,
            "parent_grouping_rev_at_creation": snap_rev,
            "parent_result_batch_at_creation": snap_batch,
            "lineage": lineage,
            "message": (
                f"检测到路径 {p_path.name} 的项目编号（{actual_pid[:8]}…）与记录的父项目编号（{expected_pid[:8]}…）不一致，"
                "已拒绝误关联，子项目独立运行不受影响。"
            ),
        }

    p_latest_rev = int(p_loaded["rev"])
    if snap_rev > 0 and p_latest_rev < snap_rev:
        return {
            "has_lineage": True,
            "parent_accessible": False,
            "parent_status": "version_mismatch",
            "has_parent_diff": False,
            "parent_grouping_rev_at_creation": snap_rev,
            "parent_result_batch_at_creation": snap_batch,
            "lineage": lineage,
            "message": (
                f"目标父项目最新版本（第 {p_latest_rev} 版）低于子项目创建时记录的父版本（第 {snap_rev} 版），"
                "可能指向旧副本，已拒绝误判差异。"
            ),
        }

    rf_info = read_result_flow_state(p_path)
    p_latest_batch = int(rf_info.get("latest_batch_rev") or 0)

    rev_changed = p_latest_rev != snap_rev
    batch_changed = p_latest_batch != snap_batch
    has_diff = rev_changed or batch_changed
    return {
        "has_lineage": True,
        "parent_accessible": True,
        "parent_status": "linked",
        "resolved_parent_path": str(p_path.resolve()),
        "has_parent_diff": has_diff,
        "parent_grouping_rev_at_creation": snap_rev,
        "parent_grouping_rev_latest": p_latest_rev,
        "parent_result_batch_at_creation": snap_batch,
        "parent_result_batch_latest": p_latest_batch,
        "lineage": lineage,
        "message": (
            f"父项目已有更新（创建时为分组第 {snap_rev} 版 / 结果第 {snap_batch} 批，当前最新为分组第 {p_latest_rev} 版 / 结果第 {p_latest_batch} 批）。"
            "当前子项目保持独立未连带改动，如需采用新名单请从父项目另建新子项目。"
            if has_diff
            else "父项目版本与创建本子项目时一致。"
        ),
    }
