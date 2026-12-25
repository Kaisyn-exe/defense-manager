"""第二轮共同版本 JSON 的严格读写与校验。

严格遵守 docs/ROUND-02.md 共同约定：
- 顶层仅允许 schema、meta、input、result；
- schema 必须为整数 1；
- meta 仅允许 title（非空）、cohort（四位整数）、stage（proposal/defense）、round（正整数）；
- input 沿用第一轮格式，允许空学生列表（模板）；
- result 为 null 时表示尚未排组，允许保留待处理业务冲突（但结构/引用错误仍一律拒绝）；
- result 非 null 时必须是完整的 ok 结果，并严格校验全覆盖、回避、容量、锁定以及 moved 与 previous 一致。
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .errors import InvalidFormatError, PathExistsError

CURRENT_JSON_SCHEMA = 1
ALLOWED_STAGES = frozenset({"proposal", "defense"})
TOP_LEVEL_KEYS = frozenset({"schema", "meta", "input", "result"})
META_KEYS = frozenset({"title", "cohort", "stage", "round"})
INPUT_ALLOWED_KEYS = frozenset({"groups", "students", "previous"})
GROUP_KEYS = frozenset({"id", "room", "teachers", "capacity"})
STUDENT_REQUIRED_KEYS = frozenset({"id", "name", "advisor"})
STUDENT_ALLOWED_KEYS = frozenset({"id", "name", "advisor", "locked"})
RESULT_KEYS = frozenset({"status", "assignments", "moved", "issues"})


@dataclass(frozen=True)
class ValidatedSnapshot:
    """经过完整校验的单版本内容摘要及规范化载荷。"""

    schema_version: int
    title: str
    cohort: int
    stage: str
    round_num: int
    student_count: int
    group_count: int
    has_result: bool
    canonical_json: str
    sha256: str


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateKeyError(key)
        obj[key] = value
    return obj


def _reject_non_standard_constant(token: str) -> Any:
    raise InvalidFormatError(f"输入 JSON 包含非标准数值常量：{token}")


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_json_strict(raw_text: str) -> Any:
    """严格解析 JSON 文本，拒绝重复键与非标准常量。"""
    try:
        return json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_standard_constant,
        )
    except _DuplicateKeyError as exc:
        raise InvalidFormatError(f"JSON 中存在重复键：{exc.key}") from exc
    except json.JSONDecodeError as exc:
        raise InvalidFormatError(
            f"JSON 语法错误（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}"
        ) from exc


def load_json_file_strict(path: str | Path) -> Any:
    """以 UTF-8 严格读取 JSON 文件。"""
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        raise InvalidFormatError(f"版本 JSON 文件不存在或不是普通文件：{file_path}")
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidFormatError(f"版本 JSON 文件不是有效的 UTF-8 编码：{exc}") from exc
    except OSError as exc:
        raise InvalidFormatError(f"读取版本 JSON 文件失败：{exc}") from exc
    return parse_json_strict(raw_text)


def write_json_exclusive(path: str | Path, payload_text: str) -> None:
    """独占写出 JSON 文本，目标已存在时拒绝覆盖。"""
    file_path = Path(path)
    if file_path.exists():
        raise PathExistsError(f"输出文件已存在，拒绝覆盖：{file_path}")
    if file_path.parent and not file_path.parent.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)
    text = payload_text if payload_text.endswith("\n") else payload_text + "\n"
    try:
        with file_path.open("x", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
    except FileExistsError as exc:
        raise PathExistsError(f"输出文件已存在，拒绝覆盖：{file_path}") from exc


def compute_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonicalize_snapshot_dict(data: dict[str, Any]) -> str:
    """将已校验的单版本对象序列化为稳定规范的 UTF-8 JSON 字符串。"""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def format_pretty_json(raw_canonical_json: str) -> str:
    """将库内规范 JSON 格式化为易读 UTF-8 JSON 导出（保持内容完全等价）。"""
    parsed = parse_json_strict(raw_canonical_json)
    return json.dumps(parsed, ensure_ascii=False, indent=2) + "\n"


def validate_snapshot(data: Any) -> ValidatedSnapshot:
    """完整校验单版本 JSON 对象，失败抛出 InvalidFormatError。"""
    issues: list[str] = []

    if not isinstance(data, dict):
        raise InvalidFormatError("版本 JSON 顶层必须为对象")

    actual_top_keys = set(data.keys())
    missing_top = sorted(TOP_LEVEL_KEYS - actual_top_keys)
    extra_top = sorted(actual_top_keys - TOP_LEVEL_KEYS)
    if missing_top:
        issues.append(f"顶层缺少必填字段：{', '.join(missing_top)}")
    if extra_top:
        issues.append(f"顶层包含不允许的扩展字段：{', '.join(extra_top)}")
    if issues:
        raise InvalidFormatError("；".join(issues), issues)

    # 1. schema 校验
    schema_val = data["schema"]
    if not _is_exact_int(schema_val):
        issues.append(f"字段 schema 必须为整数 {CURRENT_JSON_SCHEMA}（当前值：{schema_val!r}）")
    elif schema_val != CURRENT_JSON_SCHEMA:
        issues.append(
            f"不支持的版本 JSON 格式 schema={schema_val}（当前仅支持 schema={CURRENT_JSON_SCHEMA}）"
        )

    # 2. meta 校验
    meta = data["meta"]
    title = ""
    cohort = 0
    stage = ""
    round_num = 0
    if not isinstance(meta, dict):
        issues.append("字段 meta 必须为对象")
    else:
        meta_keys = set(meta.keys())
        missing_meta = sorted(META_KEYS - meta_keys)
        extra_meta = sorted(meta_keys - META_KEYS)
        if missing_meta:
            issues.append(f"meta 缺少必填字段：{', '.join(missing_meta)}")
        if extra_meta:
            issues.append(f"meta 包含不允许的扩展字段：{', '.join(extra_meta)}")

        if "title" in meta:
            if not _is_non_empty_str(meta["title"]):
                issues.append("meta.title 必须为非空字符串")
            else:
                title = meta["title"]

        if "cohort" in meta:
            if not _is_exact_int(meta["cohort"]) or not (1000 <= meta["cohort"] <= 9999):
                issues.append(
                    f"meta.cohort 必须为四位毕业年份整数（当前值：{meta['cohort']!r}）"
                )
            else:
                cohort = meta["cohort"]

        if "stage" in meta:
            if not isinstance(meta["stage"], str) or meta["stage"] not in ALLOWED_STAGES:
                issues.append(
                    f"meta.stage 仅允许 proposal 或 defense（当前值：{meta['stage']!r}）"
                )
            else:
                stage = meta["stage"]

        if "round" in meta:
            if not _is_exact_int(meta["round"]) or meta["round"] < 1:
                issues.append(
                    f"meta.round 必须为正整数（当前值：{meta['round']!r}）"
                )
            else:
                round_num = meta["round"]

    # 3. input 校验
    raw_input = data["input"]
    group_map: dict[str, dict[str, Any]] = {}
    group_teachers: dict[str, set[str]] = {}
    student_map: dict[str, dict[str, Any]] = {}
    previous_map: dict[str, str] = {}

    if not isinstance(raw_input, dict):
        issues.append("字段 input 必须为对象")
    else:
        input_keys = set(raw_input.keys())
        extra_input = sorted(input_keys - INPUT_ALLOWED_KEYS)
        if extra_input:
            issues.append(f"input 包含不允许的扩展字段：{', '.join(extra_input)}")
        if "groups" not in raw_input:
            issues.append("input 缺少必填字段：groups")
        if "students" not in raw_input:
            issues.append("input 缺少必填字段：students")

        raw_groups = raw_input.get("groups")
        raw_students = raw_input.get("students")

        if "groups" in raw_input:
            if not isinstance(raw_groups, list):
                issues.append("input.groups 必须为数组")
            elif len(raw_groups) == 0:
                issues.append("input.groups 不能为空数组")
            else:
                seen_rooms: dict[str, str] = {}
                seen_teachers: dict[str, str] = {}
                for idx, grp in enumerate(raw_groups):
                    pos = f"input.groups[{idx}]"
                    if not isinstance(grp, dict):
                        issues.append(f"{pos} 必须为对象")
                        continue
                    g_keys = set(grp.keys())
                    missing_g = sorted(GROUP_KEYS - g_keys)
                    extra_g = sorted(g_keys - GROUP_KEYS)
                    if missing_g:
                        issues.append(f"{pos} 缺少必填字段：{', '.join(missing_g)}")
                    if extra_g:
                        issues.append(f"{pos} 包含不允许的扩展字段：{', '.join(extra_g)}")

                    gid = grp.get("id")
                    gid_valid = _is_non_empty_str(gid)
                    gid_label = f"组 {gid}" if gid_valid else pos
                    if "id" in grp and not gid_valid:
                        issues.append(f"{pos} 的组号 id 必须为非空字符串")
                    elif gid_valid:
                        if gid in group_map:
                            issues.append(f"存在重复组号：{gid}")
                        else:
                            group_map[gid] = grp

                    room = grp.get("room")
                    if "room" in grp:
                        if not _is_non_empty_str(room):
                            issues.append(f"{gid_label} 的教室 room 必须为非空字符串")
                        else:
                            if room in seen_rooms:
                                issues.append(
                                    f"存在重复教室：{room}（同时出现在组 {seen_rooms[room]} 与 {gid_label}）"
                                )
                            elif gid_valid:
                                seen_rooms[room] = gid

                    teachers_raw = grp.get("teachers")
                    local_teachers: set[str] = set()
                    if "teachers" in grp:
                        if not isinstance(teachers_raw, list):
                            issues.append(f"{gid_label} 的评委列表 teachers 必须为数组")
                        elif len(teachers_raw) == 0:
                            issues.append(f"{gid_label} 的评委列表不能为空（空评委组）")
                        else:
                            for t_idx, teacher in enumerate(teachers_raw):
                                if not _is_non_empty_str(teacher):
                                    issues.append(
                                        f"{gid_label} 的 teachers[{t_idx}] 必须为非空字符串"
                                    )
                                    continue
                                if teacher in local_teachers:
                                    issues.append(f"{gid_label} 内存在重复评委：{teacher}")
                                    continue
                                local_teachers.add(teacher)
                                if teacher in seen_teachers:
                                    issues.append(
                                        f"存在跨组重复评委：{teacher}（同时出现在组 {seen_teachers[teacher]} 与 {gid_label}）"
                                    )
                                elif gid_valid:
                                    seen_teachers[teacher] = gid
                    if gid_valid and gid not in group_teachers:
                        group_teachers[gid] = local_teachers

                    cap = grp.get("capacity")
                    if "capacity" in grp and (not _is_exact_int(cap) or cap < 1):
                        issues.append(
                            f"{gid_label} 的容量 capacity 必须为正整数（当前值：{cap!r}）"
                        )

        if "students" in raw_input:
            if not isinstance(raw_students, list):
                issues.append("input.students 必须为数组")
            else:
                for idx, stu in enumerate(raw_students):
                    pos = f"input.students[{idx}]"
                    if not isinstance(stu, dict):
                        issues.append(f"{pos} 必须为对象")
                        continue
                    s_keys = set(stu.keys())
                    missing_s = sorted(STUDENT_REQUIRED_KEYS - s_keys)
                    extra_s = sorted(s_keys - STUDENT_ALLOWED_KEYS)
                    if missing_s:
                        issues.append(f"{pos} 缺少必填字段：{', '.join(missing_s)}")
                    if extra_s:
                        issues.append(f"{pos} 包含不允许的扩展字段：{', '.join(extra_s)}")

                    sid = stu.get("id")
                    sid_valid = _is_non_empty_str(sid)
                    sid_label = f"学生 {sid}" if sid_valid else pos
                    if "id" in stu and not sid_valid:
                        issues.append(f"{pos} 的学号 id 必须为非空字符串")
                    elif sid_valid:
                        if sid in student_map:
                            issues.append(f"存在重复学号：{sid}")
                        else:
                            student_map[sid] = stu

                    if "name" in stu and not _is_non_empty_str(stu["name"]):
                        issues.append(f"{sid_label} 的姓名 name 必须为非空字符串")
                    if "advisor" in stu and not _is_non_empty_str(stu["advisor"]):
                        issues.append(f"{sid_label} 的指导教师 advisor 必须为非空字符串")

                    if "locked" in stu and stu["locked"] is not None:
                        locked = stu["locked"]
                        if not _is_non_empty_str(locked):
                            issues.append(f"{sid_label} 的锁定组号 locked 必须为非空字符串")
                        elif locked not in group_map:
                            issues.append(f"{sid_label} 的锁定组号 {locked} 为未知组号")

        if "previous" in raw_input:
            raw_prev = raw_input["previous"]
            if not isinstance(raw_prev, dict):
                issues.append("input.previous 必须为对象（省略表示无旧安排）")
            else:
                for prev_sid, prev_gid in raw_prev.items():
                    if not _is_non_empty_str(prev_sid):
                        issues.append(f"input.previous 存在非法学号键：{prev_sid!r}")
                        continue
                    if prev_sid not in student_map:
                        issues.append(f"input.previous 包含未知学号：{prev_sid}")
                    if not _is_non_empty_str(prev_gid):
                        issues.append(f"input.previous 中学生 {prev_sid} 的组号必须为非空字符串")
                    elif prev_gid not in group_map:
                        issues.append(
                            f"input.previous 中学生 {prev_sid} 指向未知组号：{prev_gid}"
                        )
                    elif prev_sid in student_map:
                        previous_map[prev_sid] = prev_gid

    # 若基础结构或引用已出错，提前拒绝（避免 result 校验产出误导信息）
    if issues:
        # 限制输出条目数量，避免大名单引发过长输出
        summary = "；".join(issues[:20])
        if len(issues) > 20:
            summary += f"（另有 {len(issues) - 20} 项错误）"
        raise InvalidFormatError(summary, issues)

    # 4. result 校验
    raw_result = data["result"]
    has_result = raw_result is not None
    if raw_result is not None:
        if not isinstance(raw_result, dict):
            issues.append("字段 result 必须为 null 或结果对象")
        else:
            r_keys = set(raw_result.keys())
            missing_r = sorted(RESULT_KEYS - r_keys)
            extra_r = sorted(r_keys - RESULT_KEYS)
            if missing_r:
                issues.append(f"result 缺少必填字段：{', '.join(missing_r)}")
            if extra_r:
                issues.append(f"result 包含不允许的扩展字段：{', '.join(extra_r)}")

            if raw_result.get("status") != "ok":
                issues.append(
                    f"非空 result 的 status 必须为 ok（当前值：{raw_result.get('status')!r}），"
                    "未排组请将 result 设为 null"
                )

            raw_issues_field = raw_result.get("issues")
            if not isinstance(raw_issues_field, list) or len(raw_issues_field) != 0:
                issues.append("非空 ok 结果的 result.issues 必须为空数组 []")

            raw_assignments = raw_result.get("assignments")
            raw_moved = raw_result.get("moved")

            if not isinstance(raw_assignments, dict):
                issues.append("result.assignments 必须为对象")
            if not isinstance(raw_moved, list):
                issues.append("result.moved 必须为数组")

            if not issues:
                assert isinstance(raw_assignments, dict)
                assert isinstance(raw_moved, list)

                expected_sids = set(student_map.keys())
                actual_sids = set(raw_assignments.keys())
                missing_sids = sorted(expected_sids - actual_sids)
                extra_sids = sorted(actual_sids - expected_sids)
                if missing_sids:
                    preview = "、".join(missing_sids[:5])
                    more = f" 等共 {len(missing_sids)} 人" if len(missing_sids) > 5 else ""
                    issues.append(f"result.assignments 遗漏学生：{preview}{more}")
                if extra_sids:
                    preview = "、".join(extra_sids[:5])
                    more = f" 等共 {len(extra_sids)} 人" if len(extra_sids) > 5 else ""
                    issues.append(f"result.assignments 包含名单外额外学号：{preview}{more}")

                counts: dict[str, int] = {gid: 0 for gid in group_map}
                for sid, gid in raw_assignments.items():
                    if sid not in student_map:
                        continue
                    if not _is_non_empty_str(gid) or gid not in group_map:
                        issues.append(f"result.assignments 中学生 {sid} 分配了未知组号：{gid!r}")
                        continue
                    stu = student_map[sid]
                    if stu["advisor"] in group_teachers[gid]:
                        issues.append(
                            f"result 违反指导教师回避：学生 {sid} 的指导教师 {stu['advisor']} 为组 {gid} 评委"
                        )
                    locked_gid = stu.get("locked")
                    if locked_gid is not None and gid != locked_gid:
                        issues.append(
                            f"result 违反锁定约束：学生 {sid} 锁定在组 {locked_gid}，但结果为组 {gid}"
                        )
                    counts[gid] += 1

                for gid, grp in group_map.items():
                    if counts[gid] > grp["capacity"]:
                        issues.append(
                            f"result 超过组容量上限：组 {gid} 实际分配 {counts[gid]} 人，超过容量 {grp['capacity']}"
                        )

                # moved 一致性检查
                seen_moved: set[str] = set()
                moved_valid = True
                for m_idx, m_sid in enumerate(raw_moved):
                    if not _is_non_empty_str(m_sid):
                        issues.append(f"result.moved[{m_idx}] 必须为非空字符串学号")
                        moved_valid = False
                    elif m_sid in seen_moved:
                        issues.append(f"result.moved 存在重复学号：{m_sid}")
                        moved_valid = False
                    else:
                        seen_moved.add(m_sid)

                if moved_valid and not missing_sids and not extra_sids:
                    expected_moved = {
                        sid
                        for sid, prev_gid in previous_map.items()
                        if raw_assignments.get(sid) != prev_gid
                    }
                    if seen_moved != expected_moved:
                        extra_m = sorted(seen_moved - expected_moved)
                        missing_m = sorted(expected_moved - seen_moved)
                        parts: list[str] = []
                        if missing_m:
                            parts.append(
                                f"漏记变组学号：{'、'.join(missing_m[:5])}"
                                + (f" 等 {len(missing_m)} 人" if len(missing_m) > 5 else "")
                            )
                        if extra_m:
                            parts.append(
                                f"多记未变组学号：{'、'.join(extra_m[:5])}"
                                + (f" 等 {len(extra_m)} 人" if len(extra_m) > 5 else "")
                            )
                        issues.append("result.moved 与 input.previous 不一致（" + "；".join(parts) + "）")

    if issues:
        summary = "；".join(issues[:20])
        if len(issues) > 20:
            summary += f"（另有 {len(issues) - 20} 项错误）"
        raise InvalidFormatError(summary, issues)

    canonical = canonicalize_snapshot_dict(data)
    return ValidatedSnapshot(
        schema_version=schema_val,
        title=title,
        cohort=cohort,
        stage=stage,
        round_num=round_num,
        student_count=len(student_map),
        group_count=len(group_map),
        has_result=has_result,
        canonical_json=canonical,
        sha256=compute_sha256(canonical),
    )
