"""学院答辩业务规则数据模型（ROUND-04B V3）。

核心设计约束：
1. 严禁将专业数量、名称、互换关系写死在算法、校验或界面逻辑中；
   `create_default_majors()` 仅作为新建学院项目时的初始默认配置工厂。
2. 专业使用稳定内部编号 `major_id`（如 M01）关联，改名或修改简称不影响已关联的学生、教师、历史记录。
3. 支持按项目、按版本保存专业配置快照；跨届复制时自动剥离学生名单、历史关联与答辩秘书/助理。
4. 导入解析支持 Excel/WPS 制表符粘贴，遇未识别专业时显式返回待确认列表（允许关联或新增），
   同时区分专业、班级与培养类型（不将“实验班”“专升本”等班级后缀自动拆成新专业）。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import re
from typing import Any

COLLEGE_EXT_SCHEMA_VERSION = 1

TEACHER_STATUSES = frozenset({"formal", "reserve", "inactive"})
CONSTRAINT_KINDS = frozenset(
    {"must_same_group", "forbid_same_group", "member_only", "must_chair"}
)
STAGE_LABELS = {"proposal": "开题答辩", "defense": "毕业论文答辩"}


def _clean_str(val: Any) -> str:
    return str(val).strip() if val is not None else ""


def _clean_str_list(vals: Any) -> list[str]:
    if not isinstance(vals, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in vals:
        s = _clean_str(item)
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _is_exact_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


@dataclass
class MajorDef:
    """动态专业定义（以稳定 major_id 为唯一主键）。"""

    major_id: str
    name: str
    short_name: str
    aliases: list[str] = field(default_factory=list)
    enabled: bool = True
    # 按优先级有序排列的“该专业可用教师专业 ID 列表”；首位通常为本专业 major_id
    allowed_teacher_majors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "major_id": self.major_id,
            "name": self.name,
            "short_name": self.short_name,
            "aliases": list(self.aliases),
            "enabled": bool(self.enabled),
            "allowed_teacher_majors": list(self.allowed_teacher_majors),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MajorDef":
        mid = _clean_str(data.get("major_id"))
        name = _clean_str(data.get("name"))
        short_name = _clean_str(data.get("short_name")) or name
        aliases = _clean_str_list(data.get("aliases", []))
        enabled = bool(data.get("enabled", True))
        allowed = _clean_str_list(data.get("allowed_teacher_majors", []))
        if mid and mid not in allowed:
            allowed = [mid] + allowed
        return cls(
            major_id=mid,
            name=name,
            short_name=short_name,
            aliases=aliases,
            enabled=enabled,
            allowed_teacher_majors=allowed,
        )


@dataclass
class TeacherDef:
    """教师信息定义（职称暂仅记录，不参与算法）。"""

    id: str
    name: str
    major_ids: list[str] = field(default_factory=list)
    title: str = ""
    can_chair: bool = False
    status: str = "formal"  # formal | reserve | inactive

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "major_ids": list(self.major_ids),
            "title": self.title,
            "can_chair": bool(self.can_chair),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TeacherDef":
        status = _clean_str(data.get("status")) or "formal"
        if status not in TEACHER_STATUSES:
            status = "formal"
        return cls(
            id=_clean_str(data.get("id")),
            name=_clean_str(data.get("name")),
            major_ids=_clean_str_list(data.get("major_ids", [])),
            title=_clean_str(data.get("title")),
            can_chair=bool(data.get("can_chair", False)),
            status=status,
        )


@dataclass
class TeacherConstraint:
    """四种硬性教师分组限制。"""

    constraint_id: str
    kind: str  # must_same_group | forbid_same_group | member_only | must_chair
    teacher_ids: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "constraint_id": self.constraint_id,
            "kind": self.kind,
            "teacher_ids": list(self.teacher_ids),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TeacherConstraint":
        return cls(
            constraint_id=_clean_str(data.get("constraint_id")),
            kind=_clean_str(data.get("kind")),
            teacher_ids=_clean_str_list(data.get("teacher_ids", [])),
            note=_clean_str(data.get("note")),
        )


@dataclass
class GroupExtDef:
    """答辩组扩展信息（显式组长/组员角色 + 秘书/助理 + 并列主专业人工指定）。"""

    group_id: str
    chair_id: str | None = None
    member_ids: list[str] = field(default_factory=list)
    secretary: str = ""
    assistant: str = ""
    preferred_main_major_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "chair_id": self.chair_id,
            "member_ids": list(self.member_ids),
            "secretary": self.secretary,
            "assistant": self.assistant,
            "preferred_main_major_id": self.preferred_main_major_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GroupExtDef":
        chair = _clean_str(data.get("chair_id")) or None
        pref = _clean_str(data.get("preferred_main_major_id")) or None
        return cls(
            group_id=_clean_str(data.get("group_id")),
            chair_id=chair,
            member_ids=_clean_str_list(data.get("member_ids", [])),
            secretary=_clean_str(data.get("secretary")),
            assistant=_clean_str(data.get("assistant")),
            preferred_main_major_id=pref,
        )


@dataclass
class StudentExtDef:
    """学生扩展信息（学号关联，保留前导零）。"""

    student_id: str
    class_name: str = ""
    major_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "student_id": self.student_id,
            "class_name": self.class_name,
            "major_id": self.major_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StudentExtDef":
        return cls(
            student_id=_clean_str(data.get("student_id")),
            class_name=_clean_str(data.get("class_name")),
            major_id=_clean_str(data.get("major_id")),
        )


@dataclass
class HistoryLinkConfig:
    """历史答辩组长关联快照（按学号 -> 原组长教师编号关联，单一生效来源模型）。"""

    checked: bool = False
    source_label: str = ""
    source_cohort: int | None = None
    source_stage: str = ""  # proposal | defense | ""
    source_round: int | None = None
    source_rev: int | None = None
    source_project_id: str = ""
    source_mixed_untraceable: bool = False
    chair_by_student: dict[str, str] = field(default_factory=dict)

    def has_known_source(self) -> bool:
        return (
            not self.source_mixed_untraceable
            and self.source_stage in ("proposal", "defense")
            and isinstance(self.source_round, int)
            and not isinstance(self.source_round, bool)
            and self.source_round >= 1
        )

    def format_source_desc(self, fallback_cohort: int | None = None) -> str:
        if self.source_mixed_untraceable:
            return "混合来源（无法追溯，请重新核对）"
        if not self.has_known_source():
            return self.source_label or "来源未知（缺少阶段或次数）"
        cohort_v = self.source_cohort if self.source_cohort is not None else fallback_cohort
        stage_cn = STAGE_LABELS.get(self.source_stage, self.source_stage)
        cohort_prefix = f"{cohort_v}届 " if cohort_v is not None else ""
        return f"{cohort_prefix}第{self.source_round}次{stage_cn}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": bool(self.checked),
            "source_label": self.source_label,
            "source_cohort": self.source_cohort,
            "source_stage": self.source_stage,
            "source_round": self.source_round,
            "source_rev": self.source_rev,
            "source_project_id": self.source_project_id,
            "source_mixed_untraceable": bool(self.source_mixed_untraceable),
            "chair_by_student": {
                str(k): str(v) for k, v in sorted(self.chair_by_student.items())
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HistoryLinkConfig":
        raw_map = data.get("chair_by_student")
        chair_map: dict[str, str] = {}
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                ks = _clean_str(k)
                vs = _clean_str(v)
                if ks and vs:
                    chair_map[ks] = vs
        s_cohort = data.get("source_cohort")
        s_round = data.get("source_round")
        s_rev = data.get("source_rev")
        return cls(
            checked=bool(data.get("checked", False)),
            source_label=_clean_str(data.get("source_label")),
            source_cohort=int(s_cohort) if _is_exact_int(s_cohort) else None,
            source_stage=_clean_str(data.get("source_stage")),
            source_round=int(s_round) if _is_exact_int(s_round) else None,
            source_rev=int(s_rev) if _is_exact_int(s_rev) else None,
            source_project_id=_clean_str(data.get("source_project_id")),
            source_mixed_untraceable=bool(data.get("source_mixed_untraceable", False)),
            chair_by_student=chair_map,
        )


@dataclass
class RuleSettings:
    """当场排组参数（各组最多相差人数，非负整数；0 表示必须完全等人数）。"""

    max_size_diff: int | None = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_size_diff": self.max_size_diff,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RuleSettings":
        raw = data.get("max_size_diff")
        if raw is None:
            return cls(max_size_diff=None)
        if _is_exact_int(raw):
            return cls(max_size_diff=raw)
        return cls(max_size_diff=1)


@dataclass
class CollegeRulesConfig:
    """单版本学院业务规则完整快照。"""

    ext_schema_version: int = COLLEGE_EXT_SCHEMA_VERSION
    college_mode: bool = True
    majors: list[MajorDef] = field(default_factory=list)
    teachers: list[TeacherDef] = field(default_factory=list)
    constraints: list[TeacherConstraint] = field(default_factory=list)
    group_ext: dict[str, GroupExtDef] = field(default_factory=dict)
    student_ext: dict[str, StudentExtDef] = field(default_factory=dict)
    rule_settings: RuleSettings = field(default_factory=RuleSettings)
    history_link: HistoryLinkConfig = field(default_factory=HistoryLinkConfig)
    last_solve_meta: dict[str, Any] | None = None
    lineage: dict[str, Any] | None = None

    def major_map(self) -> dict[str, MajorDef]:
        return {m.major_id: m for m in self.majors}

    def enabled_majors(self) -> list[MajorDef]:
        return [m for m in self.majors if m.enabled]

    def teacher_map(self) -> dict[str, TeacherDef]:
        return {t.id: t for t in self.teachers}

    def next_major_id(self) -> str:
        existing = {m.major_id for m in self.majors}
        idx = 1
        while f"M{idx:02d}" in existing:
            idx += 1
        return f"M{idx:02d}"

    def next_constraint_id(self) -> str:
        existing = {c.constraint_id for c in self.constraints}
        idx = 1
        while f"C{idx:03d}" in existing:
            idx += 1
        return f"C{idx:03d}"

    def clone_for_next_cohort(self) -> "CollegeRulesConfig":
        """跨届复制模板：保留专业配置快照、教师池与限制，彻底清除学生、历史关联、秘书/助理和旧排组结果。"""
        cloned = deepcopy(self)
        cloned.student_ext = {}
        cloned.history_link = HistoryLinkConfig(checked=False)
        cloned.last_solve_meta = None
        cloned.lineage = None
        for gid, gext in cloned.group_ext.items():
            # V3 明确要求：新届默认不复制答辩秘书与答辩助理，也不带入旧届主专业人工覆盖
            gext.secretary = ""
            gext.assistant = ""
            gext.preferred_main_major_id = None
        return cloned

    def to_dict(self) -> dict[str, Any]:
        return {
            "ext_schema_version": self.ext_schema_version,
            "college_mode": bool(self.college_mode),
            "majors": [m.to_dict() for m in self.majors],
            "teachers": [t.to_dict() for t in self.teachers],
            "constraints": [c.to_dict() for c in self.constraints],
            "group_ext": {
                gid: gext.to_dict() for gid, gext in sorted(self.group_ext.items())
            },
            "student_ext": {
                sid: sext.to_dict() for sid, sext in sorted(self.student_ext.items())
            },
            "rule_settings": self.rule_settings.to_dict(),
            "history_link": self.history_link.to_dict(),
            "last_solve_meta": deepcopy(self.last_solve_meta),
            **(
                {"lineage": deepcopy(self.lineage)}
                if self.lineage is not None
                else {}
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CollegeRulesConfig":
        majors = [
            MajorDef.from_dict(m)
            for m in data.get("majors", [])
            if isinstance(m, dict)
        ]
        teachers = [
            TeacherDef.from_dict(t)
            for t in data.get("teachers", [])
            if isinstance(t, dict)
        ]
        constraints = [
            TeacherConstraint.from_dict(c)
            for c in data.get("constraints", [])
            if isinstance(c, dict)
        ]
        raw_gext = data.get("group_ext", {})
        group_ext: dict[str, GroupExtDef] = {}
        if isinstance(raw_gext, dict):
            for gid, item in raw_gext.items():
                if isinstance(item, dict):
                    ge = GroupExtDef.from_dict(item)
                    if not ge.group_id:
                        ge.group_id = _clean_str(gid)
                    if ge.group_id:
                        group_ext[ge.group_id] = ge
        raw_sext = data.get("student_ext", {})
        student_ext: dict[str, StudentExtDef] = {}
        if isinstance(raw_sext, dict):
            for sid, item in raw_sext.items():
                if isinstance(item, dict):
                    se = StudentExtDef.from_dict(item)
                    if not se.student_id:
                        se.student_id = _clean_str(sid)
                    if se.student_id:
                        student_ext[se.student_id] = se

        rule_settings = RuleSettings.from_dict(
            data.get("rule_settings", {})
            if isinstance(data.get("rule_settings"), dict)
            else {}
        )
        history_link = HistoryLinkConfig.from_dict(
            data.get("history_link", {})
            if isinstance(data.get("history_link"), dict)
            else {}
        )
        raw_last = data.get("last_solve_meta")
        return cls(
            ext_schema_version=int(
                data.get("ext_schema_version", COLLEGE_EXT_SCHEMA_VERSION)
            ),
            college_mode=bool(data.get("college_mode", True)),
            majors=majors,
            teachers=teachers,
            constraints=constraints,
            group_ext=group_ext,
            student_ext=student_ext,
            rule_settings=rule_settings,
            history_link=history_link,
            last_solve_meta=deepcopy(raw_last) if isinstance(raw_last, dict) else None,
            lineage=deepcopy(data.get("lineage")) if isinstance(data.get("lineage"), dict) else None,
        )


def create_default_majors() -> list[MajorDef]:
    """生成经管学院当前 6 个初始默认专业配置（仅作新建默认值，后续可任意增改停用）。

    严格遵循 docs/ROUND-04B-v3.md 默认对照表：
    - 经济与金融（M01）: 经济与金融、商务经济学、税收学
    - 商务经济学（M02）: 商务经济学、经济与金融
    - 税收学（M03）: 税收学、经济与金融
    - 物流管理（M04）: 物流管理、供应链管理
    - 供应链管理（M05）: 供应链管理、物流管理
    - 电子商务（M06）: 优先电子商务，缺人时补商务经济学（单向）
    """
    return [
        MajorDef(
            major_id="M01",
            name="经济与金融",
            short_name="经金",
            aliases=["经金", "经济金融"],
            enabled=True,
            allowed_teacher_majors=["M01", "M02", "M03"],
        ),
        MajorDef(
            major_id="M02",
            name="商务经济学",
            short_name="商经",
            aliases=["商经", "商务经济"],
            enabled=True,
            allowed_teacher_majors=["M02", "M01"],
        ),
        MajorDef(
            major_id="M03",
            name="税收学",
            short_name="税收",
            aliases=["税收"],
            enabled=True,
            allowed_teacher_majors=["M03", "M01"],
        ),
        MajorDef(
            major_id="M04",
            name="物流管理",
            short_name="物流",
            aliases=["物流"],
            enabled=True,
            allowed_teacher_majors=["M04", "M05"],
        ),
        MajorDef(
            major_id="M05",
            name="供应链管理",
            short_name="供应链",
            aliases=["供应链"],
            enabled=True,
            allowed_teacher_majors=["M05", "M04"],
        ),
        MajorDef(
            major_id="M06",
            name="电子商务",
            short_name="电商",
            aliases=["电商"],
            enabled=True,
            allowed_teacher_majors=["M06", "M02"],
        ),
    ]


def create_default_college_config(
    *,
    group_ids: list[str] | None = None,
    max_size_diff: int = 1,
) -> CollegeRulesConfig:
    """构造新建学院规则项目的默认配置。"""
    group_ext: dict[str, GroupExtDef] = {}
    for gid in group_ids or []:
        group_ext[gid] = GroupExtDef(group_id=gid)
    return CollegeRulesConfig(
        ext_schema_version=COLLEGE_EXT_SCHEMA_VERSION,
        college_mode=True,
        majors=create_default_majors(),
        teachers=[],
        constraints=[],
        group_ext=group_ext,
        student_ext={},
        rule_settings=RuleSettings(max_size_diff=max_size_diff),
        history_link=HistoryLinkConfig(checked=False),
        last_solve_meta=None,
    )


# ---------------------------------------------------------------------------
# 专业目录查询与 Excel/WPS 粘贴导入解析（含未识别专业待确认，不自动猜测或拆培养类型）
# ---------------------------------------------------------------------------

_BOOL_TRUE = frozenset({"1", "是", "yes", "true", "y", "可", "正式", "组长", "✓", "√"})
_BOOL_FALSE = frozenset({"0", "否", "no", "false", "n", "", "—", "-"})

# 班级培养类型后缀仅用于帮助识别“这是班级而非新专业”，绝不把它们拆成新专业
_CLASS_SUFFIX_PATTERN = re.compile(
    r"(?:实验班|专升本|创新班|卓越班|双学位班|\d+班|\(\d+\)|（\d+）)$"
)


def build_major_lookup(majors: list[MajorDef], *, enabled_only: bool = False) -> dict[str, str]:
    """构造精确名称/简称/别名 -> major_id 映射（不进行模糊近似合并）。"""
    lookup: dict[str, str] = {}
    for m in majors:
        if enabled_only and not m.enabled:
            continue
        for token in [m.major_id, m.name, m.short_name, *m.aliases]:
            key = _clean_str(token).lower()
            if key and key not in lookup:
                lookup[key] = m.major_id
    return lookup


def resolve_major_token(
    raw_token: str,
    majors: list[MajorDef],
    *,
    enabled_only: bool = True,
) -> tuple[str | None, str | None]:
    """严格精确匹配专业文本。

    返回 (major_id, error_reason)：
    - 命中启用专业 -> (major_id, None)
    - 命中已停用专业且 enabled_only=True -> (None, "disabled:<major_id>:<name>")
    - 未识别 -> (None, "unknown")（绝不按近似词自动合并，也不把班级后缀拆成新专业）
    """
    token = _clean_str(raw_token)
    if not token:
        return None, "empty"
    key = token.lower()
    enabled_lookup = build_major_lookup(majors, enabled_only=True)
    if key in enabled_lookup:
        return enabled_lookup[key], None
    if enabled_only:
        all_lookup = build_major_lookup(majors, enabled_only=False)
        if key in all_lookup:
            mid = all_lookup[key]
            m = next(x for x in majors if x.major_id == mid)
            return None, f"disabled:{mid}:{m.name}"
    return None, "unknown"


def _split_row_cells(line: str) -> list[str]:
    if "\t" in line:
        return [c.strip() for c in line.split("\t")]
    if "," in line:
        return [c.strip() for c in line.split(",")]
    return [c.strip() for c in re.split(r"\s{2,}", line.strip())]


def _split_multi_majors(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [p.strip() for p in re.split(r"[/、,，;；|]+", raw) if p.strip()]


def _norm_header_cell(raw: str) -> str:
    return re.sub(r"[\s（）()\[\]【】：:·•/、,，;；|_-]+", "", _clean_str(raw).lower())


_TEACHER_HDR_COL0 = {"教师编号", "编号", "工号", "教师工号", "teacherid", "id"}
_TEACHER_HDR_COL1 = {"教师姓名", "姓名", "教师名称", "name", "teachername"}
_TEACHER_HDR_COL2 = {
    "所属专业",
    "专业",
    "所属专业多个用或分隔",
    "所属专业可多选",
    "major",
    "majors",
    "majorids",
}
_TEACHER_HDR_COL3 = {"职称", "职称仅记录", "title"}
_TEACHER_HDR_COL4 = {
    "可任组长",
    "是否可任组长",
    "组长资格",
    "是否具有组长资格",
    "可任组长是否",
    "是否可任组长是否",
    "canchair",
}
_TEACHER_HDR_COL5_STD = {
    "参评状态",
    "参评身份",
    "状态",
    "参评状态正式预备不参评",
    "参评状态正式预备",
    "status",
}
_TEACHER_HDR_COL5_LEGACY = {"正式参评", "是否正式参评", "是否参加本次正式答辩", "是否参评"}
_TEACHER_HDR_COL6_LEGACY = {"预备教师", "是否预备教师", "是否为预备教师", "预备答辩教师"}

# 仅包含纯表头语义词（严禁把数据别名“预备教师”“正式参评”单独算作强表头词）
_TEACHER_PURE_HEADER_TOKENS = (
    _TEACHER_HDR_COL0
    | _TEACHER_HDR_COL1
    | _TEACHER_HDR_COL2
    | _TEACHER_HDR_COL3
    | _TEACHER_HDR_COL4
    | _TEACHER_HDR_COL5_STD
)


def _col_looks_like_known_major(raw_cell: str, majors: list[MajorDef]) -> bool:
    tokens = _split_multi_majors(raw_cell)
    if not tokens:
        return False
    return all(resolve_major_token(tok, majors, enabled_only=False)[0] is not None for tok in tokens)


def _classify_teacher_first_row(cells: list[str], majors: list[MajorDef]) -> tuple[str, str]:
    """严格按多列表头组合与列位置识别教师名单首行，严禁凭单格或编号子串误判。

    返回 (kind, detail):
      - ("valid_header", "")        : 确认标准 3~6 列表头，安全跳过
      - ("legacy_7col_header", msg) : 确认旧版 7 列（正式参评/预备教师分列）表头，显式拒绝
      - ("ambiguous_header", msg)   : 疑似残缺/错位表头，给出行号并拒绝，严禁静默丢行
      - ("data", "")                : 正常数据行，与其他行执行完全一致的解析与查重
    """
    trimmed = list(cells)
    while trimmed and not _clean_str(trimmed[-1]):
        trimmed.pop()
    if not trimmed:
        return "data", ""

    norm = [_norm_header_cell(c) for c in trimmed]
    n = len(norm)
    m0 = n >= 1 and norm[0] in _TEACHER_HDR_COL0
    m1 = n >= 2 and norm[1] in _TEACHER_HDR_COL1
    m2 = n >= 3 and norm[2] in _TEACHER_HDR_COL2
    m3 = n >= 4 and norm[3] in _TEACHER_HDR_COL3
    m4 = n >= 5 and norm[4] in _TEACHER_HDR_COL4
    m5_std = n >= 6 and norm[5] in _TEACHER_HDR_COL5_STD
    m5_leg = n >= 6 and norm[5] in _TEACHER_HDR_COL5_LEGACY
    m6_leg = n >= 7 and norm[6] in _TEACHER_HDR_COL6_LEGACY

    # 1. 旧版 7 列表头（必须多列位置匹配，防止数据值触发误判）
    if (m0 and m1 and m2 and (m5_leg or m6_leg or n >= 7)) or (
        m5_leg and m6_leg and n >= 7 and not _col_looks_like_known_major(trimmed[2], majors)
    ):
        return (
            "legacy_7col_header",
            f"检测到 {n} 列旧版表头（含“正式参评/预备教师”分列），"
            "已拒绝导入以防预备教师被误判；请使用最新 6 列表头："
            "教师编号 | 教师姓名 | 所属专业 | 职称 | 可任组长 | 参评状态（填写：正式/预备/不参评）",
        )

    # 2. 严格确认的标准表头（至少完整匹配前 3 列位置，且后续非空列逐列匹配标准列名、不超过 6 列）
    if m0 and m1 and m2 and n <= 6:
        extras_ok = True
        if n >= 4 and norm[3] and not m3:
            extras_ok = False
        if n >= 5 and norm[4] and not m4:
            extras_ok = False
        if n >= 6 and norm[5] and not m5_std:
            extras_ok = False
        if extras_ok:
            return "valid_header", ""
        return (
            "ambiguous_header",
            "疑似表头行但列名不完整或顺序与标准 6 列不一致；"
            "请核对表头为“教师编号 | 教师姓名 | 所属专业 | 职称 | 可任组长 | 参评状态”，或删除表头后仅粘贴数据行",
        )

    # 3. 疑似残缺/错位表头（多列命中纯表头词，且第 3 列不是已知专业名）-> 显式拒绝而非静默跳过
    col2_is_major = n >= 3 and _col_looks_like_known_major(trimmed[2], majors)
    pure_hits = sum(1 for tok in norm if tok in _TEACHER_PURE_HEADER_TOKENS)
    if not col2_is_major and pure_hits >= 2:
        return (
            "ambiguous_header",
            "首行疑似残缺或列序错位的表头，无法安全判断是表头还是数据行；"
            "请使用标准 6 列表头（教师编号 | 教师姓名 | 所属专业 | 职称 | 可任组长 | 参评状态）或直接粘贴无表头数据行",
        )

    return "data", ""


_STUDENT_HDR_COL0 = {"学号", "学生学号", "studentid", "id"}
_STUDENT_HDR_COL1 = {"姓名", "学生姓名", "name", "studentname"}
_STUDENT_HDR_COL2 = {"班级", "专业班级", "所在班级", "class", "classname"}
_STUDENT_HDR_COL3 = {"专业", "所属专业", "专业名称", "major", "majorname"}
_STUDENT_HDR_COL4 = {
    "指导教师编号",
    "指导老师编号",
    "指导教师",
    "指导老师",
    "导师",
    "导师编号",
    "确定导师姓名",
    "advisor",
    "advisorid",
}
_STUDENT_HDR_COL5 = {"锁定组号", "锁定组别", "锁定", "locked", "lockedgroup"}
_STUDENT_PURE_HEADER_TOKENS = (
    _STUDENT_HDR_COL0
    | _STUDENT_HDR_COL1
    | _STUDENT_HDR_COL2
    | _STUDENT_HDR_COL3
    | _STUDENT_HDR_COL4
    | _STUDENT_HDR_COL5
)


def _classify_student_first_row(cells: list[str], majors: list[MajorDef]) -> tuple[str, str]:
    """严格按多列表头组合与列位置识别学生名单首行，严禁凭单格或学号子串（如 ID001）误判。"""
    trimmed = list(cells)
    while trimmed and not _clean_str(trimmed[-1]):
        trimmed.pop()
    if not trimmed:
        return "data", ""

    norm = [_norm_header_cell(c) for c in trimmed]
    n = len(norm)
    m0 = n >= 1 and norm[0] in _STUDENT_HDR_COL0
    m1 = n >= 2 and norm[1] in _STUDENT_HDR_COL1
    m2 = n >= 3 and norm[2] in _STUDENT_HDR_COL2
    m3 = n >= 4 and norm[3] in _STUDENT_HDR_COL3
    m4 = n >= 5 and norm[4] in _STUDENT_HDR_COL4
    m5 = n >= 6 and norm[5] in _STUDENT_HDR_COL5

    if m0 and m1 and m2 and m3 and m4 and n <= 6:
        if n == 6 and norm[5] and not m5:
            return (
                "ambiguous_header",
                "首行疑似学生表头但第 6 列名不标准；请使用“学号 | 姓名 | 班级 | 专业 | 指导教师编号 | 锁定组号（可选）”或直接粘贴无表头数据行",
            )
        return "valid_header", ""

    col3_is_major = n >= 4 and _col_looks_like_known_major(trimmed[3], majors)
    pure_hits = sum(1 for tok in norm if tok in _STUDENT_PURE_HEADER_TOKENS)
    if not col3_is_major and pure_hits >= 2:
        return (
            "ambiguous_header",
            "首行疑似残缺或列序错位的学生表头，无法安全判断是表头还是数据行；"
            "请使用标准列序（学号 | 姓名 | 班级 | 专业 | 指导教师编号 | 锁定组号）或直接粘贴无表头数据行",
        )

    return "data", ""


def parse_teachers_tsv(
    raw_text: str,
    majors: list[MajorDef],
) -> dict[str, Any]:
    """解析从 Excel/WPS 复制粘贴的教师名单（严格 6 列标准版式）。

    标准 6 列顺序（与《空白模板-教师名单与资格导入.xlsx》完全一致）：
      1. 教师编号（按既有规范去除首尾空白并保留前导零）
      2. 教师姓名
      3. 所属专业（多个用“/”或“、”分隔）
      4. 职称（仅记录）
      5. 可任组长（是/否）
      6. 参评状态（正式 / 预备 / 不参评）

    安全边界：
    - 若检测到旧版 7 列模板（含“正式参评/预备教师”两列或第 7 列及以上存在多余非空内容），
      立即显式拒绝并给出中文修复提示，严禁静默忽略第 7 列导致预备教师误变为正式或不参评；
    - 参评状态严禁填模糊的“是/否”或留空（6 列时），仅接受明确身份（正式/预备/不参评）；
    - 同批出现重复教师编号（含完全相同的两条记录）必须整批拦截，标明编号、行号及冲突字段，
      绝不允许后行静默覆盖前行；
    - 遇到未识别专业或已停用专业时，不静默忽略，原样列入 unknown_majors 与 row_errors。
    """
    status_cn = {"formal": "正式", "reserve": "预备", "inactive": "不参评"}
    major_name_by_id = {m.major_id: m.name for m in majors}

    rows: list[TeacherDef] = []
    row_entries: list[tuple[int, TeacherDef]] = []
    seen_raw_ids: dict[str, list[dict[str, Any]]] = {}
    row_errors: list[dict[str, Any]] = []
    unknown_majors: dict[str, list[int]] = {}
    disabled_majors: dict[str, list[int]] = {}

    first_non_empty_seen = False
    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        if not line.strip():
            continue
        cells = _split_row_cells(line)
        if not first_non_empty_seen:
            first_non_empty_seen = True
            hdr_kind, hdr_msg = _classify_teacher_first_row(cells, majors)
            if hdr_kind == "valid_header":
                continue
            if hdr_kind in ("legacy_7col_header", "ambiguous_header"):
                row_errors.append(
                    {
                        "line": line_no,
                        "raw": line,
                        "code": "LEGACY_7COL_HEADER" if hdr_kind == "legacy_7col_header" else "AMBIGUOUS_HEADER",
                        "reason": hdr_msg,
                    }
                )
                continue

        if len(cells) < 3:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": "列数不足（至少需要：教师编号、教师姓名、所属专业；完整标准为 6 列）",
                }
            )
            continue

        # 严格拦截 7 列及以上（或末尾多余列含数据/第 6 列含模糊值）
        extra_cells = cells[6:] if len(cells) > 6 else []
        if extra_cells and (
            any(c != "" for c in extra_cells)
            or cells[5].strip().lower() in ("", "是", "否", "y", "n", "yes", "no", "1", "0", "true", "false")
        ):
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": (
                        f"检测到 {len(cells)} 列数据（第 7 列及以后存在多余列，疑似旧版“正式参评/预备教师”分列），"
                        "已拒绝导入以防预备教师被误识别为正式或不参评；"
                        "请合并为 6 列，第 6 列“参评状态”仅填写：正式 / 预备 / 不参评"
                    ),
                }
            )
            continue

        tid = _clean_str(cells[0])
        name = _clean_str(cells[1])
        raw_majors = _split_multi_majors(cells[2])
        title = _clean_str(cells[3]) if len(cells) >= 4 else ""
        chair_raw = _clean_str(cells[4]).lower() if len(cells) >= 5 else ""
        has_status_col = len(cells) >= 6
        status_raw = _clean_str(cells[5]) if has_status_col else "正式"

        if not tid or not name:
            row_errors.append(
                {"line": line_no, "raw": line, "reason": "教师编号与姓名不能为空"}
            )
            continue

        seen_raw_ids.setdefault(tid, []).append(
            {
                "line": line_no,
                "raw": line,
                "name": name,
                "majors_raw": "/".join(raw_majors),
                "title": title,
                "chair_raw": _clean_str(cells[4]) if len(cells) >= 5 else "",
                "status_raw": status_raw,
                "teacher": None,
            }
        )

        major_ids: list[str] = []
        row_major_issues: list[str] = []
        for tok in raw_majors:
            mid, err = resolve_major_token(tok, majors, enabled_only=True)
            if mid:
                if mid not in major_ids:
                    major_ids.append(mid)
            elif err and err.startswith("disabled:"):
                _, d_mid, d_name = err.split(":", 2)
                disabled_majors.setdefault(f"{tok}（{d_name}/{d_mid}）", []).append(line_no)
                row_major_issues.append(f"专业“{tok}”在本届已停用")
            else:
                unknown_majors.setdefault(tok, []).append(line_no)
                row_major_issues.append(f"未识别的专业“{tok}”")

        if not raw_majors:
            row_major_issues.append("未填写所属专业")

        if chair_raw in _BOOL_TRUE:
            can_chair = True
        elif chair_raw in _BOOL_FALSE:
            can_chair = False
        else:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": f"无法识别的组长资格值“{cells[4]}”（请填 是/否）",
                }
            )
            continue

        s_lower = status_raw.lower()
        if has_status_col and s_lower == "":
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": "第 6 列“参评状态”不能为空，请明确填写：正式 / 预备 / 不参评（禁止留空以防误判）",
                }
            )
            continue
        if s_lower in ("正式", "参评", "正式参评", "formal"):
            status = "formal"
        elif s_lower in ("预备", "预备教师", "reserve"):
            status = "reserve"
        elif s_lower in ("不参评", "停用", "inactive"):
            status = "inactive"
        else:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": f"无法识别的参评状态“{status_raw}”（第 6 列请明确填写：正式 / 预备 / 不参评，禁止填“是/否”）",
                }
            )
            continue

        if row_major_issues:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": "；".join(row_major_issues),
                    "teacher_id": tid,
                    "teacher_name": name,
                }
            )
            continue

        t_def = TeacherDef(
            id=tid,
            name=name,
            major_ids=major_ids,
            title=title,
            can_chair=can_chair,
            status=status,
        )
        seen_raw_ids[tid][-1]["teacher"] = t_def
        row_entries.append((line_no, t_def))

    # 统一检查同批重复教师编号（含完全相同的两条记录），严禁后行静默覆盖前行
    duplicate_teachers: list[dict[str, Any]] = []
    for tid, occs in seen_raw_ids.items():
        if len(occs) <= 1:
            continue
        lines_list = [o["line"] for o in occs]
        conflict_fields: list[str] = []
        conflict_details: list[str] = []

        def _vals(getter: Any) -> list[str]:
            return list(dict.fromkeys(getter(o) for o in occs))

        names_v = _vals(lambda o: o["teacher"].name if o["teacher"] else o["name"])
        if len(names_v) > 1:
            conflict_fields.append("姓名")
            conflict_details.append(f"姓名（{' / '.join(names_v)}）")

        majors_v = _vals(
            lambda o: "、".join(major_name_by_id.get(m, m) for m in o["teacher"].major_ids)
            if o["teacher"]
            else o["majors_raw"]
        )
        if len(majors_v) > 1:
            conflict_fields.append("所属专业")
            conflict_details.append(f"所属专业（{' / '.join(majors_v)}）")

        titles_v = _vals(lambda o: (o["teacher"].title if o["teacher"] else o["title"]) or "空")
        if len(titles_v) > 1:
            conflict_fields.append("职称")
            conflict_details.append(f"职称（{' / '.join(titles_v)}）")

        chairs_v = _vals(
            lambda o: ("是" if o["teacher"].can_chair else "否")
            if o["teacher"]
            else (o["chair_raw"] or "空")
        )
        if len(chairs_v) > 1:
            conflict_fields.append("可任组长")
            conflict_details.append(f"可任组长（{' / '.join(chairs_v)}）")

        statuses_v = _vals(
            lambda o: status_cn.get(o["teacher"].status, o["teacher"].status)
            if o["teacher"]
            else (o["status_raw"] or "空")
        )
        if len(statuses_v) > 1:
            conflict_fields.append("参评状态")
            conflict_details.append(f"参评状态（{' / '.join(statuses_v)}）")

        identical = len(conflict_fields) == 0
        lines_txt = "、".join(str(x) for x in lines_list)
        if identical:
            reason = (
                f"同批教师编号“{tid}”重复出现（第 {lines_txt} 行，记录内容完全相同）；"
                "已整批拒绝导入，请删除重复行后重试"
            )
        else:
            reason = (
                f"同批教师编号“{tid}”重复出现（第 {lines_txt} 行），冲突字段："
                + "、".join(conflict_details)
                + "；已整批拒绝导入，请修正或合并重复编号后重试"
            )

        duplicate_teachers.append(
            {
                "teacher_id": tid,
                "lines": lines_list,
                "identical": identical,
                "conflict_fields": conflict_fields,
                "conflict_details": conflict_details,
                "reason": reason,
            }
        )
        row_errors.append(
            {
                "line": lines_list[-1],
                "lines": lines_list,
                "raw": occs[-1]["raw"],
                "teacher_id": tid,
                "code": "DUPLICATE_TEACHER_IN_BATCH",
                "conflict_fields": conflict_fields,
                "identical": identical,
                "reason": reason,
            }
        )

    if duplicate_teachers or row_errors or unknown_majors or disabled_majors:
        rows = []
    else:
        rows = [t for _, t in row_entries]

    return {
        "teachers": rows,
        "row_errors": row_errors,
        "duplicate_teachers": duplicate_teachers,
        "unknown_majors": [
            {
                "token": tok,
                "lines": lns,
                "looks_like_class": bool(_CLASS_SUFFIX_PATTERN.search(tok)),
            }
            for tok, lns in unknown_majors.items()
        ],
        "disabled_majors": [
            {"token": tok, "lines": lns} for tok, lns in disabled_majors.items()
        ],
    }


def parse_students_tsv(
    raw_text: str,
    majors: list[MajorDef],
) -> dict[str, Any]:
    """解析从 Excel/WPS 复制粘贴的学生名单。

    支持列顺序：
      学号（保留前导零） | 姓名 | 班级 | 专业 | 指导教师编号 | 锁定组号（可选）
    同批重复学号（含完全相同行）整批拦截，禁止静默覆盖。
    """
    students: list[dict[str, Any]] = []
    student_ext: dict[str, StudentExtDef] = {}
    seen_raw_ids: dict[str, list[dict[str, Any]]] = {}
    row_errors: list[dict[str, Any]] = []
    unknown_majors: dict[str, list[int]] = {}
    disabled_majors: dict[str, list[int]] = {}

    first_non_empty_seen = False
    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        if not line.strip():
            continue
        cells = _split_row_cells(line)
        if not first_non_empty_seen:
            first_non_empty_seen = True
            hdr_kind, hdr_msg = _classify_student_first_row(cells, majors)
            if hdr_kind == "valid_header":
                continue
            if hdr_kind == "ambiguous_header":
                row_errors.append(
                    {
                        "line": line_no,
                        "raw": line,
                        "code": "AMBIGUOUS_HEADER",
                        "reason": hdr_msg,
                    }
                )
                continue
        if len(cells) < 5:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": "列数不足（至少需要：学号、姓名、班级、专业、指导教师编号）",
                }
            )
            continue

        sid = _clean_str(cells[0])
        name = _clean_str(cells[1])
        class_name = _clean_str(cells[2])
        major_raw = _clean_str(cells[3])
        advisor = _clean_str(cells[4])
        locked = _clean_str(cells[5]) if len(cells) >= 6 and _clean_str(cells[5]) else None

        if not sid or not name or not advisor:
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": "学号、姓名和指导教师编号不能为空",
                }
            )
            continue

        seen_raw_ids.setdefault(sid, []).append(
            {
                "line": line_no,
                "raw": line,
                "name": name,
                "class_name": class_name,
                "major_raw": major_raw,
                "advisor": advisor,
                "locked": locked or "",
            }
        )

        mid, err = resolve_major_token(major_raw, majors, enabled_only=True)
        if not mid:
            if err and err.startswith("disabled:"):
                _, d_mid, d_name = err.split(":", 2)
                disabled_majors.setdefault(f"{major_raw}（{d_name}/{d_mid}）", []).append(line_no)
                reason = f"学生专业“{major_raw}”在本届已停用"
            else:
                unknown_majors.setdefault(major_raw, []).append(line_no)
                hint = (
                    "（注意：看起来包含班级/培养类型后缀，请确认专业列不要填班级）"
                    if _CLASS_SUFFIX_PATTERN.search(major_raw)
                    else ""
                )
                reason = f"未识别的专业“{major_raw}”{hint}"
            row_errors.append(
                {
                    "line": line_no,
                    "raw": line,
                    "reason": reason,
                    "student_id": sid,
                    "student_name": name,
                }
            )
            continue

        stu_item: dict[str, Any] = {
            "id": sid,
            "name": name,
            "advisor": advisor,
        }
        if locked:
            stu_item["locked"] = locked
        students.append(stu_item)
        student_ext[sid] = StudentExtDef(
            student_id=sid,
            class_name=class_name,
            major_id=mid,
        )

    duplicate_students: list[dict[str, Any]] = []
    for sid, occs in seen_raw_ids.items():
        if len(occs) <= 1:
            continue
        lines_list = [o["line"] for o in occs]
        conflict_fields: list[str] = []
        conflict_details: list[str] = []
        for field_key, field_label in (
            ("name", "姓名"),
            ("class_name", "班级"),
            ("major_raw", "专业"),
            ("advisor", "指导教师"),
            ("locked", "锁定组号"),
        ):
            vals = list(dict.fromkeys((o[field_key] or "空") for o in occs))
            if len(vals) > 1:
                conflict_fields.append(field_label)
                conflict_details.append(f"{field_label}（{' / '.join(vals)}）")
        identical = len(conflict_fields) == 0
        lines_txt = "、".join(str(x) for x in lines_list)
        if identical:
            reason = f"同批学号“{sid}”重复出现（第 {lines_txt} 行，记录内容完全相同）；已整批拒绝导入，请删除重复行后重试"
        else:
            reason = (
                f"同批学号“{sid}”重复出现（第 {lines_txt} 行），冲突字段："
                + "、".join(conflict_details)
                + "；已整批拒绝导入，请修正重复学号后重试"
            )
        duplicate_students.append(
            {
                "student_id": sid,
                "lines": lines_list,
                "identical": identical,
                "conflict_fields": conflict_fields,
                "reason": reason,
            }
        )
        row_errors.append(
            {
                "line": lines_list[-1],
                "lines": lines_list,
                "raw": occs[-1]["raw"],
                "student_id": sid,
                "code": "DUPLICATE_STUDENT_IN_BATCH",
                "conflict_fields": conflict_fields,
                "identical": identical,
                "reason": reason,
            }
        )

    if duplicate_students or row_errors or unknown_majors or disabled_majors:
        students = []
        student_ext = {}

    return {
        "students": students,
        "student_ext": student_ext,
        "row_errors": row_errors,
        "duplicate_students": duplicate_students,
        "unknown_majors": [
            {
                "token": tok,
                "lines": lns,
                "looks_like_class": bool(_CLASS_SUFFIX_PATTERN.search(tok)),
            }
            for tok, lns in unknown_majors.items()
        ],
        "disabled_majors": [
            {"token": tok, "lines": lns} for tok, lns in disabled_majors.items()
        ],
    }
