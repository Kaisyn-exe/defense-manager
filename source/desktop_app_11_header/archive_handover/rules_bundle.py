"""第八轮 P0 B：仅交学院分组规则（严格白名单版本化 JSON，绝不复制 .defense 再清表）。

核心红线（严格对齐 docs/ROUND-08.md P0 B 与 ACCEPTANCE.md 09）：
1. 仅输出白名单字段：format_tag、rules_bundle_schema_version、min_app_version、exported_at、
   source_cohort、source_stage、source_round、source_rev、rule_settings(max_size_diff)、
   majors(major_id, name, short_name, aliases, enabled, allowed_teacher_majors)；
2. 物理排除：师生名单、教师池、组别人员、教室、秘书助理、历史组长关联、来源路径、项目标题、
   自由备注、成绩/意见、授权、下轮决定、lineage 与求解缓存；
3. 导出前提供完整即将输出的文本预览，提醒老师核对自定义专业名称；
4. 导入严格校验字段类型、拒绝未知顶层/嵌套字段（绝不静默丢弃）、校验专业引用与替代方向及支持版本；
5. 仅允许据此新建全新空名单项目，绝不覆盖现有项目。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from project_store.db import make_temp_sibling_path, publish_temp_file_exclusive  # noqa: E402
from project_store.errors import PathExistsError  # noqa: E402

from ..college_rules.models import (  # noqa: E402
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    MajorDef,
    RuleSettings,
)
from ..college_rules.storage import (  # noqa: E402
    create_college_project,
    read_college_revision,
)
from ..college_rules.validator import validate_major_catalog  # noqa: E402

RULES_BUNDLE_FORMAT_TAG = "defense_college_rules_only"
RULES_BUNDLE_SCHEMA_VERSION = 1
SUPPORTED_RULES_BUNDLE_VERSIONS = frozenset({1})

ALLOWED_TOP_KEYS = frozenset(
    {
        "format_tag",
        "rules_bundle_schema_version",
        "min_app_version",
        "exported_at",
        "source_cohort",
        "source_stage",
        "source_round",
        "source_rev",
        "rule_settings",
        "majors",
    }
)
ALLOWED_RULE_SETTINGS_KEYS = frozenset({"max_size_diff"})
ALLOWED_MAJOR_KEYS = frozenset(
    {"major_id", "name", "short_name", "aliases", "enabled", "allowed_teacher_majors"}
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_whitelisted_rules_dict(
    *,
    snapshot: dict[str, Any],
    college_cfg: CollegeRulesConfig,
    source_rev: int,
) -> dict[str, Any]:
    """从学院配置严格按白名单字段新建规则字典，不引用也不复制任何人员/备注/路径/标题字段。"""
    meta = snapshot.get("meta") or {}
    majors_out: list[dict[str, Any]] = []
    for m in college_cfg.majors:
        majors_out.append(
            {
                "major_id": str(m.major_id),
                "name": str(m.name),
                "short_name": str(m.short_name),
                "aliases": [str(a) for a in m.aliases if str(a).strip()],
                "enabled": bool(m.enabled),
                "allowed_teacher_majors": [str(x) for x in m.allowed_teacher_majors if str(x).strip()],
            }
        )

    max_diff = college_cfg.rule_settings.max_size_diff
    return {
        "format_tag": RULES_BUNDLE_FORMAT_TAG,
        "rules_bundle_schema_version": RULES_BUNDLE_SCHEMA_VERSION,
        "min_app_version": "round-08",
        "exported_at": _utc_now_iso(),
        "source_cohort": int(meta.get("cohort") or 2026),
        "source_stage": str(meta.get("stage") or "proposal"),
        "source_round": int(meta.get("round") or 1),
        "source_rev": int(source_rev),
        "rule_settings": {
            "max_size_diff": int(max_diff) if isinstance(max_diff, int) and not isinstance(max_diff, bool) else None,
        },
        "majors": majors_out,
    }


def _strict_validate_rules_payload(data: Any) -> tuple[bool, str, str, list[MajorDef], RuleSettings]:
    """严格校验仅交规则 JSON：拒绝未知字段、不支持版本、非法类型、悬空专业引用与无效替代方向。"""
    if not isinstance(data, dict):
        return False, "INVALID_RULES_FORMAT", "规则文件顶层必须是 JSON 对象。", [], RuleSettings()

    if data.get("format_tag") != RULES_BUNDLE_FORMAT_TAG:
        return (
            False,
            "UNKNOWN_RULES_FORMAT",
            f"不是有效的学院分组规则文件（format_tag={data.get('format_tag')!r}）。",
            [],
            RuleSettings(),
        )

    ver = data.get("rules_bundle_schema_version")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver not in SUPPORTED_RULES_BUNDLE_VERSIONS:
        return (
            False,
            "UNSUPPORTED_RULES_VERSION",
            f"不支持的规则文件格式版本：{ver!r}（当前仅支持版本 {sorted(SUPPORTED_RULES_BUNDLE_VERSIONS)}）。",
            [],
            RuleSettings(),
        )

    extra_top = sorted(set(data.keys()) - ALLOWED_TOP_KEYS)
    if extra_top:
        return (
            False,
            "UNEXPECTED_RULES_FIELDS",
            f"规则文件包含未知或非白名单字段（禁止静默丢弃）：{', '.join(extra_top)}",
            [],
            RuleSettings(),
        )

    rs_raw = data.get("rule_settings")
    if not isinstance(rs_raw, dict):
        return False, "INVALID_RULE_SETTINGS", "规则文件缺少合法的 rule_settings 对象。", [], RuleSettings()
    extra_rs = sorted(set(rs_raw.keys()) - ALLOWED_RULE_SETTINGS_KEYS)
    if extra_rs:
        return (
            False,
            "UNEXPECTED_RULES_FIELDS",
            f"rule_settings 包含未知字段：{', '.join(extra_rs)}",
            [],
            RuleSettings(),
        )
    raw_md = rs_raw.get("max_size_diff")
    if raw_md is not None and (not isinstance(raw_md, int) or isinstance(raw_md, bool) or raw_md < 0):
        return False, "INVALID_MAX_SIZE_DIFF", "max_size_diff 必须为非负整数或 null。", [], RuleSettings()
    rule_settings = RuleSettings(max_size_diff=raw_md)

    majors_raw = data.get("majors")
    if not isinstance(majors_raw, list) or len(majors_raw) == 0:
        return False, "INVALID_MAJORS", "规则文件必须包含至少 1 个专业配置。", [], rule_settings

    majors: list[MajorDef] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(majors_raw, start=1):
        if not isinstance(item, dict):
            return False, "INVALID_MAJORS", f"第 {idx} 个专业条目必须是对象。", [], rule_settings
        extra_m = sorted(set(item.keys()) - ALLOWED_MAJOR_KEYS)
        if extra_m:
            return (
                False,
                "UNEXPECTED_RULES_FIELDS",
                f"第 {idx} 个专业条目包含未知或非白名单字段：{', '.join(extra_m)}",
                [],
                rule_settings,
            )
        mid = item.get("major_id")
        name = item.get("name")
        short_name = item.get("short_name")
        aliases = item.get("aliases")
        enabled = item.get("enabled")
        allowed = item.get("allowed_teacher_majors")
        if not isinstance(mid, str) or not mid.strip():
            return False, "INVALID_MAJORS", f"第 {idx} 个专业缺少有效 major_id。", [], rule_settings
        if not isinstance(name, str) or not name.strip():
            return False, "INVALID_MAJORS", f"专业 {mid} 缺少有效名称。", [], rule_settings
        if not isinstance(short_name, str) or not short_name.strip():
            return False, "INVALID_MAJORS", f"专业 {mid} 缺少有效简称。", [], rule_settings
        if not isinstance(enabled, bool):
            return False, "INVALID_MAJORS", f"专业 {mid} 的 enabled 必须为布尔值。", [], rule_settings
        if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
            return False, "INVALID_MAJORS", f"专业 {mid} 的 aliases 必须为字符串数组。", [], rule_settings
        if not isinstance(allowed, list) or any(not isinstance(x, str) for x in allowed):
            return False, "INVALID_MAJORS", f"专业 {mid} 的 allowed_teacher_majors 必须为字符串数组。", [], rule_settings
        if mid in seen_ids:
            return False, "DUPLICATE_MAJOR_ID", f"规则文件存在重复专业编号：{mid}", [], rule_settings
        seen_ids.add(mid)
        majors.append(
            MajorDef(
                major_id=mid.strip(),
                name=name.strip(),
                short_name=short_name.strip(),
                aliases=[a.strip() for a in aliases if a.strip()],
                enabled=enabled,
                allowed_teacher_majors=[x.strip() for x in allowed if x.strip()],
            )
        )

    # 校验所有替代引用均指向已定义专业且满足学院目录一致性校验
    for m in majors:
        for ref in m.allowed_teacher_majors:
            if ref not in seen_ids:
                return (
                    False,
                    "DANGLING_MAJOR_REFERENCE",
                    f"专业 {m.name}（{m.major_id}）引用了不存在的替代专业编号：{ref}",
                    [],
                    rule_settings,
                )

    findings = validate_major_catalog(majors)
    errors = [f for f in findings if f.severity == "error"]
    if errors:
        return False, "INVALID_MAJORS_CATALOG", errors[0].message, [], rule_settings

    return True, "", "", majors, rule_settings


def preview_rules_bundle_from_project(
    project_path: str | Path,
    *,
    rev: int | None = None,
) -> dict[str, Any]:
    """从已保存项目指定版本生成仅交规则白名单 JSON 文本预览（零写入）。"""
    loaded = read_college_revision(project_path, rev=rev)
    cfg: CollegeRulesConfig | None = loaded.get("college_config")
    if cfg is None:
        return {
            "ok": False,
            "error_code": "LEGACY_NO_RULES",
            "message": "旧版兼容项目不含学院专业与替代规则配置，无法导出仅规则文件。",
        }
    payload = _build_whitelisted_rules_dict(
        snapshot=loaded["snapshot"],
        college_cfg=cfg,
        source_rev=int(loaded["rev"]),
    )
    ok, code, msg, _, _ = _strict_validate_rules_payload(payload)
    if not ok:
        return {"ok": False, "error_code": code, "message": msg}
    preview_text = json.dumps(payload, ensure_ascii=False, indent=2)
    return {
        "ok": True,
        "source_rev": int(loaded["rev"]),
        "major_count": len(payload["majors"]),
        "enabled_major_count": sum(1 for m in payload["majors"] if m["enabled"]),
        "disabled_major_count": sum(1 for m in payload["majors"] if not m["enabled"]),
        "payload": payload,
        "preview_text": preview_text,
        "notice": "仅包含专业目录、别名、启停状态、定向替代关系与人数差规则，不包含任何师生名单、成绩、备注、历史记录或本机路径；导出前请检查自定义专业名称。",
    }


def export_rules_bundle(
    project_path: str | Path,
    output_path: str | Path,
    *,
    rev: int | None = None,
) -> dict[str, Any]:
    """原子独占导出仅交规则 JSON 文件（拒绝覆盖同名文件，落盘前二次白名单校验）。"""
    out_p = Path(output_path)
    if out_p.exists():
        raise PathExistsError(f"目标规则文件已存在，拒绝覆盖：{out_p}")

    pv = preview_rules_bundle_from_project(project_path, rev=rev)
    if not pv.get("ok"):
        return pv

    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = make_temp_sibling_path(out_p, suffix=".rules.tmp")
    try:
        tmp_p.write_text(pv["preview_text"], encoding="utf-8")
        # 回读二次验证
        reloaded = validate_and_load_rules_bundle(tmp_p)
        if not reloaded.get("ok"):
            return reloaded
        publish_temp_file_exclusive(tmp_p, out_p)
    except Exception:
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "output_path": str(out_p.resolve()),
        "source_rev": pv["source_rev"],
        "major_count": pv["major_count"],
        "enabled_major_count": pv["enabled_major_count"],
        "disabled_major_count": pv["disabled_major_count"],
        "preview_text": pv["preview_text"],
    }


def validate_and_load_rules_bundle(json_path: str | Path) -> dict[str, Any]:
    """读取并严格校验仅交规则 JSON 文件（遇未知格式或非白名单字段拒绝，绝不静默丢字段）。"""
    p = Path(json_path)
    if not p.is_file():
        return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"规则文件不存在：{p}"}
    try:
        raw_text = p.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, ValueError) as exc:
        return {"ok": False, "error_code": "INVALID_JSON", "message": f"规则文件不是有效的 UTF-8 JSON：{exc}"}

    ok, code, msg, majors, rule_settings = _strict_validate_rules_payload(data)
    if not ok:
        return {"ok": False, "error_code": code, "message": msg}

    return {
        "ok": True,
        "path": str(p.resolve()),
        "payload": data,
        "majors": majors,
        "rule_settings": rule_settings,
        "major_count": len(majors),
        "enabled_major_count": sum(1 for m in majors if m.enabled),
        "disabled_major_count": sum(1 for m in majors if not m.enabled),
    }


def create_project_from_rules_bundle(
    rules_path: str | Path,
    output_path: str | Path,
    *,
    title: str,
    cohort: int,
    stage: str,
    round_num: int = 1,
    group_count: int = 3,
    default_capacity: int = 35,
    note: str = "",
) -> dict[str, Any]:
    """根据仅交规则 JSON 新建全新空名单 .defense 项目（全新 project_id，第 1 版，绝不覆盖现有项目）。"""
    out_p = Path(output_path)
    if out_p.exists():
        raise PathExistsError(f"目标项目文件已存在，拒绝覆盖：{out_p}")
    if not str(title or "").strip():
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "新项目名称不能为空"}
    if stage not in ("proposal", "defense"):
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "答辩阶段必须为 proposal 或 defense"}
    if not isinstance(group_count, int) or isinstance(group_count, bool) or group_count < 1:
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "答辩组数必须为正整数"}

    loaded = validate_and_load_rules_bundle(rules_path)
    if not loaded.get("ok"):
        return loaded

    majors: list[MajorDef] = loaded["majors"]
    rule_settings: RuleSettings = loaded["rule_settings"]

    groups: list[dict[str, Any]] = []
    group_ext: dict[str, GroupExtDef] = {}
    for idx in range(1, group_count + 1):
        gid = f"G{idx:02d}"
        groups.append(
            {
                "id": gid,
                "room": f"待定教室{idx:02d}",
                "capacity": max(1, int(default_capacity)),
                "teachers": [f"待编{idx:02d}A", f"待编{idx:02d}B", f"待编{idx:02d}C"],
            }
        )
        group_ext[gid] = GroupExtDef(
            group_id=gid,
            chair_id=None,
            member_ids=[],
            secretary="",
            assistant="",
            preferred_main_major_id=None,
        )

    snap = {
        "schema": 1,
        "meta": {
            "title": str(title).strip(),
            "cohort": int(cohort),
            "stage": stage,
            "round": int(round_num),
        },
        "input": {"groups": groups, "students": []},
        "result": None,
    }
    cfg = CollegeRulesConfig(
        majors=majors,
        teachers=[],
        constraints=[],
        group_ext=group_ext,
        student_ext={},
        rule_settings=rule_settings,
        history_link=HistoryLinkConfig(checked=False),
        last_solve_meta=None,
        lineage=None,
    )
    created = create_college_project(
        out_p,
        snap,
        cfg,
        note=(note or "").strip() or "由仅规则文件新建空名单项目",
    )
    return {
        "ok": True,
        "output_path": str(out_p.resolve()),
        "project_id": created["project_id"],
        "rev": 1,
        "major_count": len(majors),
    }
