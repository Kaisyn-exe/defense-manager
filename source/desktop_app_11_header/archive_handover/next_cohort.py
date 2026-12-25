"""第八轮 P0 D：沿用上届已保存版本创建新一届独立项目（严格白名单、零跨届残留）。

核心规则（严格对齐 docs/ROUND-08.md P0 D 与 ACCEPTANCE.md 10–11）：
1. 默认仅带入专业目录（majors）与人数差规则（rule_settings）；
2. “教师池”与“教室框架”两个复选框相互独立、默认均关闭：
   - 勾选 include_teachers=True：仅带入教师基础档案（id, name, major_ids, title, can_chair 参考），
     所有教师状态强制重置为 "inactive"（未确认参评），必须在新一届由老师明确重新勾选正式/预备与组长资格后
     才可参与自动排组；
   - 勾选 include_rooms=True：仅带入各组组号、教室与容量框架，彻底清除旧评委编组、旧组长任命、
     答辩秘书、答辩助理与主专业人工指定（使用无人员标准占位，不伪造真实教师）；
   - 两者均不勾选时，按用户指定组数与容量生成干净空组框架（允许保存无教师空草稿）；
3. 严禁带入：学生名单、导师关联、锁定、previous、历史组长、分组结果、成绩、原始意见、公开授权、
   备注、下一轮决定、特殊组合限制、lineage 与来源文件路径；
4. 使用全新 project_id，从第 1 版开始，与原届完全隔离；原届文件字节零变动。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from project_store.errors import PathExistsError  # noqa: E402

from ..college_rules.models import (  # noqa: E402
    STAGE_LABELS,
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    RuleSettings,
    TeacherDef,
)
from ..college_rules.storage import (  # noqa: E402
    create_college_project,
    read_college_revision,
)


def preview_new_cohort_plan(
    *,
    source_path: str | Path,
    source_rev: int | None = None,
    title: str,
    cohort: int,
    stage: str,
    round_num: int = 1,
    include_teachers: bool = False,
    include_rooms: bool = False,
    group_count: int = 15,
    default_capacity: int = 36,
) -> dict[str, Any]:
    """预览沿用上届创建新一届项目将带入与剔除的精确字段清单（零写入）。"""
    loaded = read_college_revision(source_path, rev=source_rev)
    src_snap = loaded["snapshot"]
    src_cfg: CollegeRulesConfig | None = loaded.get("college_config")
    if src_cfg is None:
        return {
            "ok": False,
            "error_code": "LEGACY_NO_COLLEGE_CONFIG",
            "message": "所选旧版兼容项目不含学院专业与规则配置，无法用于沿用创建新一届。",
        }

    src_groups = src_snap.get("input", {}).get("groups") or []
    src_meta = src_snap.get("meta") or {}
    effective_group_count = len(src_groups) if (include_rooms and src_groups) else max(1, int(group_count))

    included_fields = [
        f"专业目录与替代关系（共 {len(src_cfg.majors)} 个专业，启用 {len(src_cfg.enabled_majors())} 个）",
        f"最大人数差规则（max_size_diff = {src_cfg.rule_settings.max_size_diff}）",
    ]
    if include_teachers:
        included_fields.append(
            f"教师基础名录（共 {len(src_cfg.teachers)} 人，全部重置为“待确认/不参评”，须在本届重新勾选正式与组长资格后才可排组）"
        )
    if include_rooms:
        included_fields.append(
            f"答辩组与教室框架（共 {effective_group_count} 组，仅保留组号/教室/容量，清除旧评委、秘书与助理）"
        )

    excluded_fields = [
        "上届学生名单、班级与导师关联",
        "学生锁定状态、旧分组结果与 previous 历史对照",
        "历史组长关联（history_link）与教师特殊组合限制",
        "旧评委分组、组长任命、答辩秘书、答辩助理与主专业人工指定",
        "全部成绩、原始意见、公开授权、备注、下一轮决定与来源文件路径",
    ]

    return {
        "ok": True,
        "source_rev": int(loaded["rev"]),
        "source_cohort": int(src_meta.get("cohort") or 2026),
        "source_stage": str(src_meta.get("stage") or "proposal"),
        "target_title": str(title or "").strip() or f"{int(cohort)}届第{int(round_num)}次{STAGE_LABELS.get(stage, stage)}",
        "target_cohort": int(cohort),
        "target_stage": str(stage),
        "target_round": int(round_num),
        "include_teachers": bool(include_teachers),
        "include_rooms": bool(include_rooms),
        "major_count": len(src_cfg.majors),
        "teacher_roster_count": len(src_cfg.teachers) if include_teachers else 0,
        "group_count": effective_group_count,
        "included_fields": included_fields,
        "excluded_fields": excluded_fields,
    }


def create_new_cohort_project(
    *,
    source_path: str | Path,
    source_rev: int | None,
    output_path: str | Path,
    title: str,
    cohort: int,
    stage: str,
    round_num: int = 1,
    include_teachers: bool = False,
    include_rooms: bool = False,
    group_count: int = 15,
    default_capacity: int = 36,
    note: str = "",
) -> dict[str, Any]:
    """严格按白名单从上届指定版本创建独立新一届 .defense 项目（全新 ID、第 1 版、拒绝覆盖同名）。"""
    out_p = Path(output_path)
    if out_p.exists():
        raise PathExistsError(f"目标项目文件已存在，拒绝覆盖：{out_p}")
    if stage not in ("proposal", "defense"):
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "答辩阶段必须为 proposal 或 defense"}
    if not str(title or "").strip():
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "新一届项目名称不能为空"}

    loaded = read_college_revision(source_path, rev=source_rev)
    src_snap = loaded["snapshot"]
    src_cfg: CollegeRulesConfig | None = loaded.get("college_config")
    if src_cfg is None:
        return {
            "ok": False,
            "error_code": "LEGACY_NO_COLLEGE_CONFIG",
            "message": "所选旧版项目不含学院规则配置，无法沿用创建新一届。",
        }

    src_groups = src_snap.get("input", {}).get("groups") or []
    new_groups: list[dict[str, Any]] = []
    new_group_ext: dict[str, GroupExtDef] = {}

    if include_rooms and src_groups:
        for idx, g in enumerate(src_groups, start=1):
            gid = str(g.get("id") or f"G{idx:02d}")
            room = str(g.get("room") or f"待定教室{idx:02d}")
            cap = max(1, int(g.get("capacity") or default_capacity))
            # 绝不带入旧教师编组、秘书、助理与人工指定主专业；使用无人员标准占位以允许保存空草稿
            new_groups.append(
                {
                    "id": gid,
                    "room": room,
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
    else:
        g_cnt = max(1, int(group_count))
        cap = max(1, int(default_capacity))
        for idx in range(1, g_cnt + 1):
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

    # 教师名录仅在显式勾选时带入，且全部强制重置为 inactive（待本届确认后才参与排组）
    new_teachers: list[TeacherDef] = []
    if include_teachers:
        for t in src_cfg.teachers:
            new_teachers.append(
                TeacherDef(
                    id=str(t.id),
                    name=str(t.name),
                    major_ids=list(t.major_ids),
                    title=str(t.title),
                    can_chair=bool(t.can_chair),
                    status="inactive",
                )
            )

    new_snap = {
        "schema": 1,
        "meta": {
            "title": str(title).strip(),
            "cohort": int(cohort),
            "stage": stage,
            "round": int(round_num),
        },
        "input": {
            "groups": new_groups,
            "students": [],
        },
        "result": None,
    }

    new_cfg = CollegeRulesConfig(
        majors=deepcopy(src_cfg.majors),
        teachers=new_teachers,
        constraints=[],  # 不带入上届教师组合限制
        group_ext=new_group_ext,
        student_ext={},
        rule_settings=RuleSettings(max_size_diff=src_cfg.rule_settings.max_size_diff),
        history_link=HistoryLinkConfig(checked=False),
        last_solve_meta=None,
        lineage=None,  # 跨届独立项目不记录旧届路径或血缘
    )

    final_note = (note or "").strip() or (
        f"沿用第 {loaded['rev']} 版规则新建 {int(cohort)} 届"
        + ("（含待确认教师名录）" if include_teachers else "")
        + ("（含教室框架）" if include_rooms else "")
    )
    created = create_college_project(out_p, new_snap, new_cfg, note=final_note)
    return {
        "ok": True,
        "output_path": str(out_p.resolve()),
        "project_id": created["project_id"],
        "rev": 1,
        "source_rev": int(loaded["rev"]),
        "cohort": int(cohort),
        "stage": stage,
        "round": int(round_num),
        "major_count": len(new_cfg.majors),
        "teacher_count": len(new_teachers),
        "formal_teacher_count": 0,
        "group_count": len(new_groups),
    }
