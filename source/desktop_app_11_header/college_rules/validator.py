"""独立学院答辩规则校验器（ROUND-04B V3）。

严格与求解算法解耦，绝不让算法“自己判断自己是否正确”。
同时提供：
1. validate_major_catalog / inspect_major_disable_impact（动态专业目录与停用影响检查）
2. validate_teacher_pool_and_constraints（教师池、组长资格、四种硬限制矛盾精确定位）
3. validate_teacher_groups（每组3人、1组长2组员显式角色、预备教师隔离、全部硬限制核查）
4. evaluate_group_major_match（单组主专业判定、至少2人匹配主专业/允许替代、第3人规则与依据记录）
5. validate_college_assignment（全场硬规则 + 分项优化指标 + 历史组长核对/未核对标记）
6. validate_two_group_change（预留给第五轮手动换组复核两个组，严禁旁路跳过校验）
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from .models import (
    CONSTRAINT_KINDS,
    TEACHER_STATUSES,
    CollegeRulesConfig,
    GroupExtDef,
    MajorDef,
    TeacherConstraint,
    TeacherDef,
)


def _is_exact_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


@dataclass
class ValidationFinding:
    """结构化校验问题项（精确定位冲突类型、涉及对象与原因）。"""

    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    group_id: str = ""
    student_id: str = ""
    teacher_ids: list[str] = field(default_factory=list)
    constraint_ids: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "group_id": self.group_id,
            "student_id": self.student_id,
            "teacher_ids": list(self.teacher_ids),
            "constraint_ids": list(self.constraint_ids),
            "details": dict(self.details),
        }


# ---------------------------------------------------------------------------
# 1. 动态专业目录校验与停用影响分析
# ---------------------------------------------------------------------------


def validate_major_catalog(majors: list[MajorDef]) -> list[ValidationFinding]:
    """校验动态专业目录：主键唯一、重名/简称/别名冲突、替代引用合法、至少有启用专业。"""
    findings: list[ValidationFinding] = []
    if not majors:
        findings.append(
            ValidationFinding(
                severity="error",
                code="MAJOR_CATALOG_EMPTY",
                message="专业目录不能为空，请至少配置一个启用专业",
            )
        )
        return findings

    by_id: dict[str, MajorDef] = {}
    name_owners: dict[str, str] = {}
    token_owners: dict[str, tuple[str, str]] = {}

    for m in majors:
        if not m.major_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAJOR_ID_EMPTY",
                    message=f"专业“{m.name or '未命名'}”缺少稳定内部编号",
                )
            )
            continue
        if m.major_id in by_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAJOR_ID_DUPLICATE",
                    message=f"存在重复的专业内部编号：{m.major_id}",
                )
            )
            continue
        by_id[m.major_id] = m

        if not m.name:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAJOR_NAME_EMPTY",
                    message=f"专业编号 {m.major_id} 的名称不能为空",
                )
            )
            continue

        name_key = m.name.strip().lower()
        if name_key in name_owners:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAJOR_NAME_DUPLICATE",
                    message=f"专业名称冲突：“{m.name}”同时出现在 {name_owners[name_key]} 与 {m.major_id}",
                )
            )
        else:
            name_owners[name_key] = m.major_id

        # 名称、简称、别名全局不能与另一个专业冲突（确保导入精确映射无歧义）
        own_tokens = set()
        for label, tok in [
            ("名称", m.name),
            ("简称", m.short_name),
            *[("别名", a) for a in m.aliases],
        ]:
            t_clean = tok.strip()
            if not t_clean:
                continue
            tk = t_clean.lower()
            if tk in own_tokens:
                continue
            own_tokens.add(tk)
            if tk in token_owners:
                other_id, other_name = token_owners[tk]
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="MAJOR_ALIAS_CONFLICT",
                        message=(
                            f"专业导入标识冲突：“{t_clean}”（{m.name} 的{label}）"
                            f"与专业“{other_name}”（{other_id}）冲突，请修改后再保存"
                        ),
                    )
                )
            else:
                token_owners[tk] = (m.major_id, m.name)

    if not any(m.enabled for m in majors):
        findings.append(
            ValidationFinding(
                severity="error",
                code="NO_ENABLED_MAJOR",
                message="当前没有任何启用中的专业，请至少保留一个启用专业",
            )
        )

    for m in majors:
        if not m.major_id:
            continue
        if m.major_id not in m.allowed_teacher_majors:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAJOR_SELF_MISSING",
                    message=f"专业“{m.name}”的可用教师专业列表中缺少本专业自身",
                )
            )
        seen_a: set[str] = set()
        for target_mid in m.allowed_teacher_majors:
            if target_mid not in by_id:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="MAJOR_RULE_UNKNOWN_TARGET",
                        message=f"专业“{m.name}”的可用评委规则引用了不存在的专业编号 {target_mid}",
                    )
                )
            elif target_mid in seen_a:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="MAJOR_RULE_DUPLICATE_TARGET",
                        message=f"专业“{m.name}”的可用评委列表中重复配置了专业 {target_mid}",
                    )
                )
            seen_a.add(target_mid)

    return findings


def inspect_major_disable_impact(
    config: CollegeRulesConfig,
    major_id: str,
    *,
    students: list[dict[str, Any]] | None = None,
    assignments: dict[str, str] | None = None,
) -> dict[str, Any]:
    """停用专业前的影响评估：列出在用学生、班级、教师、组别与替代规则引用。"""
    major_map = config.major_map()
    target = major_map.get(major_id)
    if target is None:
        return {
            "exists": False,
            "can_disable": False,
            "reason": f"未找到专业编号 {major_id}",
        }

    active_sids = (
        {str(s["id"]) for s in students}
        if students is not None
        else set(config.student_ext.keys())
    )
    stu_ids: list[str] = []
    classes: set[str] = set()
    groups: set[str] = set()
    for sid in sorted(active_sids):
        sext = config.student_ext.get(sid)
        if sext and sext.major_id == major_id:
            stu_ids.append(sid)
            if sext.class_name:
                classes.add(sext.class_name)
            if assignments and sid in assignments:
                groups.add(assignments[sid])

    formal_teachers = [
        t.id for t in config.teachers if t.status == "formal" and major_id in t.major_ids
    ]
    reserve_teachers = [
        t.id for t in config.teachers if t.status == "reserve" and major_id in t.major_ids
    ]
    other_teachers = [
        t.id for t in config.teachers if t.status == "inactive" and major_id in t.major_ids
    ]
    rule_refs = [
        {"major_id": m.major_id, "name": m.name}
        for m in config.majors
        if m.major_id != major_id and m.enabled and major_id in m.allowed_teacher_majors
    ]
    pref_groups = [
        gid
        for gid, ge in config.group_ext.items()
        if ge.preferred_main_major_id == major_id
    ]
    groups.update(pref_groups)

    blocking_reasons: list[str] = []
    if stu_ids:
        blocking_reasons.append(f"仍有 {len(stu_ids)} 名在用学生归属该专业")
    if formal_teachers:
        blocking_reasons.append(f"仍有 {len(formal_teachers)} 名正式参评教师归属该专业")
    if reserve_teachers:
        blocking_reasons.append(f"仍有 {len(reserve_teachers)} 名预备教师归属该专业")

    enabled_others = [m for m in config.majors if m.enabled and m.major_id != major_id]
    if target.enabled and not enabled_others:
        blocking_reasons.append("该专业是最后一个启用中的专业，无法全部停用")

    return {
        "exists": True,
        "major_id": major_id,
        "major_name": target.name,
        "student_count": len(stu_ids),
        "class_count": len(classes),
        "classes": sorted(classes),
        "formal_teacher_count": len(formal_teachers),
        "reserve_teacher_count": len(reserve_teachers),
        "inactive_teacher_count": len(other_teachers),
        "teacher_ids": formal_teachers + reserve_teachers,
        "group_ids": sorted(groups),
        "rule_references": rule_refs,
        "can_disable": len(blocking_reasons) == 0,
        "blocking_reasons": blocking_reasons,
    }


def effective_allowed_majors(
    main_major_id: str, major_map: dict[str, MajorDef]
) -> list[str]:
    """读取主专业当届有效的有序可用教师专业列表（仅启用专业，严禁链式推导）。"""
    m = major_map.get(main_major_id)
    if m is None or not m.enabled:
        return []
    out: list[str] = []
    for target_mid in m.allowed_teacher_majors:
        tm = major_map.get(target_mid)
        if tm is not None and tm.enabled and target_mid not in out:
            out.append(target_mid)
    return out


# ---------------------------------------------------------------------------
# 2. 教师名单与四种硬限制矛盾检查（精确定位冲突限制与连带传递影响）
# ---------------------------------------------------------------------------


def analyze_teacher_constraints(
    config: CollegeRulesConfig,
    group_count: int,
) -> dict[str, Any]:
    """全面校验教师名单、正式人数、组长池与四种硬限制的内部一致性与传递冲突。"""
    findings: list[ValidationFinding] = []
    major_map = config.major_map()
    enabled_major_ids = {m.major_id for m in config.majors if m.enabled}

    teacher_by_id: dict[str, TeacherDef] = {}
    for t in config.teachers:
        if not t.id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_ID_EMPTY",
                    message=f"教师“{t.name or '未命名'}”缺少教师编号",
                )
            )
            continue
        if t.id in teacher_by_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_ID_DUPLICATE",
                    message=f"存在重复教师编号：{t.id}（正式名单与预备名单不得重复）",
                    teacher_ids=[t.id],
                )
            )
            continue
        if t.status not in TEACHER_STATUSES:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_STATUS_INVALID",
                    message=f"教师 {t.id}（{t.name}）的参评状态无效：{t.status}",
                    teacher_ids=[t.id],
                )
            )
            continue
        teacher_by_id[t.id] = t

    formal_teachers = [t for t in teacher_by_id.values() if t.status == "formal"]
    reserve_teachers = [t for t in teacher_by_id.values() if t.status == "reserve"]
    formal_ids = {t.id for t in formal_teachers}

    # 正式教师专业归属检查
    for t in formal_teachers:
        if not t.major_ids:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_MAJOR_MISSING",
                    message=f"正式教师 {t.name}（{t.id}）未配置所属专业",
                    teacher_ids=[t.id],
                )
            )
            continue
        valid_enabled = [mid for mid in t.major_ids if mid in enabled_major_ids]
        unknown = [mid for mid in t.major_ids if mid not in major_map]
        disabled = [
            mid for mid in t.major_ids if mid in major_map and mid not in enabled_major_ids
        ]
        if unknown:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_MAJOR_UNKNOWN",
                    message=f"正式教师 {t.name}（{t.id}）包含不存在的专业编号：{', '.join(unknown)}",
                    teacher_ids=[t.id],
                )
            )
        if disabled and not valid_enabled:
            d_names = [major_map[mid].name for mid in disabled]
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="TEACHER_MAJOR_DISABLED",
                    message=f"正式教师 {t.name}（{t.id}）所属专业已停用（{'、'.join(d_names)}），请重新关联启用专业",
                    teacher_ids=[t.id],
                )
            )

    # 正式人数与 3 × 组数严格核对（禁止擅自补预备或降正式）
    required_formal = group_count * 3
    if group_count <= 0:
        findings.append(
            ValidationFinding(
                severity="error",
                code="GROUP_COUNT_INVALID",
                message="答辩组数量必须为正整数",
            )
        )
    elif len(formal_teachers) < required_formal:
        diff = required_formal - len(formal_teachers)
        findings.append(
            ValidationFinding(
                severity="error",
                code="FORMAL_TEACHER_SHORTAGE",
                message=(
                    f"正式参评教师人数不足：当前勾选 {len(formal_teachers)} 人，"
                    f"{group_count} 组共需 {required_formal} 人，缺少 {diff} 人"
                    f"（另有预备教师 {len(reserve_teachers)} 人不会自动补入，请手动调整名单或组数）"
                ),
                details={
                    "formal_count": len(formal_teachers),
                    "required_count": required_formal,
                    "shortage": diff,
                    "reserve_count": len(reserve_teachers),
                },
            )
        )
    elif len(formal_teachers) > required_formal:
        extra = len(formal_teachers) - required_formal
        findings.append(
            ValidationFinding(
                severity="error",
                code="FORMAL_TEACHER_EXCESS",
                message=(
                    f"正式参评教师人数超出：当前勾选 {len(formal_teachers)} 人，"
                    f"{group_count} 组仅需 {required_formal} 人，多出 {extra} 人"
                    f"（请手动取消 {extra} 人的正式参评勾选或调整答辩组数，系统不会擅自改为预备）"
                ),
                details={
                    "formal_count": len(formal_teachers),
                    "required_count": required_formal,
                    "excess": extra,
                },
            )
        )

    # 解析四种硬限制并检查单条合法性与相互冲突
    must_chair_cids: dict[str, list[str]] = defaultdict(list)
    member_only_cids: dict[str, list[str]] = defaultdict(list)
    same_edges: list[tuple[str, str, str]] = []  # (tid_a, tid_b, constraint_id)
    forbid_pairs: list[tuple[str, str, str]] = []  # (tid_a, tid_b, constraint_id)

    for c in config.constraints:
        cid = c.constraint_id or "(未编号限制)"
        if c.kind not in CONSTRAINT_KINDS:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CONSTRAINT_KIND_INVALID",
                    message=f"限制 {cid} 的类型无效：{c.kind}",
                    constraint_ids=[cid],
                )
            )
            continue

        # 检查是否引用不存在或非正式参评人员
        bad_refs: list[str] = []
        for tid in c.teacher_ids:
            if tid not in teacher_by_id:
                bad_refs.append(f"{tid}（不存在）")
            elif tid not in formal_ids:
                st = teacher_by_id[tid].status
                st_label = "预备教师" if st == "reserve" else "未参评"
                bad_refs.append(f"{teacher_by_id[tid].name}（{tid}，{st_label}）")
        if bad_refs:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CONSTRAINT_NON_FORMAL_REF",
                    message=f"限制 {cid} 引用了未参加正式答辩的教师：{'、'.join(bad_refs)}",
                    teacher_ids=list(c.teacher_ids),
                    constraint_ids=[cid],
                )
            )
            continue

        if c.kind == "must_same_group":
            if len(c.teacher_ids) < 2:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="CONSTRAINT_TOO_FEW_TEACHERS",
                        message=f"限制 {cid}（必须同组）至少需要选择 2 名正式教师",
                        teacher_ids=list(c.teacher_ids),
                        constraint_ids=[cid],
                    )
                )
                continue
            anchor = c.teacher_ids[0]
            for other in c.teacher_ids[1:]:
                same_edges.append((anchor, other, cid))
        elif c.kind == "forbid_same_group":
            if len(c.teacher_ids) < 2:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="CONSTRAINT_TOO_FEW_TEACHERS",
                        message=f"限制 {cid}（禁止同组）至少需要选择 2 名正式教师",
                        teacher_ids=list(c.teacher_ids),
                        constraint_ids=[cid],
                    )
                )
                continue
            for i in range(len(c.teacher_ids)):
                for j in range(i + 1, len(c.teacher_ids)):
                    forbid_pairs.append((c.teacher_ids[i], c.teacher_ids[j], cid))
        elif c.kind == "must_chair":
            if not c.teacher_ids:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="CONSTRAINT_TOO_FEW_TEACHERS",
                        message=f"限制 {cid}（必须任组长）至少需要选择 1 名正式教师",
                        constraint_ids=[cid],
                    )
                )
                continue
            for tid in c.teacher_ids:
                must_chair_cids[tid].append(cid)
        elif c.kind == "member_only":
            if not c.teacher_ids:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="CONSTRAINT_TOO_FEW_TEACHERS",
                        message=f"限制 {cid}（只能任组员）至少需要选择 1 名正式教师",
                        constraint_ids=[cid],
                    )
                )
                continue
            for tid in c.teacher_ids:
                member_only_cids[tid].append(cid)

    # 检查强制组长资格与仅组员互斥
    for tid, cids in must_chair_cids.items():
        t = teacher_by_id[tid]
        if not t.can_chair:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MUST_CHAIR_NO_QUALIFICATION",
                    message=f"限制 {', '.join(cids)} 要求 {t.name}（{tid}）必须担任组长，但该教师未勾选“可任组长”资格",
                    teacher_ids=[tid],
                    constraint_ids=list(cids),
                )
            )
        if tid in member_only_cids:
            all_cids = list(dict.fromkeys(cids + member_only_cids[tid]))
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CONFLICT_MUST_CHAIR_AND_MEMBER_ONLY",
                    message=(
                        f"限制冲突：教师 {t.name}（{tid}）同时被设为“必须担任组长”（{', '.join(cids)}）"
                        f"与“只能担任组员”（{', '.join(member_only_cids[tid])}）"
                    ),
                    teacher_ids=[tid],
                    constraint_ids=all_cids,
                )
            )

    # 并查集求 must_same_group 连通分量（连带传递影响）
    parent: dict[str, str] = {tid: tid for tid in formal_ids}
    comp_cids: dict[str, set[str]] = defaultdict(set)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, cid in same_edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
            comp_cids[ra].update(comp_cids[rb])
        comp_cids[ra].add(cid)

    components: dict[str, list[str]] = defaultdict(list)
    for tid in sorted(formal_ids):
        components[find(tid)].append(tid)

    # 1) 检查每个连通分量大小是否超过 3
    # 2) 检查连通分量内是否有 >= 2 名强制组长
    # 3) 检查大小恰好为 3 的连通分量是否无人可任组长
    blocks: list[list[str]] = []
    for root, members in components.items():
        blocks.append(members)
        cids_involved = sorted(comp_cids.get(root, set()))
        if len(members) > 3:
            names = "、".join(f"{teacher_by_id[m].name}({m})" for m in members)
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MUST_SAME_GROUP_OVERFLOW",
                    message=(
                        f"同组限制人数超限：受限制 {', '.join(cids_involved)} 传递绑定影响，"
                        f"{names} 共 {len(members)} 人被要求在同一组，超过每组 3 人上限"
                    ),
                    teacher_ids=members,
                    constraint_ids=cids_involved,
                )
            )
        mc_in_comp = [m for m in members if m in must_chair_cids]
        if len(mc_in_comp) >= 2:
            mc_cids = list(
                dict.fromkeys(
                    cids_involved
                    + [cid for m in mc_in_comp for cid in must_chair_cids[m]]
                )
            )
            names = "、".join(f"{teacher_by_id[m].name}({m})" for m in mc_in_comp)
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CONFLICT_TWO_MUST_CHAIR_SAME_GROUP",
                    message=(
                        f"限制冲突：{names} 均为“必须担任组长”，但被同组限制绑定在同一组"
                        f"（每组仅能设 1 名组长，相关限制：{', '.join(mc_cids)}）"
                    ),
                    teacher_ids=mc_in_comp,
                    constraint_ids=mc_cids,
                )
            )
        if len(members) == 3:
            eligible_in_comp = [
                m
                for m in members
                if teacher_by_id[m].can_chair and m not in member_only_cids
            ]
            if not eligible_in_comp:
                names = "、".join(f"{teacher_by_id[m].name}({m})" for m in members)
                mo_cids = [cid for m in members for cid in member_only_cids.get(m, [])]
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="MUST_SAME_GROUP_NO_CHAIR",
                        message=(
                            f"限制冲突：{names} 被绑定组成完整 3 人组，但 3 人均无法担任组长"
                            f"（无组长资格或被限为仅任组员）"
                        ),
                        teacher_ids=members,
                        constraint_ids=list(dict.fromkeys(cids_involved + mo_cids)),
                    )
                )

    # 检查 must_same_group 与 forbid_same_group 的直接与传递冲突
    reported_forbid_conflicts: set[tuple[str, str, str]] = set()
    for a, b, f_cid in forbid_pairs:
        if find(a) == find(b):
            key = (min(a, b), max(a, b), f_cid)
            if key in reported_forbid_conflicts:
                continue
            reported_forbid_conflicts.add(key)
            same_cids = sorted(comp_cids.get(find(a), set()))
            all_cids = list(dict.fromkeys(same_cids + [f_cid]))
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CONFLICT_SAME_AND_FORBID",
                    message=(
                        f"限制冲突：{teacher_by_id[a].name}（{a}）与 {teacher_by_id[b].name}（{b}）"
                        f"受同组限制（{', '.join(same_cids)}）约束必须同组，"
                        f"但同时被限制 {f_cid} 禁止同组"
                    ),
                    teacher_ids=[a, b],
                    constraint_ids=all_cids,
                )
            )

    # 组长池数量检查（区分可任组长、仅组员排除、强制组长超组数）
    must_chair_set = set(must_chair_cids.keys())
    member_only_set = set(member_only_cids.keys())
    eligible_chairs = [
        t.id
        for t in formal_teachers
        if t.can_chair and t.id not in member_only_set
    ]
    # 另外，若一个同组块里有 k >= 2 名可任组长，该块最多只能为 1 个组提供组长！
    max_distinct_chair_groups = sum(
        1
        for members in components.values()
        if any(teacher_by_id[m].can_chair and m not in member_only_set for m in members)
    )

    if group_count > 0:
        if len(must_chair_set) > group_count:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MUST_CHAIR_EXCEEDS_GROUPS",
                    message=(
                        f"强制担任组长的教师共 {len(must_chair_set)} 人，"
                        f"超过答辩组总数 {group_count} 组"
                    ),
                    teacher_ids=sorted(must_chair_set),
                    constraint_ids=sorted(
                        {cid for cids in must_chair_cids.values() for cid in cids}
                    ),
                )
            )
        if len(eligible_chairs) < group_count:
            shortage = group_count - len(eligible_chairs)
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CHAIR_POOL_SHORTAGE",
                    message=(
                        f"可担任组长的正式教师不足：当前有效可任组长 {len(eligible_chairs)} 人"
                        f"（已排除被限制“只能任组员”的教师），{group_count} 组至少缺 {shortage} 人"
                    ),
                    details={
                        "eligible_chair_count": len(eligible_chairs),
                        "group_count": group_count,
                        "shortage": shortage,
                    },
                )
            )
        elif max_distinct_chair_groups < group_count:
            shortage = group_count - max_distinct_chair_groups
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CHAIR_POOL_BOUND_SHORTAGE",
                    message=(
                        f"受“必须同组”绑定影响，多名具组长资格的教师被合并到同一组，"
                        f"最多仅能覆盖 {max_distinct_chair_groups} 个组的组长席位，"
                        f"{group_count} 组至少缺 {shortage} 位独立组长"
                    ),
                )
            )

    return {
        "ok": not any(f.severity == "error" for f in findings),
        "findings": findings,
        "formal_teachers": formal_teachers,
        "reserve_teachers": reserve_teachers,
        "teacher_by_id": teacher_by_id,
        "must_chair_ids": must_chair_set,
        "member_only_ids": member_only_set,
        "eligible_chair_ids": set(eligible_chairs),
        "same_components": blocks,
        "forbid_pairs": {(min(a, b), max(a, b)) for a, b, _ in forbid_pairs},
        "forbid_pair_cids": {(min(a, b), max(a, b)): cid for a, b, cid in forbid_pairs},
    }


# ---------------------------------------------------------------------------
# 3. 教师分组结果独立校验（3人/组、显式组长+2组员、预备隔离、全部硬限制）
# ---------------------------------------------------------------------------


def validate_teacher_groups(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
) -> dict[str, Any]:
    """独立校验当前各组评委编排（含显式组长与两名组员角色）。"""
    analysis = analyze_teacher_constraints(config, len(groups))
    findings: list[ValidationFinding] = list(analysis["findings"])
    teacher_by_id: dict[str, TeacherDef] = analysis["teacher_by_id"]
    formal_ids = {t.id for t in analysis["formal_teachers"]}
    reserve_ids = {t.id for t in analysis["reserve_teachers"]}

    seen_rooms: dict[str, str] = {}
    seen_teachers: dict[str, str] = {}
    teacher_group: dict[str, str] = {}
    group_chair: dict[str, str] = {}
    group_members: dict[str, list[str]] = {}

    for grp in groups:
        gid = str(grp.get("id", ""))
        room = str(grp.get("room", ""))
        if room:
            if room in seen_rooms:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="DUPLICATE_ROOM",
                        message=f"教室重复：{room} 同时分配给了 {seen_rooms[room]} 与 {gid}",
                        group_id=gid,
                    )
                )
            else:
                seen_rooms[room] = gid

        gext = config.group_ext.get(gid)
        raw_teachers = [str(t) for t in grp.get("teachers", [])]

        # 显式角色必填：不得凭列表第一项猜测组长
        if gext is None or not gext.chair_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CHAIR_ROLE_MISSING",
                    message=f"组 {gid} 未显式指定组长（系统禁止凭评委列表第一项猜测组长）",
                    group_id=gid,
                )
            )
            continue

        chair_id = gext.chair_id
        member_ids = list(gext.member_ids)
        role_all = [chair_id] + member_ids

        if len(member_ids) != 2 or len(set(role_all)) != 3:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="GROUP_TEACHER_ROLE_COUNT",
                    message=f"组 {gid} 必须恰好由 1 名组长和 2 名不同组员构成（当前组长 {chair_id}，组员 {member_ids}）",
                    group_id=gid,
                    teacher_ids=role_all,
                )
            )
            continue

        if set(raw_teachers) != set(role_all) or len(raw_teachers) != 3:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="GROUP_TEACHER_LIST_MISMATCH",
                    message=f"组 {gid} 的评委列表 {raw_teachers} 与显式角色记录（组长 {chair_id}，组员 {member_ids}）不一致",
                    group_id=gid,
                    teacher_ids=role_all,
                )
            )

        for tid in role_all:
            if tid in reserve_ids:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="RESERVE_TEACHER_ASSIGNED",
                        message=f"组 {gid} 误用了预备教师 {teacher_by_id[tid].name}（{tid}），预备教师不得参与正式排组",
                        group_id=gid,
                        teacher_ids=[tid],
                    )
                )
                continue
            if tid not in formal_ids:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="NON_FORMAL_TEACHER_ASSIGNED",
                        message=f"组 {gid} 包含未参评或未知教师 {tid}",
                        group_id=gid,
                        teacher_ids=[tid],
                    )
                )
                continue
            if tid in seen_teachers:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="DUPLICATE_TEACHER_ACROSS_GROUPS",
                        message=f"教师 {teacher_by_id[tid].name}（{tid}）重复出现在 {seen_teachers[tid]} 与 {gid}",
                        group_id=gid,
                        teacher_ids=[tid],
                    )
                )
            else:
                seen_teachers[tid] = gid
                teacher_group[tid] = gid

        # 组长资格校验
        if chair_id in teacher_by_id:
            chair_t = teacher_by_id[chair_id]
            if not chair_t.can_chair:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="CHAIR_NOT_QUALIFIED",
                        message=f"组 {gid} 的组长 {chair_t.name}（{chair_id}）未勾选“可任组长”资格",
                        group_id=gid,
                        teacher_ids=[chair_id],
                    )
                )
            if chair_id in analysis["member_only_ids"]:
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="VIOLATE_MEMBER_ONLY",
                        message=f"组 {gid} 违反硬限制：{chair_t.name}（{chair_id}）被设为“只能任组员”，不得担任组长",
                        group_id=gid,
                        teacher_ids=[chair_id],
                    )
                )

        for mid in member_ids:
            if mid in analysis["must_chair_ids"]:
                mt = teacher_by_id[mid]
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="VIOLATE_MUST_CHAIR",
                        message=f"组 {gid} 违反硬限制：{mt.name}（{mid}）被设为“必须任组长”，不能仅任组员",
                        group_id=gid,
                        teacher_ids=[mid],
                    )
                )

        group_chair[gid] = chair_id
        group_members[gid] = member_ids

    # 校验所有正式教师均已编组
    missing_formal = sorted(formal_ids - set(teacher_group.keys()))
    if missing_formal and len(formal_ids) == len(groups) * 3:
        findings.append(
            ValidationFinding(
                severity="error",
                code="UNASSIGNED_FORMAL_TEACHERS",
                message=f"以下正式参评教师尚未编入任何答辩组：{'、'.join(missing_formal[:8])}",
                teacher_ids=missing_formal,
            )
        )

    # 校验四种硬限制在编组结果中的满足情况
    for c in config.constraints:
        cid = c.constraint_id or "(未编号)"
        if c.kind == "must_same_group":
            gids = {teacher_group.get(tid) for tid in c.teacher_ids if tid in teacher_group}
            if len(gids) > 1:
                names = "、".join(
                    f"{teacher_by_id[t].name}({t}@{teacher_group.get(t, '未分组')})"
                    for t in c.teacher_ids
                    if t in teacher_by_id
                )
                findings.append(
                    ValidationFinding(
                        severity="error",
                        code="VIOLATE_MUST_SAME_GROUP",
                        message=f"违反同组限制 {cid}：{names} 未分配到同一组",
                        teacher_ids=list(c.teacher_ids),
                        constraint_ids=[cid],
                    )
                )
        elif c.kind == "forbid_same_group":
            for i in range(len(c.teacher_ids)):
                for j in range(i + 1, len(c.teacher_ids)):
                    a, b = c.teacher_ids[i], c.teacher_ids[j]
                    if a in teacher_group and teacher_group[a] == teacher_group.get(b):
                        findings.append(
                            ValidationFinding(
                                severity="error",
                                code="VIOLATE_FORBID_SAME_GROUP",
                                message=(
                                    f"违反禁止同组限制 {cid}：{teacher_by_id[a].name}（{a}）"
                                    f"与 {teacher_by_id[b].name}（{b}）被同排在 {teacher_group[a]}"
                                ),
                                group_id=teacher_group[a],
                                teacher_ids=[a, b],
                                constraint_ids=[cid],
                            )
                        )

    return {
        "ok": not any(f.severity == "error" for f in findings),
        "findings": findings,
        "group_chair": group_chair,
        "group_members": group_members,
        "teacher_group": teacher_group,
        "analysis": analysis,
    }


# ---------------------------------------------------------------------------
# 4. 单组专业匹配独立判定（遵循 V3 五项决定第 1、2 条）
# ---------------------------------------------------------------------------


def evaluate_group_major_match(
    *,
    group_id: str,
    student_major_ids: list[str],
    chair_id: str | None,
    member_ids: list[str],
    preferred_main_major_id: str | None,
    major_map: dict[str, MajorDef],
    teacher_by_id: dict[str, TeacherDef],
) -> dict[str, Any]:
    """独立判定单个答辩组的主专业与 3 名评委的专业匹配合规性及依据。

    规则（严格对齐 ROUND-04B-v3.md）：
    - 以组内学生人数最多的专业为主专业；若并列最多，优先采用用户指定的 preferred_main_major_id，
      否则返回 main_major_tie=True 要求用户确认；
    - 至少 2 名不同评委匹配主专业或其当届有效允许替代专业（严禁链式推导）；
    - 单一专业组（无其他专业学生）：第 3 名评委同样必须匹配主专业或其允许替代专业；
    - 混合专业组（存在其他专业学生）：第 3 名评委可匹配主专业/其允许替代专业，
      或者直接匹配组内实际存在的其他学生专业（少数专业仅按直接匹配，不扩展其替代专业）；
    - 一名多专业教师只占 1 席、只计 1 次，优先采用“直接匹配”作为依据。
    """
    counts = Counter(m for m in student_major_ids if m)
    total_students = len(student_major_ids)
    missing_major_students = sum(1 for m in student_major_ids if not m)

    if total_students == 0:
        return {
            "ok": True,
            "is_empty_group": True,
            "main_major_id": None,
            "main_major_name": "",
            "main_major_tie": False,
            "tied_major_ids": [],
            "student_major_counts": {},
            "is_mixed_major": False,
            "teacher_matches": [],
            "borrow_notes": [],
            "findings": [],
        }

    findings: list[ValidationFinding] = []
    if missing_major_students > 0:
        findings.append(
            ValidationFinding(
                severity="error",
                code="STUDENT_MAJOR_MISSING",
                message=f"组 {group_id} 有 {missing_major_students} 名学生缺少专业信息，请补录后再校验",
                group_id=group_id,
            )
        )

    if not counts:
        return {
            "ok": False,
            "is_empty_group": False,
            "main_major_id": None,
            "main_major_name": "",
            "main_major_tie": False,
            "tied_major_ids": [],
            "student_major_counts": {},
            "is_mixed_major": False,
            "teacher_matches": [],
            "borrow_notes": [],
            "findings": findings,
        }

    max_cnt = max(counts.values())
    top_majors = sorted([mid for mid, c in counts.items() if c == max_cnt])
    main_major_tie = False
    tied_major_ids: list[str] = []

    if len(top_majors) == 1:
        main_major_id = top_majors[0]
    else:
        if preferred_main_major_id and preferred_main_major_id in top_majors:
            main_major_id = preferred_main_major_id
        else:
            main_major_tie = True
            tied_major_ids = top_majors
            # 暂以第一个并列专业给出诊断参考，同时明确报待指定错误
            main_major_id = top_majors[0]
            tied_names = "、".join(
                major_map[mid].name if mid in major_map else mid for mid in top_majors
            )
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAIN_MAJOR_TIE_UNRESOLVED",
                    message=(
                        f"组 {group_id} 存在主专业人数并列（{tied_names} 各 {max_cnt} 人），"
                        "请在并列专业中明确指定该组主专业"
                    ),
                    group_id=group_id,
                    details={"tied_major_ids": top_majors, "count": max_cnt},
                )
            )

    main_major = major_map.get(main_major_id)
    main_major_name = main_major.name if main_major else main_major_id
    if main_major is None or not main_major.enabled:
        findings.append(
            ValidationFinding(
                severity="error",
                code="MAIN_MAJOR_NOT_ENABLED",
                message=f"组 {group_id} 的主专业 {main_major_name}（{main_major_id}）不存在或已停用",
                group_id=group_id,
            )
        )

    allowed_list = effective_allowed_majors(main_major_id, major_map)
    minority_majors = sorted([mid for mid in counts.keys() if mid != main_major_id])
    is_mixed = len(minority_majors) > 0

    role_entries: list[tuple[str, str]] = []
    if chair_id:
        role_entries.append((chair_id, "组长"))
    for mid in member_ids:
        role_entries.append((mid, "组员"))

    # 去重计数（1人只占1席、只计1次）
    unique_tids: list[tuple[str, str]] = []
    seen_t: set[str] = set()
    for tid, role in role_entries:
        if tid and tid not in seen_t:
            seen_t.add(tid)
            unique_tids.append((tid, role))

    teacher_matches: list[dict[str, Any]] = []
    main_match_count = 0
    third_slot_eligible_count = 0
    borrow_notes: list[str] = []

    for tid, role in unique_tids:
        t = teacher_by_id.get(tid)
        t_name = t.name if t else tid
        t_majors = list(t.major_ids) if t else []

        # 优先直接匹配主专业 -> 次选主专业有序替代专业 -> 混合组直接匹配少数专业
        match_kind = "unmatched"
        used_major_id = ""
        used_major_name = ""
        priority_rank: int | None = None
        basis = "不匹配该组任何允许专业"

        if main_major_id in t_majors and main_major_id in allowed_list:
            match_kind = "direct_main"
            used_major_id = main_major_id
            used_major_name = main_major_name
            priority_rank = 0
            basis = f"直接匹配主专业（{main_major_name}）"
            main_match_count += 1
            third_slot_eligible_count += 1
        else:
            # 按 allowed_list 顺序查找替代匹配（严禁链式推导）
            found_sub: tuple[str, int] | None = None
            for rank, cand_mid in enumerate(allowed_list):
                if cand_mid != main_major_id and cand_mid in t_majors:
                    found_sub = (cand_mid, rank)
                    break
            if found_sub is not None:
                sub_mid, rank = found_sub
                sub_name = major_map[sub_mid].name if sub_mid in major_map else sub_mid
                match_kind = "substitute_main"
                used_major_id = sub_mid
                used_major_name = sub_name
                priority_rank = rank
                basis = f"替代匹配主专业（以{sub_name}替代{main_major_name}，顺位第 {rank + 1}）"
                borrow_notes.append(
                    f"组 {group_id}（主专业：{main_major_name}）由 {t_name}（{tid}，{role}）"
                    f"以“{sub_name}”顺位替代匹配"
                )
                main_match_count += 1
                third_slot_eligible_count += 1
            elif is_mixed:
                # 混合专业组第 3 人名额：仅允许直接匹配组内实际存在的其他学生专业
                direct_minor = next((m for m in t_majors if m in minority_majors), None)
                if direct_minor is not None:
                    mn_name = (
                        major_map[direct_minor].name
                        if direct_minor in major_map
                        else direct_minor
                    )
                    match_kind = "direct_minority"
                    used_major_id = direct_minor
                    used_major_name = mn_name
                    priority_rank = None
                    basis = f"直接匹配组内其他学生专业（{mn_name}）"
                    third_slot_eligible_count += 1

        teacher_matches.append(
            {
                "teacher_id": tid,
                "teacher_name": t_name,
                "role": role,
                "teacher_major_ids": t_majors,
                "teacher_major_names": [
                    major_map[m].name if m in major_map else m for m in t_majors
                ],
                "match_kind": match_kind,
                "used_major_id": used_major_id,
                "used_major_name": used_major_name,
                "priority_rank": priority_rank,
                "basis": basis,
            }
        )

    # 硬性判定
    if len(unique_tids) != 3:
        findings.append(
            ValidationFinding(
                severity="error",
                code="GROUP_TEACHER_COUNT_NOT_3",
                message=f"组 {group_id} 评委人数不是 3 位不同教师（当前 {len(unique_tids)} 位）",
                group_id=group_id,
            )
        )
    else:
        if main_match_count < 2:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MAIN_MAJOR_MATCH_LT_2",
                    message=(
                        f"组 {group_id}（主专业：{main_major_name}）仅有 {main_match_count} 位评委"
                        f"匹配主专业或其允许替代专业，违反“至少 2 名不同评委匹配主专业”要求"
                    ),
                    group_id=group_id,
                    teacher_ids=[tm["teacher_id"] for tm in teacher_matches],
                )
            )
        if not is_mixed and main_match_count < 3:
            bad = [
                f"{tm['teacher_name']}({tm['teacher_id']})"
                for tm in teacher_matches
                if tm["match_kind"] not in ("direct_main", "substitute_main")
            ]
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="PURE_MAJOR_THIRD_TEACHER_INVALID",
                    message=(
                        f"组 {group_id} 为单一专业组（全部为{main_major_name}学生），"
                        f"但评委 {'、'.join(bad)} 不在{main_major_name}允许专业范围内"
                    ),
                    group_id=group_id,
                    teacher_ids=[
                        tm["teacher_id"]
                        for tm in teacher_matches
                        if tm["match_kind"] not in ("direct_main", "substitute_main")
                    ],
                )
            )
        elif is_mixed and third_slot_eligible_count < 3:
            bad = [
                f"{tm['teacher_name']}({tm['teacher_id']})"
                for tm in teacher_matches
                if tm["match_kind"] == "unmatched"
            ]
            minor_names = "、".join(
                major_map[m].name if m in major_map else m for m in minority_majors
            )
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="MIXED_MAJOR_THIRD_TEACHER_INVALID",
                    message=(
                        f"组 {group_id} 为混合专业组（主专业：{main_major_name}，其他专业：{minor_names}），"
                        f"评委 {'、'.join(bad)} 既不匹配主专业及允许替代，也未直接匹配组内其他学生专业"
                    ),
                    group_id=group_id,
                    teacher_ids=[
                        tm["teacher_id"]
                        for tm in teacher_matches
                        if tm["match_kind"] == "unmatched"
                    ],
                )
            )

    return {
        "ok": not any(f.severity == "error" for f in findings),
        "is_empty_group": False,
        "main_major_id": main_major_id,
        "main_major_name": main_major_name,
        "main_major_tie": main_major_tie,
        "tied_major_ids": tied_major_ids,
        "student_major_counts": {
            mid: {
                "count": cnt,
                "name": major_map[mid].name if mid in major_map else mid,
            }
            for mid, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        },
        "is_mixed_major": is_mixed,
        "main_match_count": main_match_count,
        "teacher_matches": teacher_matches,
        "borrow_notes": borrow_notes,
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# 5. 全场独立规则校验（全部 10 条硬规则 + 4 项优化指标 + 历史核对状态）
# ---------------------------------------------------------------------------


def validate_max_size_diff_setting(max_size_diff: Any) -> tuple[int | None, ValidationFinding | None]:
    """校验“各组最多相差人数”配置：必须为 None 或非负整数（0 表示必须完全等人数）。"""
    if max_size_diff is None:
        return None, None
    if not _is_exact_int(max_size_diff) or max_size_diff < 0:
        return None, ValidationFinding(
            severity="error",
            code="INVALID_MAX_SIZE_DIFF",
            message=f"“各组最多相差人数”必须为非负整数（当前值：{max_size_diff!r}）",
        )
    return int(max_size_diff), None


def validate_college_assignment(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
    assignments: dict[str, str],
) -> dict[str, Any]:
    """独立全量校验学院规则排组方案，输出合规结论、全部问题与四级分项指标。"""
    findings: list[ValidationFinding] = []
    findings.extend(validate_major_catalog(config.majors))

    max_diff, diff_err = validate_max_size_diff_setting(config.rule_settings.max_size_diff)
    if diff_err is not None:
        findings.append(diff_err)

    tg_report = validate_teacher_groups(config, groups)
    findings.extend(tg_report["findings"])

    major_map = config.major_map()
    teacher_by_id: dict[str, TeacherDef] = tg_report["analysis"]["teacher_by_id"]
    group_chair: dict[str, str] = tg_report["group_chair"]
    group_members: dict[str, list[str]] = tg_report["group_members"]
    group_by_id = {str(g["id"]): g for g in groups}

    # 学生全覆盖、唯一性、指导教师回避、锁定、容量校验
    student_by_id: dict[str, dict[str, Any]] = {}
    for s in students:
        sid = str(s["id"])
        if sid in student_by_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="DUPLICATE_STUDENT",
                    message=f"存在重复学号：{sid}",
                    student_id=sid,
                )
            )
            continue
        student_by_id[sid] = s

    expected_sids = set(student_by_id.keys())
    actual_sids = set(assignments.keys())
    missing_sids = sorted(expected_sids - actual_sids)
    extra_sids = sorted(actual_sids - expected_sids)
    if missing_sids:
        findings.append(
            ValidationFinding(
                severity="error",
                code="STUDENT_UNASSIGNED",
                message=f"有 {len(missing_sids)} 名学生遗漏未分配（如：{'、'.join(missing_sids[:5])}）",
                student_id=missing_sids[0],
            )
        )
    if extra_sids:
        findings.append(
            ValidationFinding(
                severity="error",
                code="UNKNOWN_STUDENT_ASSIGNED",
                message=f"排组结果包含 {len(extra_sids)} 名名单外学号（如：{'、'.join(extra_sids[:5])}）",
                student_id=extra_sids[0],
            )
        )

    group_students: dict[str, list[dict[str, Any]]] = {gid: [] for gid in group_by_id}
    group_teacher_sets: dict[str, set[str]] = {}
    for gid, g in group_by_id.items():
        tset = set(str(t) for t in g.get("teachers", []))
        if gid in group_chair:
            tset.add(group_chair[gid])
        for mid in group_members.get(gid, []):
            tset.add(mid)
        group_teacher_sets[gid] = tset

    for sid, stu in student_by_id.items():
        gid = assignments.get(sid)
        if gid is None:
            continue
        if gid not in group_by_id:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="UNKNOWN_GROUP_ASSIGNED",
                    message=f"学生 {stu['name']}（{sid}）被分配到不存在的组 {gid}",
                    student_id=sid,
                    group_id=str(gid),
                )
            )
            continue
        group_students[gid].append(stu)

        # 指导教师回避（包含组长和两名组员，按教师编号严格判定）
        advisor = str(stu["advisor"])
        if advisor in group_teacher_sets[gid]:
            adv_name = teacher_by_id[advisor].name if advisor in teacher_by_id else advisor
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="ADVISOR_CONFLICT",
                    message=f"违反导师回避：学生 {stu['name']}（{sid}）的指导教师 {adv_name}（{advisor}）在组 {gid} 担任评委",
                    group_id=gid,
                    student_id=sid,
                    teacher_ids=[advisor],
                )
            )

        # 已锁定学生不得移动
        locked = stu.get("locked")
        if locked is not None and str(locked) != gid:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="LOCK_VIOLATION",
                    message=f"违反锁定约束：学生 {stu['name']}（{sid}）已锁定在 {locked}，不能移动到 {gid}",
                    group_id=gid,
                    student_id=sid,
                )
            )

    # 容量与最大人数差校验
    counts: dict[str, int] = {gid: len(group_students[gid]) for gid in group_by_id}
    for gid, g in group_by_id.items():
        cap = int(g["capacity"])
        if counts[gid] > cap:
            findings.append(
                ValidationFinding(
                    severity="error",
                    code="CAPACITY_EXCEEDED",
                    message=f"组 {gid} 当前人数 {counts[gid]} 人，超过容量上限 {cap} 人",
                    group_id=gid,
                )
            )

    actual_diff = (max(counts.values()) - min(counts.values())) if counts else 0
    theoretical_min_diff = (
        0
        if (not groups or len(student_by_id) % len(groups) == 0)
        else 1
    )
    if max_diff is not None and counts and actual_diff > max_diff:
        findings.append(
            ValidationFinding(
                severity="error",
                code="MAX_SIZE_DIFF_EXCEEDED",
                message=(
                    f"违反最大人数差限制：当前各组人数区间 {min(counts.values())}–{max(counts.values())} 人，"
                    f"相差 {actual_diff} 人，超过设定上限 {max_diff} 人"
                    + (
                        f"（{len(student_by_id)} 人分 {len(groups)} 组的理论最小人数差为 {theoretical_min_diff} 人）"
                        if theoretical_min_diff > max_diff
                        else ""
                    )
                ),
                details={
                    "min_count": min(counts.values()),
                    "max_count": max(counts.values()),
                    "actual_diff": actual_diff,
                    "max_size_diff": max_diff,
                    "theoretical_min_diff": theoretical_min_diff,
                },
            )
        )

    # 逐组专业匹配独立判定
    group_reports: dict[str, dict[str, Any]] = {}
    all_borrow_notes: list[str] = []
    for gid in group_by_id:
        gext = config.group_ext.get(gid)
        stu_majors = [
            (config.student_ext[str(s["id"])].major_id if str(s["id"]) in config.student_ext else "")
            for s in group_students[gid]
        ]
        m_eval = evaluate_group_major_match(
            group_id=gid,
            student_major_ids=stu_majors,
            chair_id=group_chair.get(gid),
            member_ids=group_members.get(gid, []),
            preferred_main_major_id=gext.preferred_main_major_id if gext else None,
            major_map=major_map,
            teacher_by_id=teacher_by_id,
        )
        findings.extend(m_eval["findings"])
        all_borrow_notes.extend(m_eval["borrow_notes"])
        group_reports[gid] = {
            "group_id": gid,
            "room": str(group_by_id[gid]["room"]),
            "count": counts[gid],
            "capacity": int(group_by_id[gid]["capacity"]),
            "chair_id": group_chair.get(gid),
            "chair_name": (
                teacher_by_id[group_chair[gid]].name
                if group_chair.get(gid) in teacher_by_id
                else (group_chair.get(gid) or "")
            ),
            "member_ids": group_members.get(gid, []),
            "member_names": [
                teacher_by_id[m].name if m in teacher_by_id else m
                for m in group_members.get(gid, [])
            ],
            "secretary": gext.secretary if gext else "",
            "assistant": gext.assistant if gext else "",
            "major_match": m_eval,
        }

    # 四项优化指标独立统计
    class_groups: dict[str, set[str]] = defaultdict(set)
    major_groups: dict[str, set[str]] = defaultdict(set)
    for sid, gid in assignments.items():
        if sid not in student_by_id or gid not in group_by_id:
            continue
        sext = config.student_ext.get(sid)
        if sext:
            if sext.class_name:
                class_groups[sext.class_name].add(gid)
            if sext.major_id:
                major_groups[sext.major_id].add(gid)

    class_split_extra = sum(max(0, len(gs) - 1) for gs in class_groups.values())
    split_classes_count = sum(1 for gs in class_groups.values() if len(gs) > 1)
    major_split_extra = sum(max(0, len(gs) - 1) for gs in major_groups.values())
    split_majors_count = sum(1 for gs in major_groups.values() if len(gs) > 1)

    # 历史组长重复统计（仅比较 原组长 == 新组长；原组长任组员不计，无历史标未核对）
    history_link = config.history_link
    history_checked = bool(history_link.checked)
    history_repeat_students: list[dict[str, str]] = []
    history_checked_students = 0
    history_unchecked_students = 0
    if history_checked:
        for sid, stu in student_by_id.items():
            prev_chair = history_link.chair_by_student.get(sid)
            if not prev_chair:
                history_unchecked_students += 1
                continue
            history_checked_students += 1
            gid = assignments.get(sid)
            new_chair = group_chair.get(gid or "")
            if new_chair and new_chair == prev_chair:
                history_repeat_students.append(
                    {
                        "student_id": sid,
                        "student_name": str(stu["name"]),
                        "group_id": gid or "",
                        "chair_id": new_chair,
                        "chair_name": (
                            teacher_by_id[new_chair].name
                            if new_chair in teacher_by_id
                            else new_chair
                        ),
                    }
                )
        history_status = (
            "checked" if history_unchecked_students == 0 else "partial_checked"
        )
    else:
        history_unchecked_students = len(student_by_id)
        history_status = "unchecked"

    metrics = {
        "student_count": len(student_by_id),
        "group_count": len(group_by_id),
        "min_group_size": min(counts.values()) if counts else 0,
        "max_group_size": max(counts.values()) if counts else 0,
        "size_diff": actual_diff,
        "max_size_diff_limit": max_diff,
        "theoretical_min_diff": theoretical_min_diff,
        "class_count": len(class_groups),
        "class_split_count": class_split_extra,
        "split_classes_count": split_classes_count,
        "major_count": len(major_groups),
        "major_split_count": major_split_extra,
        "split_majors_count": split_majors_count,
        "history_status": history_status,  # checked | partial_checked | unchecked
        "history_source_label": history_link.source_label if history_checked else "",
        "history_checked_students": history_checked_students,
        "history_unchecked_students": history_unchecked_students,
        "history_chair_repeat_count": (
            len(history_repeat_students) if history_checked else None
        ),
        "history_repeat_students": history_repeat_students,
        "borrow_count": len(all_borrow_notes),
        "borrow_notes": all_borrow_notes,
    }

    error_findings = [f for f in findings if f.severity == "error"]
    return {
        "ok": len(error_findings) == 0,
        "error_count": len(error_findings),
        "findings": [f.to_dict() for f in findings],
        "group_reports": group_reports,
        "metrics": metrics,
    }


# ---------------------------------------------------------------------------
# 6. 第五轮复用入口：单人手动换组 & 双人同时互换独立校验（严禁旁路跳过）
# ---------------------------------------------------------------------------


def _classify_manual_failure(findings: list[dict[str, Any]]) -> str:
    """将独立校验器的错误码映射为标准手动调组失败分类。

    优先级：locked > advisor > capacity > size_diff > major_tie > major_match > invalid
    """
    codes = {f.get("code", "") for f in findings if f.get("severity") == "error"}
    if "LOCK_VIOLATION" in codes:
        return "locked"
    if "ADVISOR_CONFLICT" in codes:
        return "advisor"
    if "CAPACITY_EXCEEDED" in codes:
        return "capacity"
    if "MAX_SIZE_DIFF_EXCEEDED" in codes:
        return "size_diff"
    if "MAIN_MAJOR_TIE_UNRESOLVED" in codes:
        return "major_tie"
    if codes & {
        "MAIN_MAJOR_MATCH_LT_2",
        "PURE_MAJOR_THIRD_TEACHER_INVALID",
        "MIXED_MAJOR_THIRD_TEACHER_INVALID",
        "MAIN_MAJOR_NOT_ENABLED",
    }:
        return "major_match"
    return "invalid"


def _collect_history_soft_warnings(
    config: CollegeRulesConfig,
    validation: dict[str, Any],
    moved_student_ids: list[str],
) -> list[dict[str, Any]]:
    """提取本次涉及学生在历史组长回避上的软性提示（仅提示，绝不作为拒绝条件）。"""
    warnings: list[dict[str, Any]] = []
    metrics = validation.get("metrics", {})
    if metrics.get("history_status") == "unchecked":
        return warnings
    moved_set = set(moved_student_ids)
    for item in metrics.get("history_repeat_students", []):
        if item.get("student_id") in moved_set:
            warnings.append(
                {
                    "severity": "warning",
                    "code": "HISTORY_CHAIR_REPEAT_SOFT",
                    "student_id": item["student_id"],
                    "group_id": item["group_id"],
                    "message": (
                        f"历史组长提示：{item['student_name']}（{item['student_id']}）调至 {item['group_id']} 后，"
                        f"新组长 {item['chair_name']}（{item['chair_id']}）与其历史答辩组长相同（软性提示，不阻止调整）"
                    ),
                }
            )
    return warnings


def validate_two_group_change(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
    current_assignments: dict[str, str],
    *,
    student_id: str,
    target_group_id: str,
) -> dict[str, Any]:
    """复核将单名学生从当前组调至目标组对两个组及全场硬规则造成的影响。

    严格校验：锁定、导师回避、容量、最大人数差、以及两个组主专业重算（含旧并列指定自动失效检查）后的专业匹配。
    绝不自动重排全场、绝不移动第三人、绝不将历史组长重复当硬限制拒绝。
    """
    sid = str(student_id)
    dst_gid = str(target_group_id)
    stu_by_id = {str(s["id"]): s for s in students}
    grp_by_id = {str(g["id"]): g for g in groups}

    if sid not in stu_by_id or sid not in current_assignments:
        return {
            "ok": False,
            "status_category": "invalid",
            "is_noop": False,
            "affected_groups": [],
            "findings": [
                ValidationFinding(
                    severity="error",
                    code="STUDENT_NOT_FOUND",
                    message=f"学号 {sid} 不存在或当前无分组记录",
                    student_id=sid,
                ).to_dict()
            ],
            "warnings": [],
        }
    if dst_gid not in grp_by_id:
        return {
            "ok": False,
            "status_category": "invalid",
            "is_noop": False,
            "affected_groups": [],
            "findings": [
                ValidationFinding(
                    severity="error",
                    code="UNKNOWN_GROUP_ASSIGNED",
                    message=f"目标答辩组 {dst_gid} 不存在",
                    group_id=dst_gid,
                ).to_dict()
            ],
            "warnings": [],
        }

    src_gid = str(current_assignments[sid])
    if src_gid == dst_gid:
        return {
            "ok": True,
            "status_category": "noop",
            "is_noop": True,
            "affected_groups": [src_gid],
            "findings": [],
            "warnings": [],
            "candidate_assignments": dict(current_assignments),
        }

    # 锁定前置清晰说明（依然通过全场独立校验二次确认）
    new_assignments = dict(current_assignments)
    new_assignments[sid] = dst_gid

    # 校验第三人零改动
    changed_sids = [k for k in new_assignments if new_assignments[k] != current_assignments.get(k)]
    assert changed_sids == [sid], "单人换组严禁改动其他学生"

    before_full = validate_college_assignment(config, groups, students, current_assignments)
    full = validate_college_assignment(config, groups, students, new_assignments)
    affected = {src_gid, dst_gid}
    err_findings = [f for f in full["findings"] if f.get("severity") == "error"]
    relevant_errors = [
        f
        for f in err_findings
        if (
            f.get("group_id") in affected
            or f.get("student_id") == sid
            or f.get("code") == "MAX_SIZE_DIFF_EXCEEDED"
        )
    ]
    # 若存在其他全场硬错误也必须拦截，不能带病通过
    all_blocking = relevant_errors if relevant_errors else err_findings
    ok = len(all_blocking) == 0
    warnings = _collect_history_soft_warnings(config, full, [sid]) if ok else []

    return {
        "ok": ok,
        "status_category": "ok" if ok else _classify_manual_failure(all_blocking),
        "is_noop": False,
        "affected_groups": [src_gid, dst_gid],
        "findings": all_blocking,
        "warnings": warnings,
        "before_source_group": before_full["group_reports"].get(src_gid),
        "before_target_group": before_full["group_reports"].get(dst_gid),
        "source_group_report": full["group_reports"].get(src_gid),
        "target_group_report": full["group_reports"].get(dst_gid),
        "metrics": full["metrics"],
        "candidate_assignments": new_assignments,
    }


def validate_two_student_swap(
    config: CollegeRulesConfig,
    groups: list[dict[str, Any]],
    students: list[dict[str, Any]],
    current_assignments: dict[str, str],
    *,
    student_a_id: str,
    student_b_id: str,
) -> dict[str, Any]:
    """同时生成两名学生互换后的完整候选分配，并调用独立校验器一次性复核全部硬规则。

    严禁通过两次顺序单人移动代替互换（否则两个满员组之间无法正常互换）。
    同组互换或与自己互换返回 noop；锁定、导师回避、专业匹配、人数差等硬冲突精准定位拒绝；
    历史组长重复仅返回软性警告，绝不阻止互换。
    """
    sid_a = str(student_a_id)
    sid_b = str(student_b_id)
    stu_by_id = {str(s["id"]): s for s in students}

    if sid_a not in stu_by_id or sid_a not in current_assignments:
        return {
            "ok": False,
            "status_category": "invalid",
            "is_noop": False,
            "affected_groups": [],
            "findings": [
                ValidationFinding(
                    severity="error",
                    code="STUDENT_NOT_FOUND",
                    message=f"学号 {sid_a} 不存在或当前无分组记录",
                    student_id=sid_a,
                ).to_dict()
            ],
            "warnings": [],
        }
    if sid_b not in stu_by_id or sid_b not in current_assignments:
        return {
            "ok": False,
            "status_category": "invalid",
            "is_noop": False,
            "affected_groups": [],
            "findings": [
                ValidationFinding(
                    severity="error",
                    code="STUDENT_NOT_FOUND",
                    message=f"学号 {sid_b} 不存在或当前无分组记录",
                    student_id=sid_b,
                ).to_dict()
            ],
            "warnings": [],
        }

    gid_a = str(current_assignments[sid_a])
    gid_b = str(current_assignments[sid_b])

    # 与自己互换或同组互换：无变化（noop）
    if sid_a == sid_b or gid_a == gid_b:
        return {
            "ok": True,
            "status_category": "noop",
            "is_noop": True,
            "affected_groups": [gid_a],
            "findings": [],
            "warnings": [],
            "candidate_assignments": dict(current_assignments),
        }

    # 一次性同时互换两人（不经中间超容态，支持两个满员组正常互换！）
    new_assignments = dict(current_assignments)
    new_assignments[sid_a] = gid_b
    new_assignments[sid_b] = gid_a

    # 强断言：除这两名学生外第三人绝对不动
    changed_sids = {k for k in new_assignments if new_assignments[k] != current_assignments.get(k)}
    assert changed_sids == {sid_a, sid_b}, "双人互换严禁改动第三名学生"

    before_full = validate_college_assignment(config, groups, students, current_assignments)
    full = validate_college_assignment(config, groups, students, new_assignments)
    affected = {gid_a, gid_b}
    err_findings = [f for f in full["findings"] if f.get("severity") == "error"]
    relevant_errors = [
        f
        for f in err_findings
        if (
            f.get("group_id") in affected
            or f.get("student_id") in {sid_a, sid_b}
            or f.get("code") == "MAX_SIZE_DIFF_EXCEEDED"
        )
    ]
    all_blocking = relevant_errors if relevant_errors else err_findings
    ok = len(all_blocking) == 0
    warnings = _collect_history_soft_warnings(config, full, [sid_a, sid_b]) if ok else []

    return {
        "ok": ok,
        "status_category": "ok" if ok else _classify_manual_failure(all_blocking),
        "is_noop": False,
        "affected_groups": [gid_a, gid_b],
        "findings": all_blocking,
        "warnings": warnings,
        "before_group_a": before_full["group_reports"].get(gid_a),
        "before_group_b": before_full["group_reports"].get(gid_b),
        "group_a_report": full["group_reports"].get(gid_a),
        "group_b_report": full["group_reports"].get(gid_b),
        "metrics": full["metrics"],
        "candidate_assignments": new_assignments,
    }
