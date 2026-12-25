"""学院业务规则引擎包（ROUND-04B V3）。

提供完全离线、无硬编码专业的动态专业目录、教师分组与学生联合排组、
独立规则校验（含第五轮手工调组复核入口）及版本化 .defense 持久化能力。
"""

from .models import (
    COLLEGE_EXT_SCHEMA_VERSION,
    CONSTRAINT_KINDS,
    TEACHER_STATUSES,
    CollegeRulesConfig,
    GroupExtDef,
    HistoryLinkConfig,
    MajorDef,
    RuleSettings,
    StudentExtDef,
    TeacherConstraint,
    TeacherDef,
    create_default_college_config,
    create_default_majors,
    parse_students_tsv,
    parse_teachers_tsv,
)

__all__ = [
    "COLLEGE_EXT_SCHEMA_VERSION",
    "CONSTRAINT_KINDS",
    "TEACHER_STATUSES",
    "CollegeRulesConfig",
    "GroupExtDef",
    "HistoryLinkConfig",
    "MajorDef",
    "RuleSettings",
    "StudentExtDef",
    "TeacherConstraint",
    "TeacherDef",
    "create_default_college_config",
    "create_default_majors",
    "parse_students_tsv",
    "parse_teachers_tsv",
]
