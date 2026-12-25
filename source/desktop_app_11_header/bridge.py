"""第五轮（ROUND-05）桌面应用统一业务桥接控制器。

核心职责：
1. 修复 ROUND-04B 遗留的两个保存边界缺陷及全部相关写回入口：
   - 含非空 result 的快照保存前，强制校验“当前状态指纹已通过最新独立规则审查”并在写盘边界二次实检，
     绝不允许不合规或过期结果以 status=ok 落盘；失败时磁盘与历史零改动，保留内存未保存编辑；
   - 旧版只读兼容项目（is_legacy=True）在控制器与写盘边界强制禁止原地 save_revision / restore_revision，
     仅允许显式另存为新学院项目，原件字节与版本数一字不动；
   - restore_revision 新增未保存编辑门禁（force=False 时拒绝静默覆盖内存未保存修改）；
2. 完整实现第五轮手动调组 P0 & P1 核心业务：
   - 单人移动（validate_two_group_change）与双人同时互换（validate_two_student_swap，支持满组互换，
     严禁顺序做两次单人移动，严禁移动第三人）；
   - 学生锁定与明确解锁（按一次操作进入撤销栈，锁定学生不可移动或被选作互换对象）；
   - 50 步撤销 / 重做栈（完整恢复快照、学院配置与校验状态，精确对照已保存基线指纹还原 dirty；
     保存成功/换项目/重开/恢复历史/重排基线时清空，取消或保存失败不清空）；
   - 一次性预览令牌（绑定 session_token + project_id + base_rev + 完整状态指纹，同一输入上先后准备
     两次不同换组时旧预览自动失效，同一预览重复点击只生效一次）；
   - 相对 previous 重算 result.moved，并分别统计单次变动、相对最近保存版净变化与相对 previous 变动；
   - 可移入目标组与可互换学生真实预检筛选（支持按目标组、学号、姓名、组号搜索）。
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any
import uuid

from .baseline import activate_patched_baseline, verify_baseline_active

activate_patched_baseline()

from audit.checker import EXIT_PASS as AUDIT_EXIT_PASS, audit as std_audit  # noqa: E402
from desktop_core import (  # noqa: E402
    ErrorCode,
    ServiceError,
)
from project_history import report as format_history_diff_report  # noqa: E402
from project_store import backup_project, list_history  # noqa: E402
from project_store.errors import (  # noqa: E402
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    ProjectNotFoundError,
    ProjectStoreError,
    RevisionNotFoundError,
    SessionMismatchError,
    UnsupportedDatabaseError,
    VersionConflictError,
)

from .college_rules.fixtures import (  # noqa: E402
    build_scenario_519_15_groups,
    build_scenario_58_3_mixed,
)
from .college_rules.models import (  # noqa: E402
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
    parse_students_tsv,
    parse_teachers_tsv,
)
from .college_rules.solver import (  # noqa: E402
    solve_college_joint,
    solve_teacher_groups,
)
from .college_rules.storage import (  # noqa: E402
    CollegeRuleViolationError,
    InvalidHistoryRestoreError,
    LegacyProjectReadOnlyError,
    MissingCollegeConfigError,
    create_college_project,
    create_next_cohort_college_project,
    export_college_excel,
    extract_history_chairs_from_project,
    read_college_revision,
    restore_college_revision,
    save_college_revision,
    verify_college_project,
)
from .college_rules.validator import (  # noqa: E402
    analyze_teacher_constraints,
    inspect_major_disable_impact,
    validate_college_assignment,
    validate_major_catalog,
    validate_max_size_diff_setting,
    validate_teacher_groups,
    validate_two_group_change,
    validate_two_student_swap,
)

from .runtime_env import get_demo_defense_path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_DEMO_DEFENSE = get_demo_defense_path("demo-519.defense")
MANUAL_12_COLLEGE_DEFENSE = get_demo_defense_path("manual-12-college.defense")
MAX_UNDO_STEPS = 50


def _ok(data: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True}
    if data:
        out.update(data)
    return out


def _err(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": code,
        "message": message,
        "details": details or {},
    }


def _compute_input_fingerprint(
    snapshot: dict[str, Any] | None,
    college_cfg: CollegeRulesConfig | None,
) -> str:
    """仅覆盖输入与规则配置的指纹（用于检测后台求解试算是否过期）。"""
    payload = {
        "snapshot_input": snapshot.get("input") if snapshot else None,
        "college_cfg": college_cfg.to_dict() if college_cfg else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _compute_state_fingerprint(
    snapshot: dict[str, Any] | None,
    college_cfg: CollegeRulesConfig | None,
) -> str:
    """覆盖 input + result（含 assignments/moved）+ college_cfg 的完整状态指纹。

    用于：
    1. 精确绑定独立审查凭证（改规则、改名单或改分配均立即失效）；
    2. 精确绑定手动换组/互换预览（即使同一输入上先后换组两次也能拦截旧预览）；
    3. 与最近保存基线指纹比对，撤销回原状或移走再移回时精确还原 dirty=False。
    """
    payload = {
        "meta": snapshot.get("meta") if snapshot else None,
        "input": snapshot.get("input") if snapshot else None,
        "result": snapshot.get("result") if snapshot else None,
        "college_cfg": college_cfg.to_dict() if college_cfg else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _recompute_moved_from_previous(
    snapshot: dict[str, Any],
    assignments: dict[str, str],
) -> list[str]:
    """按 input.previous 中已有学号与最终分配的差异重新计算 result.moved；无 previous 时为空列表。"""
    prev = snapshot.get("input", {}).get("previous")
    if not isinstance(prev, dict) or not prev:
        return []
    return sorted(
        str(sid) for sid, prev_gid in prev.items() if str(assignments.get(str(sid), "")) != str(prev_gid)
    )


def _map_store_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, LegacyProjectReadOnlyError):
        return "LEGACY_READ_ONLY", str(exc)
    if isinstance(exc, MissingCollegeConfigError):
        return "MISSING_COLLEGE_CONFIG", str(exc)
    if isinstance(exc, InvalidHistoryRestoreError):
        return "INVALID_HISTORY_RESTORE", str(exc)
    if isinstance(exc, CollegeRuleViolationError):
        return "RULE_VIOLATION", str(exc)
    if isinstance(exc, VersionConflictError):
        return "VERSION_CONFLICT", str(exc)
    if isinstance(exc, PathExistsError):
        return "PATH_EXISTS", str(exc)
    if isinstance(exc, ProjectNotFoundError):
        return "PROJECT_NOT_FOUND", str(exc)
    if isinstance(exc, RevisionNotFoundError):
        return "REVISION_NOT_FOUND", str(exc)
    if isinstance(exc, SessionMismatchError):
        return "SESSION_MISMATCH", str(exc)
    if isinstance(exc, UnsupportedDatabaseError):
        return "UNSUPPORTED_DATABASE", str(exc)
    if isinstance(exc, CorruptedDatabaseError):
        return "CORRUPTED_DATABASE", str(exc)
    if isinstance(exc, InvalidFormatError):
        return "INVALID_INPUT", str(exc)
    if isinstance(exc, ServiceError):
        return exc.code.value, exc.message
    if isinstance(exc, ProjectStoreError):
        return "STORAGE_ERROR", str(exc)
    return "INTERNAL_ERROR", str(exc)


@dataclass
class _HistoryEntry:
    snapshot: dict[str, Any]
    college_cfg: CollegeRulesConfig | None
    audit_passed: bool
    audit_fingerprint: str
    last_validation: dict[str, Any] | None
    label: str


@dataclass
class _ManualPreviewRecord:
    preview_id: str
    op_type: str  # "move" | "swap"
    session_token: str
    project_id: str | None
    base_rev: int | None
    state_fingerprint: str
    candidate_snapshot: dict[str, Any]
    candidate_cfg: CollegeRulesConfig
    candidate_validation: dict[str, Any]
    summary: dict[str, Any]
    label: str
    consumed: bool = False


class Round5DesktopController:
    """ROUND-05 桌面应用统一业务控制器（线程安全，供 pywebview API 与全部自动化测试共用）。"""

    def __init__(self, *, dialog_provider: Any = None) -> None:
        self._baseline_info = verify_baseline_active()
        self._dialog_provider = dialog_provider
        self._lock = threading.RLock()
        self._write_in_progress = False
        self._temp_dirs: list[Path] = []

        # 工作区核心会话状态
        self._is_open: bool = False
        self._is_draft: bool = True
        self._is_legacy: bool = False
        self._session_token: str = ""
        self._transition_epoch: int = 0
        self._project_path: Path | None = None
        self._project_id: str | None = None
        self._base_rev: int | None = None
        self._dirty: bool = False

        # 最近保存（或刚打开）基线快照与指纹（用于 dirty 精确归零和净变化统计）
        self._saved_baseline_fp: str = ""
        self._saved_baseline_assignments: dict[str, str] = {}

        # 当前内存快照与学院规则配置
        self._snapshot: dict[str, Any] | None = None
        self._college_cfg: CollegeRulesConfig | None = None

        # 独立校验凭证（绑定完整 state_fingerprint，任何规则/名单/分配改动即失效）
        self._audit_passed: bool = False
        self._audit_fingerprint: str = ""
        self._last_validation: dict[str, Any] | None = None

        # 50 步撤销 / 重做栈
        self._undo_stack: list[_HistoryEntry] = []
        self._redo_stack: list[_HistoryEntry] = []

        # 待确认手动调组预览映射（按 preview_id 索引，串行消费防重入与防过期）
        self._manual_previews: dict[str, _ManualPreviewRecord] = {}

        # 后台自动求解试算状态
        self._trial_lock = threading.Lock()
        self._trial_state: dict[str, Any] = {
            "status": "idle",
            "kind": "",
            "trial_id": None,
            "session_token": "",
            "input_fingerprint": "",
            "payload": None,
            "summary": None,
            "issues": [],
            "suggestions": [],
            "message": "",
        }

    def set_dialog_provider(self, provider: Any) -> None:
        self._dialog_provider = provider

    def cleanup(self) -> None:
        self._invalidate_trial()
        self._clear_manual_previews()
        for d in list(self._temp_dirs):
            try:
                shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
        self._temp_dirs.clear()

    def _invalidate_trial(self) -> None:
        with self._trial_lock:
            old_ev = self._trial_state.get("cancel_event")
            if old_ev is not None:
                try:
                    old_ev.set()
                except Exception:
                    pass
            self._trial_state = {
                "status": "idle",
                "kind": "",
                "trial_id": None,
                "session_token": "",
                "input_fingerprint": "",
                "cancel_event": None,
                "payload": None,
                "summary": None,
                "issues": [],
                "suggestions": [],
                "solver_status": "",
                "reason": "",
                "message": "",
            }

    def _clear_manual_previews(self) -> None:
        self._manual_previews.clear()

    def _clear_undo_redo(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()

    def _sync_dirty_flag(self) -> None:
        """与最近保存基线指纹精确比对，连续撤销回原状或移走再移回时自动归零 dirty。"""
        if not self._is_open or self._snapshot is None:
            self._dirty = False
            return
        if self._is_draft:
            self._dirty = True
            return
        cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
        self._dirty = cur_fp != self._saved_baseline_fp

    def _invalidate_audit_and_previews(self, *, clear_result: bool = False, clear_undo: bool = False) -> None:
        """规则或名单发生变更后，自动使过期的审查凭证、后台试算和手动预览全部失效。"""
        self._audit_passed = False
        self._audit_fingerprint = ""
        self._last_validation = None
        if clear_result and self._snapshot is not None:
            self._snapshot["result"] = None
            if self._college_cfg is not None:
                self._college_cfg.last_solve_meta = None
        if clear_undo:
            self._clear_undo_redo()
        self._clear_manual_previews()
        self._invalidate_trial()
        self._sync_dirty_flag()

    def _ensure_open_college(self) -> tuple[dict[str, Any], CollegeRulesConfig]:
        if not self._is_open or self._snapshot is None:
            raise ServiceError(ErrorCode.NO_OPEN_PROJECT, "当前没有打开的项目")
        if self._is_legacy or self._college_cfg is None:
            raise ServiceError(
                ErrorCode.INVALID_INPUT,
                "当前项目为旧版只读兼容模式（不含专业与学院规则），请先另存为新学院项目后再操作",
            )
        return self._snapshot, self._college_cfg

    def _check_not_writing(self) -> None:
        if self._write_in_progress:
            raise ServiceError(
                ErrorCode.CONCURRENT_OPERATION,
                "当前正在写入项目文件，请稍候完成后再操作",
            )

    def _check_dirty_guard(self, force: bool) -> None:
        if self._is_open and self._dirty and not force:
            raise ServiceError(
                ErrorCode.UNSAVED_CHANGES,
                "当前项目有未保存修改，请先保存或确认放弃后再继续",
            )

    def _push_undo_snapshot(self, label: str) -> None:
        assert self._snapshot is not None
        entry = _HistoryEntry(
            snapshot=deepcopy(self._snapshot),
            college_cfg=deepcopy(self._college_cfg),
            audit_passed=self._audit_passed,
            audit_fingerprint=self._audit_fingerprint,
            last_validation=deepcopy(self._last_validation),
            label=label,
        )
        self._undo_stack.append(entry)
        if len(self._undo_stack) > MAX_UNDO_STEPS:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _evaluate_loaded_official_result(self) -> None:
        """打开带有正式 result 的学院项目时，自动以只读方式做一次独立硬规则复核。

        若第 1 版（如 manual-12-college.defense）自带合法且通过校验的正式结果，
        则自动建立初始校验凭证使其可直接进入手动调组；若存在硬冲突则不通过，禁止直接手动调组。
        """
        self._audit_passed = False
        self._audit_fingerprint = ""
        self._last_validation = None
        if self._is_legacy or self._snapshot is None or self._college_cfg is None:
            return
        res = self._snapshot.get("result")
        if not isinstance(res, dict) or not isinstance(res.get("assignments"), dict):
            return
        val = validate_college_assignment(
            self._college_cfg,
            self._snapshot["input"]["groups"],
            self._snapshot["input"]["students"],
            res["assignments"],
        )
        self._last_validation = val
        if val["ok"]:
            std_rep = std_audit(self._snapshot["input"], res, require_optimal=False)
            if std_rep.exit_code == AUDIT_EXIT_PASS:
                self._audit_passed = True
                self._audit_fingerprint = _compute_state_fingerprint(
                    self._snapshot, self._college_cfg
                )

    def _check_manual_adjust_ready(self) -> tuple[bool, str]:
        """检查当前工作区是否满足“可进行手动调组”的全部前提。"""
        if not self._is_open or self._snapshot is None:
            return False, "当前没有打开的项目"
        if self._is_legacy or self._college_cfg is None:
            return False, "旧版只读兼容项目不支持直接手动调组，请先另存为新学院项目"
        res = self._snapshot.get("result")
        if not isinstance(res, dict) or not isinstance(res.get("assignments"), dict):
            if self._snapshot["input"].get("previous"):
                return False, "当前仅存在待复核的旧安排（previous），请先执行自动排组并通过独立检查后再手动调组"
            return False, "当前尚未形成正式排组结果，请先自动排组并通过独立检查后再手动调组"
        cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
        if not self._audit_passed or self._audit_fingerprint != cur_fp:
            return False, "当前排组尚未通过独立规则检查（或规则/名单已变更），请先执行独立检查后再手动调组"
        return True, ""

    # ------------------------------------------------------------------
    # 一、打开、新建、演示加载与另存为新学院项目
    # ------------------------------------------------------------------

    def open_demo_manual12(self, *, force: bool = False) -> dict[str, Any]:
        """复制批准的虚构演示 manual-12-college.defense 到独立临时目录并打开（永不改原件）。"""
        with self._lock:
            self._check_not_writing()
            src_file = get_demo_defense_path("manual-12-college.defense")
            if not src_file.exists():
                return _err("PROJECT_NOT_FOUND", "未找到内置虚构演示样例（manual-12-college.defense），请检查安装包完整性")
            tmp_dir = Path(tempfile.mkdtemp(prefix="defense_r10_manual12_"))
            self._temp_dirs.append(tmp_dir)
            dst = tmp_dir / "manual-12-college-copy.defense"
            shutil.copyfile(src_file, dst)
            return self.open_project_path(dst, force=True)

    def open_demo_college(self, scenario: str = "519", *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            self._check_not_writing()
            tmp_dir = Path(tempfile.mkdtemp(prefix="defense_r5_demo_"))
            self._temp_dirs.append(tmp_dir)
            if scenario == "58":
                snap, cfg = build_scenario_58_3_mixed()
                dst = tmp_dir / "模拟58人3组混合专业.defense"
            else:
                snap, cfg = build_scenario_519_15_groups(
                    with_history=True, with_demo_constraints=True
                )
                dst = tmp_dir / "模拟519人15组学院规则.defense"
            create_college_project(dst, snap, cfg, note="虚构模拟演示初始版本")
            return self.open_project_path(dst, force=True)

    def open_demo_legacy_copy(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            self._check_not_writing()
            src_file = get_demo_defense_path("demo-519.defense")
            if not src_file.exists():
                return _err("PROJECT_NOT_FOUND", "未找到内置旧版虚构演示文件（demo-519.defense），请检查安装包完整性")
            tmp_dir = Path(tempfile.mkdtemp(prefix="defense_r10_legacy_"))
            self._temp_dirs.append(tmp_dir)
            dst = tmp_dir / "demo-519-copy.defense"
            shutil.copyfile(src_file, dst)
            return self.open_project_path(dst, force=True)

    def open_project_dialog(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
        if self._dialog_provider is None:
            return _err("NO_DIALOG", "当前环境未接入系统文件选择器")
        picked = self._dialog_provider.choose_open_defense()
        if not picked:
            return _ok({"cancelled": True})
        return self.open_project_path(picked, force=force)

    def open_project_path(
        self,
        project_path: str | Path,
        *,
        rev: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            path = Path(project_path)
            try:
                loaded = read_college_revision(path, rev=rev)
            except Exception as exc:
                code, msg = _map_store_error(exc)
                return _err(code, msg)

            self._transition_epoch += 1
            self._is_open = True
            self._is_draft = False
            self._is_legacy = bool(loaded["is_legacy"])
            self._session_token = str(uuid.uuid4())
            self._project_path = path
            self._project_id = str(loaded["project_id"])
            self._base_rev = int(loaded["rev"])
            self._snapshot = deepcopy(loaded["snapshot"])
            self._college_cfg = deepcopy(loaded["college_config"])
            self._clear_undo_redo()
            self._clear_manual_previews()
            self._invalidate_trial()

            self._saved_baseline_fp = _compute_state_fingerprint(
                self._snapshot, self._college_cfg
            )
            res = self._snapshot.get("result")
            self._saved_baseline_assignments = (
                {str(k): str(v) for k, v in res["assignments"].items()}
                if isinstance(res, dict) and isinstance(res.get("assignments"), dict)
                else {}
            )
            self._dirty = False
            self._evaluate_loaded_official_result()
            payload: dict[str, Any] = {"state": self.build_view_state()}
            if self._is_legacy:
                payload["notice"] = "已以旧版只读兼容模式打开项目，原件不可原地保存；如需编辑请点击右上角“另存为学院项目”。"
            return _ok(payload)

    def save_as_college_project(
        self,
        *,
        output_path: str | Path | None = None,
        title: str | None = None,
        note: str = "由旧版项目另存为学院规则草稿（待补录专业与教师资格）",
    ) -> dict[str, Any]:
        """将旧版只读项目明确另存为全新 .defense 学院规则项目（绝不修改旧原件，结果置空等待补录校验）。"""
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            snap_copy = deepcopy(self._snapshot)
            orig_path = self._project_path

        out_p = Path(output_path) if output_path is not None else None
        if out_p is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定新项目保存路径")
            picked = self._dialog_provider.choose_save_defense(
                f"{(title or snap_copy['meta']['title']).strip()}-学院规则版.defense"
            )
            if not picked:
                return _ok({"cancelled": True})
            out_p = Path(picked)

        if orig_path is not None and out_p.resolve() == orig_path.resolve():
            return _err("PATH_EXISTS", "禁止覆盖旧版原件，请选择新的保存路径")

        # 另存为学院规则项目时，不伪造专业和组长，保留基础组别与学生框架，result 置空等待补录与重排
        new_snap = {
            "schema": 1,
            "meta": {
                "title": (title or snap_copy["meta"]["title"]).strip(),
                "cohort": int(snap_copy["meta"]["cohort"]),
                "stage": str(snap_copy["meta"]["stage"]),
                "round": int(snap_copy["meta"]["round"]),
            },
            "input": deepcopy(snap_copy["input"]),
            "result": None,
        }
        new_cfg = create_default_college_config(
            group_ids=[str(g["id"]) for g in new_snap["input"]["groups"]]
        )
        with self._lock:
            self._write_in_progress = True
        try:
            create_college_project(out_p, new_snap, new_cfg, note=note)
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        finally:
            with self._lock:
                self._write_in_progress = False

        return self.open_project_path(out_p, force=True)

    def create_blank_college_project(
        self,
        *,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        groups: list[dict[str, Any]],
        max_size_diff: int = 1,
        force: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            if not title.strip():
                return _err("INVALID_INPUT", "项目名称不能为空")
            if not groups:
                return _err("INVALID_INPUT", "请至少配置 1 个答辩组")
            md_val, md_err = validate_max_size_diff_setting(max_size_diff)
            if md_err is not None:
                return _err("INVALID_INPUT", md_err.message)

            clean_groups: list[dict[str, Any]] = []
            for idx, g in enumerate(groups):
                gid = str(g.get("id", "")).strip() or f"G{idx + 1:02d}"
                room = str(g.get("room", "")).strip() or f"R{idx + 1:02d}"
                cap = int(g.get("capacity", 35))
                teachers = [str(t).strip() for t in g.get("teachers", []) if str(t).strip()]
                if not teachers:
                    teachers = [f"待编{idx + 1:02d}A", f"待编{idx + 1:02d}B", f"待编{idx + 1:02d}C"]
                clean_groups.append(
                    {"id": gid, "room": room, "teachers": teachers, "capacity": cap}
                )

            snap = {
                "schema": 1,
                "meta": {
                    "title": title.strip(),
                    "cohort": int(cohort),
                    "stage": stage,
                    "round": int(round_num),
                },
                "input": {"groups": clean_groups, "students": []},
                "result": None,
            }
            cfg = create_default_college_config(
                group_ids=[g["id"] for g in clean_groups],
                max_size_diff=md_val if md_val is not None else 1,
            )

            self._transition_epoch += 1
            self._is_open = True
            self._is_draft = True
            self._is_legacy = False
            self._session_token = str(uuid.uuid4())
            self._project_path = None
            self._project_id = None
            self._base_rev = None
            self._snapshot = snap
            self._college_cfg = cfg
            self._saved_baseline_fp = ""
            self._saved_baseline_assignments = {}
            self._dirty = True
            self._audit_passed = False
            self._audit_fingerprint = ""
            self._last_validation = None
            self._clear_undo_redo()
            self._clear_manual_previews()
            self._invalidate_trial()
            return _ok({"state": self.build_view_state()})

    def pick_template_source_dialog(self) -> dict[str, Any]:
        if self._dialog_provider is None:
            return _err("NO_DIALOG", "当前环境未接入系统文件选择器")
        picked = self._dialog_provider.choose_open_defense()
        if not picked:
            return _ok({"cancelled": True})
        return self.inspect_project_source(picked)

    def inspect_project_source(self, source_path: str | Path) -> dict[str, Any]:
        path = Path(source_path)
        try:
            hist = list_history(path)
            latest = read_college_revision(path, rev=None)
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        meta = latest["snapshot"]["meta"]
        return _ok(
            {
                "source_path": str(path),
                "filename": path.name,
                "title": meta["title"],
                "cohort": meta["cohort"],
                "stage": meta["stage"],
                "round": meta["round"],
                "is_legacy": latest["is_legacy"],
                "revisions": hist,
                "latest_rev": latest["rev"],
            }
        )

    def create_project_from_template(
        self,
        *,
        source_path: str | Path,
        source_rev: int | None,
        output_path: str | Path | None,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        force: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

        out_p = output_path
        if out_p is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定新项目保存路径")
            out_p = self._dialog_provider.choose_save_defense(
                f"{title.strip() or '新答辩项目'}.defense"
            )
            if not out_p:
                return _ok({"cancelled": True})

        with self._lock:
            self._write_in_progress = True
        try:
            create_next_cohort_college_project(
                source_path=source_path,
                source_rev=source_rev,
                output_path=out_p,
                title=title.strip(),
                cohort=int(cohort),
                stage=stage,
                round_num=int(round_num),
            )
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        finally:
            with self._lock:
                self._write_in_progress = False

        return self.open_project_path(out_p, force=True)

    # ------------------------------------------------------------------
    # 二、第五轮核心：手动单人换组、双人同时互换、锁定解锁、撤销重做、筛选
    # ------------------------------------------------------------------

    def preview_manual_move(
        self,
        student_id: str,
        target_group_id: str,
        *,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """预检单名学生移至目标组（深拷贝隔离演算，绝不修改当前内存）。"""
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            ready, reason = self._check_manual_adjust_ready()
            if not ready:
                return _err("MANUAL_NOT_READY", reason)

            cur_fp = _compute_state_fingerprint(snap, cfg)
            if expected_fingerprint and expected_fingerprint != cur_fp:
                return _err("STALE_PREVIEW", "页面数据已变化，请刷新后再选择目标组")

            sid = str(student_id)
            dst_gid = str(target_group_id)
            cur_assigns = {str(k): str(v) for k, v in snap["result"]["assignments"].items()}

            report = validate_two_group_change(
                cfg,
                snap["input"]["groups"],
                snap["input"]["students"],
                cur_assigns,
                student_id=sid,
                target_group_id=dst_gid,
            )
            status_cat = report["status_category"]

            if report.get("is_noop"):
                return _ok(
                    {
                        "preview": {
                            "status": "noop",
                            "op_type": "move",
                            "preview_id": None,
                            "student_id": sid,
                            "target_group_id": dst_gid,
                            "message": "学生已在该组，未发生变动。",
                            "findings": [],
                            "warnings": [],
                        }
                    }
                )

            if not report["ok"]:
                first_msg = (
                    report["findings"][0]["message"]
                    if report.get("findings")
                    else "无法移动到目标组"
                )
                return _ok(
                    {
                        "preview": {
                            "status": status_cat,
                            "op_type": "move",
                            "preview_id": None,
                            "student_id": sid,
                            "target_group_id": dst_gid,
                            "message": first_msg,
                            "findings": report["findings"],
                            "warnings": [],
                        }
                    }
                )

            # 构造隔离候选快照与标准 audit 二次复核（require_optimal=False）
            cand_assigns = dict(report["candidate_assignments"])
            cand_snap = deepcopy(snap)
            cand_cfg = deepcopy(cfg)
            cand_moved = _recompute_moved_from_previous(cand_snap, cand_assigns)
            cand_snap["result"] = {
                "status": "ok",
                "assignments": cand_assigns,
                "moved": cand_moved,
                "issues": [],
            }
            # 若目标组或源组原有 preferred_main_major_id 已不在新的主专业并列集合中，保持校验自然逻辑不伪造
            std_rep = std_audit(cand_snap["input"], cand_snap["result"], require_optimal=False)
            if std_rep.exit_code != AUDIT_EXIT_PASS:
                errs = [f.message for f in std_rep.errors()]
                return _ok(
                    {
                        "preview": {
                            "status": "invalid",
                            "op_type": "move",
                            "preview_id": None,
                            "student_id": sid,
                            "target_group_id": dst_gid,
                            "message": errs[0] if errs else "独立审计复核未通过",
                            "findings": [{"severity": "error", "code": "STD_AUDIT_FAIL", "message": m} for m in errs],
                            "warnings": [],
                        }
                    }
                )

            full_val = validate_college_assignment(
                cand_cfg,
                cand_snap["input"]["groups"],
                cand_snap["input"]["students"],
                cand_assigns,
            )
            if not full_val["ok"]:
                errs = [f for f in full_val["findings"] if f.get("severity") == "error"]
                return _ok(
                    {
                        "preview": {
                            "status": report["status_category"],
                            "op_type": "move",
                            "preview_id": None,
                            "student_id": sid,
                            "target_group_id": dst_gid,
                            "message": errs[0]["message"] if errs else "独立学院规则校验未通过",
                            "findings": errs,
                            "warnings": [],
                        }
                    }
                )

            stu = next(s for s in snap["input"]["students"] if str(s["id"]) == sid)
            src_gid = cur_assigns[sid]
            net_from_saved = sum(
                1
                for k, v in cand_assigns.items()
                if self._saved_baseline_assignments.get(k) != v
            )
            before_src = report["before_source_group"]
            before_dst = report["before_target_group"]
            after_src = report["source_group_report"]
            after_dst = report["target_group_report"]

            summary = {
                "status": "ok",
                "op_type": "move",
                "affected_student_count": 1,
                "changes": [
                    {
                        "student_id": sid,
                        "student_name": str(stu["name"]),
                        "from_group": src_gid,
                        "to_group": dst_gid,
                    }
                ],
                "group_deltas": [
                    {
                        "group_id": src_gid,
                        "room": after_src["room"],
                        "before_count": before_src["count"],
                        "after_count": after_src["count"],
                        "capacity": after_src["capacity"],
                        "before_main_major": before_src["major_match"]["main_major_name"],
                        "after_main_major": after_src["major_match"]["main_major_name"],
                    },
                    {
                        "group_id": dst_gid,
                        "room": after_dst["room"],
                        "before_count": before_dst["count"],
                        "after_count": after_dst["count"],
                        "capacity": after_dst["capacity"],
                        "before_main_major": before_dst["major_match"]["main_major_name"],
                        "after_main_major": after_dst["major_match"]["main_major_name"],
                    },
                ],
                "net_changed_from_saved": net_from_saved,
                "moved_from_previous_count": len(cand_moved),
                "has_previous": bool(snap["input"].get("previous")),
                "metrics": full_val["metrics"],
                "warnings": report["warnings"],
                "findings": [],
            }

            preview_id = str(uuid.uuid4())
            rec = _ManualPreviewRecord(
                preview_id=preview_id,
                op_type="move",
                session_token=self._session_token,
                project_id=self._project_id,
                base_rev=self._base_rev,
                state_fingerprint=cur_fp,
                candidate_snapshot=cand_snap,
                candidate_cfg=cand_cfg,
                candidate_validation=full_val,
                summary=summary,
                label=f"换组：{stu['name']}（{sid}）{src_gid}→{dst_gid}",
            )
            self._manual_previews[preview_id] = rec
            summary_out = dict(summary)
            summary_out["preview_id"] = preview_id
            return _ok({"preview": summary_out})

    def preview_manual_swap(
        self,
        student_a_id: str,
        student_b_id: str,
        *,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """预检两名学生同时互换组别（单次完整候选校验，支持满员组互换，绝不拆成两次移动）。"""
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            ready, reason = self._check_manual_adjust_ready()
            if not ready:
                return _err("MANUAL_NOT_READY", reason)

            cur_fp = _compute_state_fingerprint(snap, cfg)
            if expected_fingerprint and expected_fingerprint != cur_fp:
                return _err("STALE_PREVIEW", "页面数据已变化，请刷新后再选择互换对象")

            sid_a = str(student_a_id)
            sid_b = str(student_b_id)
            cur_assigns = {str(k): str(v) for k, v in snap["result"]["assignments"].items()}

            report = validate_two_student_swap(
                cfg,
                snap["input"]["groups"],
                snap["input"]["students"],
                cur_assigns,
                student_a_id=sid_a,
                student_b_id=sid_b,
            )
            status_cat = report["status_category"]

            if report.get("is_noop"):
                return _ok(
                    {
                        "preview": {
                            "status": "noop",
                            "op_type": "swap",
                            "preview_id": None,
                            "student_a_id": sid_a,
                            "student_b_id": sid_b,
                            "message": "两位学生在同一组或为同一人，未发生变动。",
                            "findings": [],
                            "warnings": [],
                        }
                    }
                )

            if not report["ok"]:
                first_msg = (
                    report["findings"][0]["message"]
                    if report.get("findings")
                    else "无法互换这两名学生"
                )
                return _ok(
                    {
                        "preview": {
                            "status": status_cat,
                            "op_type": "swap",
                            "preview_id": None,
                            "student_a_id": sid_a,
                            "student_b_id": sid_b,
                            "message": first_msg,
                            "findings": report["findings"],
                            "warnings": [],
                        }
                    }
                )

            cand_assigns = dict(report["candidate_assignments"])
            cand_snap = deepcopy(snap)
            cand_cfg = deepcopy(cfg)
            cand_moved = _recompute_moved_from_previous(cand_snap, cand_assigns)
            cand_snap["result"] = {
                "status": "ok",
                "assignments": cand_assigns,
                "moved": cand_moved,
                "issues": [],
            }
            std_rep = std_audit(cand_snap["input"], cand_snap["result"], require_optimal=False)
            if std_rep.exit_code != AUDIT_EXIT_PASS:
                errs = [f.message for f in std_rep.errors()]
                return _ok(
                    {
                        "preview": {
                            "status": "invalid",
                            "op_type": "swap",
                            "preview_id": None,
                            "student_a_id": sid_a,
                            "student_b_id": sid_b,
                            "message": errs[0] if errs else "独立审计复核未通过",
                            "findings": [{"severity": "error", "code": "STD_AUDIT_FAIL", "message": m} for m in errs],
                            "warnings": [],
                        }
                    }
                )

            full_val = validate_college_assignment(
                cand_cfg,
                cand_snap["input"]["groups"],
                cand_snap["input"]["students"],
                cand_assigns,
            )
            if not full_val["ok"]:
                errs = [f for f in full_val["findings"] if f.get("severity") == "error"]
                return _ok(
                    {
                        "preview": {
                            "status": status_cat,
                            "op_type": "swap",
                            "preview_id": None,
                            "student_a_id": sid_a,
                            "student_b_id": sid_b,
                            "message": errs[0]["message"] if errs else "独立学院规则校验未通过",
                            "findings": errs,
                            "warnings": [],
                        }
                    }
                )

            stu_by_id = {str(s["id"]): s for s in snap["input"]["students"]}
            stu_a = stu_by_id[sid_a]
            stu_b = stu_by_id[sid_b]
            gid_a = cur_assigns[sid_a]
            gid_b = cur_assigns[sid_b]
            net_from_saved = sum(
                1
                for k, v in cand_assigns.items()
                if self._saved_baseline_assignments.get(k) != v
            )
            before_a = report["before_group_a"]
            before_b = report["before_group_b"]
            after_a = report["group_a_report"]
            after_b = report["group_b_report"]

            summary = {
                "status": "ok",
                "op_type": "swap",
                "affected_student_count": 2,
                "changes": [
                    {
                        "student_id": sid_a,
                        "student_name": str(stu_a["name"]),
                        "from_group": gid_a,
                        "to_group": gid_b,
                    },
                    {
                        "student_id": sid_b,
                        "student_name": str(stu_b["name"]),
                        "from_group": gid_b,
                        "to_group": gid_a,
                    },
                ],
                "group_deltas": [
                    {
                        "group_id": gid_a,
                        "room": after_a["room"],
                        "before_count": before_a["count"],
                        "after_count": after_a["count"],
                        "capacity": after_a["capacity"],
                        "before_main_major": before_a["major_match"]["main_major_name"],
                        "after_main_major": after_a["major_match"]["main_major_name"],
                    },
                    {
                        "group_id": gid_b,
                        "room": after_b["room"],
                        "before_count": before_b["count"],
                        "after_count": after_b["count"],
                        "capacity": after_b["capacity"],
                        "before_main_major": before_b["major_match"]["main_major_name"],
                        "after_main_major": after_b["major_match"]["main_major_name"],
                    },
                ],
                "net_changed_from_saved": net_from_saved,
                "moved_from_previous_count": len(cand_moved),
                "has_previous": bool(snap["input"].get("previous")),
                "metrics": full_val["metrics"],
                "warnings": report["warnings"],
                "findings": [],
            }

            preview_id = str(uuid.uuid4())
            rec = _ManualPreviewRecord(
                preview_id=preview_id,
                op_type="swap",
                session_token=self._session_token,
                project_id=self._project_id,
                base_rev=self._base_rev,
                state_fingerprint=cur_fp,
                candidate_snapshot=cand_snap,
                candidate_cfg=cand_cfg,
                candidate_validation=full_val,
                summary=summary,
                label=f"互换：{stu_a['name']}（{sid_a}）↔{stu_b['name']}（{sid_b}）",
            )
            self._manual_previews[preview_id] = rec
            summary_out = dict(summary)
            summary_out["preview_id"] = preview_id
            return _ok({"preview": summary_out})

    def confirm_manual_preview(self, preview_id: str) -> dict[str, Any]:
        """在串行锁内确认应用一次性手动调组预览（仅写入当前内存，不落盘，不重复生效）。"""
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            rec = self._manual_previews.get(str(preview_id))
            if rec is None or rec.consumed:
                return _err("STALE_PREVIEW", "该调组预览已失效或已应用，请重新发起预览")

            cur_fp = _compute_state_fingerprint(snap, cfg)
            if (
                rec.session_token != self._session_token
                or rec.project_id != self._project_id
                or rec.base_rev != self._base_rev
                or rec.state_fingerprint != cur_fp
            ):
                self._manual_previews.pop(str(preview_id), None)
                return _err("STALE_PREVIEW", "当前项目或分组状态已发生变化，旧预览已自动失效，请重新预览")

            # 消费前再次用独立校验器在串行区核验硬规则（绝不信任过期状态）
            cand_snap = deepcopy(rec.candidate_snapshot)
            cand_cfg = deepcopy(rec.candidate_cfg)
            cand_val = validate_college_assignment(
                cand_cfg,
                cand_snap["input"]["groups"],
                cand_snap["input"]["students"],
                cand_snap["result"]["assignments"],
            )
            if not cand_val["ok"]:
                self._manual_previews.pop(str(preview_id), None)
                first_err = next(
                    (f["message"] for f in cand_val["findings"] if f.get("severity") == "error"),
                    "提交复核未通过",
                )
                return _err("RULE_VIOLATION", first_err)

            std_rep = std_audit(cand_snap["input"], cand_snap["result"], require_optimal=False)
            if std_rep.exit_code != AUDIT_EXIT_PASS:
                self._manual_previews.pop(str(preview_id), None)
                errs = [f.message for f in std_rep.errors()]
                return _err("AUDIT_FAILED", errs[0] if errs else "标准审计复核未通过")

            # 原子消费并提交至当前内存 + 推进撤销栈
            rec.consumed = True
            self._clear_manual_previews()
            self._invalidate_trial()
            self._push_undo_snapshot(rec.label)

            self._snapshot = cand_snap
            self._college_cfg = cand_cfg
            self._last_validation = cand_val
            self._audit_passed = True
            self._audit_fingerprint = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            self._sync_dirty_flag()

            return _ok(
                {
                    "applied_label": rec.label,
                    "summary": rec.summary,
                    "state": self.build_view_state(),
                }
            )

    def cancel_manual_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        """取消单次手动预览（不修改当前工作区、不触碰撤销栈、绝不调用 discard_unsaved_changes）。"""
        with self._lock:
            if preview_id:
                self._manual_previews.pop(str(preview_id), None)
            else:
                self._clear_manual_previews()
            return _ok({"state": self.build_view_state()})

    def set_student_lock_manual(self, student_id: str, locked: bool) -> dict[str, Any]:
        """手动锁定到当前所在组或明确解锁（按一次操作进入撤销栈，隔离复核后提交）。"""
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            sid = str(student_id)
            stu = next((s for s in snap["input"]["students"] if str(s["id"]) == sid), None)
            if stu is None:
                return _err("INVALID_INPUT", f"未找到学号 {sid}")

            res = snap.get("result")
            has_official = isinstance(res, dict) and isinstance(res.get("assignments"), dict)
            cur_gid = str(res["assignments"][sid]) if (has_official and sid in res["assignments"]) else None

            if locked:
                if not cur_gid:
                    return _err("INVALID_INPUT", "该学生尚未分配到正式答辩组，无法锁定到当前组")
                if stu.get("locked") == cur_gid:
                    return _ok({"status": "noop", "state": self.build_view_state()})
            else:
                if not stu.get("locked"):
                    return _ok({"status": "noop", "state": self.build_view_state()})

            # 在隔离副本上应用锁定/解锁并重新绑定校验当前正式结果
            cand_snap = deepcopy(snap)
            cand_cfg = deepcopy(cfg)
            cand_stu = next(s for s in cand_snap["input"]["students"] if str(s["id"]) == sid)
            if locked:
                cand_stu["locked"] = cur_gid
                label = f"锁定：{cand_stu['name']}（{sid}）→ {cur_gid}"
            else:
                cand_stu.pop("locked", None)
                label = f"解锁：{cand_stu['name']}（{sid}）"

            cand_audit_ok = False
            cand_audit_fp = ""
            cand_val = None
            if has_official:
                cand_val = validate_college_assignment(
                    cand_cfg,
                    cand_snap["input"]["groups"],
                    cand_snap["input"]["students"],
                    cand_snap["result"]["assignments"],
                )
                std_rep = std_audit(cand_snap["input"], cand_snap["result"], require_optimal=False)
                if not cand_val["ok"] or std_rep.exit_code != AUDIT_EXIT_PASS:
                    err_msg = next(
                        (f["message"] for f in cand_val["findings"] if f.get("severity") == "error"),
                        "更新锁定后校验未通过，已保留原状态",
                    )
                    return _err("LOCK_UPDATE_FAILED", err_msg)
                cand_audit_ok = True
                cand_audit_fp = _compute_state_fingerprint(cand_snap, cand_cfg)

            self._clear_manual_previews()
            self._invalidate_trial()
            self._push_undo_snapshot(label)

            self._snapshot = cand_snap
            self._college_cfg = cand_cfg
            self._last_validation = cand_val
            self._audit_passed = cand_audit_ok
            self._audit_fingerprint = cand_audit_fp
            self._sync_dirty_flag()
            return _ok({"status": "ok", "notice": "已" + label, "state": self.build_view_state()})

    def undo(self) -> dict[str, Any]:
        """撤销最近一步手动调组或锁定变更，完整恢复校验状态与精确 dirty。"""
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            if not self._undo_stack:
                return _err("NOTHING_TO_UNDO", "当前没有可撤销的操作")

            prev_entry = self._undo_stack.pop()
            # 把当前状态压入重做栈
            self._redo_stack.append(
                _HistoryEntry(
                    snapshot=deepcopy(self._snapshot),
                    college_cfg=deepcopy(self._college_cfg),
                    audit_passed=self._audit_passed,
                    audit_fingerprint=self._audit_fingerprint,
                    last_validation=deepcopy(self._last_validation),
                    label=prev_entry.label,
                )
            )
            self._clear_manual_previews()
            self._invalidate_trial()

            self._snapshot = prev_entry.snapshot
            self._college_cfg = prev_entry.college_cfg
            self._audit_passed = prev_entry.audit_passed
            self._audit_fingerprint = prev_entry.audit_fingerprint
            self._last_validation = prev_entry.last_validation
            self._sync_dirty_flag()
            return _ok(
                {
                    "undone_label": prev_entry.label,
                    "notice": "已撤销：" + prev_entry.label,
                    "state": self.build_view_state(),
                }
            )

    def redo(self) -> dict[str, Any]:
        """重做最近被撤销的一步操作，完整恢复校验状态与精确 dirty。"""
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            if not self._redo_stack:
                return _err("NOTHING_TO_REDO", "当前没有可重做的操作")

            next_entry = self._redo_stack.pop()
            self._undo_stack.append(
                _HistoryEntry(
                    snapshot=deepcopy(self._snapshot),
                    college_cfg=deepcopy(self._college_cfg),
                    audit_passed=self._audit_passed,
                    audit_fingerprint=self._audit_fingerprint,
                    last_validation=deepcopy(self._last_validation),
                    label=next_entry.label,
                )
            )
            self._clear_manual_previews()
            self._invalidate_trial()

            self._snapshot = next_entry.snapshot
            self._college_cfg = next_entry.college_cfg
            self._audit_passed = next_entry.audit_passed
            self._audit_fingerprint = next_entry.audit_fingerprint
            self._last_validation = next_entry.last_validation
            self._sync_dirty_flag()
            return _ok(
                {
                    "redone_label": next_entry.label,
                    "notice": "已重做：" + next_entry.label,
                    "state": self.build_view_state(),
                }
            )

    def list_move_targets(self, student_id: str) -> dict[str, Any]:
        """列出单名学生可移入的所有目标组，附带教室、当前/容量、主专业与不可用具体原因。"""
        with self._lock:
            try:
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            ready, reason = self._check_manual_adjust_ready()
            if not ready:
                return _err("MANUAL_NOT_READY", reason)

            sid = str(student_id)
            assigns = {str(k): str(v) for k, v in snap["result"]["assignments"].items()}
            if sid not in assigns:
                return _err("INVALID_INPUT", f"学号 {sid} 不在当前分配中")
            cur_gid = assigns[sid]
            counts = Counter(assigns.values())
            targets: list[dict[str, Any]] = []

            for g in snap["input"]["groups"]:
                gid = str(g["id"])
                if gid == cur_gid:
                    continue
                rep = validate_two_group_change(
                    cfg,
                    snap["input"]["groups"],
                    snap["input"]["students"],
                    assigns,
                    student_id=sid,
                    target_group_id=gid,
                )
                targets.append(
                    {
                        "group_id": gid,
                        "room": str(g["room"]),
                        "count": int(counts.get(gid, 0)),
                        "capacity": int(g["capacity"]),
                        "allowed": bool(rep["ok"]),
                        "status": rep["status_category"],
                        "reason": "" if rep["ok"] else (rep["findings"][0]["message"] if rep["findings"] else "不可移入"),
                        "warnings": rep.get("warnings", []),
                    }
                )
            return _ok(
                {
                    "student_id": sid,
                    "current_group_id": cur_gid,
                    "state_fingerprint": _compute_state_fingerprint(snap, cfg),
                    "targets": targets,
                }
            )

    def list_swap_candidates(
        self,
        student_id: str,
        *,
        target_group_id: str | None = None,
        query: str = "",
        only_allowed: bool = False,
    ) -> dict[str, Any]:
        """列出与指定学生可互换/不可互换的候选学生（支持按目标组、学号、姓名、组号筛选）。"""
        with self._lock:
            try:
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            ready, reason = self._check_manual_adjust_ready()
            if not ready:
                return _err("MANUAL_NOT_READY", reason)

            sid = str(student_id)
            assigns = {str(k): str(v) for k, v in snap["result"]["assignments"].items()}
            if sid not in assigns:
                return _err("INVALID_INPUT", f"学号 {sid} 不在当前分配中")
            cur_gid = assigns[sid]
            q = (query or "").strip().lower()
            grp_by_id = {str(g["id"]): g for g in snap["input"]["groups"]}
            counts = Counter(assigns.values())
            major_map = cfg.major_map()

            candidates: list[dict[str, Any]] = []
            for s in snap["input"]["students"]:
                other_id = str(s["id"])
                if other_id == sid:
                    continue
                other_gid = assigns.get(other_id, "")
                if not other_gid or other_gid == cur_gid:
                    continue
                if target_group_id and other_gid != str(target_group_id):
                    continue
                sext = cfg.student_ext.get(other_id)
                m_name = major_map[sext.major_id].name if (sext and sext.major_id in major_map) else ""
                cls_name = sext.class_name if sext else ""
                if q and q not in f"{other_id} {s['name']} {other_gid} {cls_name} {m_name}".lower():
                    continue

                rep = validate_two_student_swap(
                    cfg,
                    snap["input"]["groups"],
                    snap["input"]["students"],
                    assigns,
                    student_a_id=sid,
                    student_b_id=other_id,
                )
                if only_allowed and not rep["ok"]:
                    continue
                g_obj = grp_by_id[other_gid]
                candidates.append(
                    {
                        "student_id": other_id,
                        "name": str(s["name"]),
                        "class_name": cls_name,
                        "major_name": m_name,
                        "group_id": other_gid,
                        "room": str(g_obj["room"]),
                        "group_count": int(counts.get(other_gid, 0)),
                        "group_capacity": int(g_obj["capacity"]),
                        "locked": s.get("locked"),
                        "allowed": bool(rep["ok"]),
                        "status": rep["status_category"],
                        "reason": "" if rep["ok"] else (rep["findings"][0]["message"] if rep["findings"] else "不可互换"),
                        "warnings": rep.get("warnings", []),
                    }
                )

            # 可互换的排在前面，组号与学号稳定排序
            candidates.sort(key=lambda c: (0 if c["allowed"] else 1, c["group_id"], c["student_id"]))
            return _ok(
                {
                    "student_id": sid,
                    "current_group_id": cur_gid,
                    "state_fingerprint": _compute_state_fingerprint(snap, cfg),
                    "candidates": candidates,
                }
            )

    def validate_manual_move(self, student_id: str, target_group_id: str) -> dict[str, Any]:
        """保留 ROUND-04B 公开接口兼容（外层 ok 表示调用成功，是否允许看 report.ok）。"""
        with self._lock:
            try:
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            res = snap.get("result")
            if not isinstance(res, dict) or not isinstance(res.get("assignments"), dict):
                return _err("NO_RESULT", "当前尚无正式排组结果")
            report = validate_two_group_change(
                cfg,
                snap["input"]["groups"],
                snap["input"]["students"],
                res["assignments"],
                student_id=student_id,
                target_group_id=target_group_id,
            )
            return _ok({"report": report})

    # ------------------------------------------------------------------
    # 三、动态专业、教师池、四种硬限制、规则参数、历史关联（沿用 4B 并加固）
    # ------------------------------------------------------------------

    def upsert_major(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            mid = str(payload.get("major_id", "")).strip()
            name = str(payload.get("name", "")).strip()
            short_name = str(payload.get("short_name", "")).strip() or name
            raw_aliases = payload.get("aliases", [])
            if isinstance(raw_aliases, str):
                aliases = [a.strip() for a in raw_aliases.replace("，", ",").replace("、", ",").split(",") if a.strip()]
            elif isinstance(raw_aliases, list):
                aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]
            else:
                aliases = []

            if not name:
                return _err("INVALID_INPUT", "专业名称不能为空")

            candidate_majors = deepcopy(cfg.majors)
            is_new = False
            if not mid:
                mid = cfg.next_major_id()
                is_new = True
                candidate_majors.append(
                    MajorDef(
                        major_id=mid,
                        name=name,
                        short_name=short_name,
                        aliases=aliases,
                        enabled=True,
                        allowed_teacher_majors=[mid],
                    )
                )
            else:
                target = next((m for m in candidate_majors if m.major_id == mid), None)
                if target is None:
                    return _err("INVALID_INPUT", f"未找到专业编号 {mid}")
                target.name = name
                target.short_name = short_name
                target.aliases = aliases
                if "allowed_teacher_majors" in payload and isinstance(payload["allowed_teacher_majors"], list):
                    allowed = [str(x).strip() for x in payload["allowed_teacher_majors"] if str(x).strip()]
                    if mid not in allowed:
                        allowed = [mid] + allowed
                    target.allowed_teacher_majors = list(dict.fromkeys(allowed))

            findings = validate_major_catalog(candidate_majors)
            errs = [f for f in findings if f.severity == "error"]
            if errs:
                return _err("MAJOR_CONFLICT", errs[0].message, {"findings": [e.to_dict() for e in errs]})

            cfg.majors = candidate_majors
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            notice = (
                f"已新增专业“{name}”（{mid}），当前仅默认匹配本专业，请确认是否需要设置可借用专业与优先级。"
                if is_new
                else f"已更新专业“{name}”配置。"
            )
            return _ok({"major_id": mid, "notice": notice, "state": self.build_view_state()})

    def set_major_relation(self, *, source_major_id: str, target_major_id: str, mode: str) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            if source_major_id == target_major_id:
                return _err("INVALID_INPUT", "本专业默认可直接匹配，无需设置互换")
            mmap = cfg.major_map()
            if source_major_id not in mmap or target_major_id not in mmap:
                return _err("INVALID_INPUT", "所选专业不存在")

            src = mmap[source_major_id]
            dst = mmap[target_major_id]
            if mode == "none":
                src.allowed_teacher_majors = [m for m in src.allowed_teacher_majors if m != target_major_id]
                dst.allowed_teacher_majors = [m for m in dst.allowed_teacher_majors if m != source_major_id]
            elif mode == "one_way":
                if target_major_id not in src.allowed_teacher_majors:
                    src.allowed_teacher_majors.append(target_major_id)
                dst.allowed_teacher_majors = [m for m in dst.allowed_teacher_majors if m != source_major_id]
            elif mode == "two_way":
                if target_major_id not in src.allowed_teacher_majors:
                    src.allowed_teacher_majors.append(target_major_id)
                if source_major_id not in dst.allowed_teacher_majors:
                    dst.allowed_teacher_majors.append(source_major_id)
            else:
                return _err("INVALID_INPUT", f"不支持的关系类型：{mode}")

            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok({"state": self.build_view_state()})

    def toggle_major_enabled(self, major_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            mmap = cfg.major_map()
            if major_id not in mmap:
                return _err("INVALID_INPUT", f"未找到专业 {major_id}")

            if not enabled:
                res_obj = snap.get("result")
                assigns = res_obj["assignments"] if isinstance(res_obj, dict) else {}
                impact = inspect_major_disable_impact(
                    cfg, major_id, students=snap["input"]["students"], assignments=assigns
                )
                if not impact["can_disable"]:
                    return _err(
                        "MAJOR_IN_USE",
                        f"无法停用专业“{mmap[major_id].name}”：" + "；".join(impact["blocking_reasons"]) + "。请先重新关联或保留启用。",
                        {"impact": impact},
                    )
                mmap[major_id].enabled = False
                self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
                return _ok({"notice": f"已停用专业“{mmap[major_id].name}”。", "state": self.build_view_state()})
            mmap[major_id].enabled = True
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok({"notice": f"已重新启用专业“{mmap[major_id].name}”。", "state": self.build_view_state()})

    def upsert_teacher(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            tid = str(payload.get("id", "")).strip()
            name = str(payload.get("name", "")).strip()
            major_ids = [str(m).strip() for m in payload.get("major_ids", []) if str(m).strip()]
            title = str(payload.get("title", "")).strip()
            can_chair = bool(payload.get("can_chair", False))
            status = str(payload.get("status", "formal")).strip()
            original_id = str(payload.get("original_id", "")).strip()

            if not tid or not name:
                return _err("INVALID_INPUT", "教师编号和姓名不能为空")
            if status not in TEACHER_STATUSES:
                return _err("INVALID_INPUT", f"无效的参评状态：{status}")
            enabled_mids = {m.major_id for m in cfg.majors if m.enabled}
            if not major_ids or any(mid not in enabled_mids for mid in major_ids):
                return _err("INVALID_INPUT", "请为教师选择有效的启用专业")

            existing = next((t for t in cfg.teachers if t.id == (original_id or tid)), None)
            if existing is None:
                if any(t.id == tid for t in cfg.teachers):
                    return _err("DUPLICATE_TEACHER", f"教师编号 {tid} 已存在")
                cfg.teachers.append(
                    TeacherDef(tid, name, list(dict.fromkeys(major_ids)), title, can_chair, status)
                )
            else:
                if tid != existing.id and any(t.id == tid for t in cfg.teachers):
                    return _err("DUPLICATE_TEACHER", f"教师编号 {tid} 已存在")
                existing.id = tid
                existing.name = name
                existing.major_ids = list(dict.fromkeys(major_ids))
                existing.title = title
                existing.can_chair = can_chair
                existing.status = status

            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok({"state": self.build_view_state()})

    def delete_teacher(self, teacher_id: str) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            before = len(cfg.teachers)
            cfg.teachers = [t for t in cfg.teachers if t.id != teacher_id]
            if len(cfg.teachers) == before:
                return _err("NOT_FOUND", f"未找到教师 {teacher_id}")
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok({"state": self.build_view_state()})

    def import_teachers_paste(
        self,
        raw_text: str,
        *,
        replace_existing: bool = False,
        confirm_updates: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            parsed = parse_teachers_tsv(raw_text, cfg.majors)
            if parsed.get("duplicate_teachers"):
                dups = parsed["duplicate_teachers"]
                dup_ids = "、".join(d["teacher_id"] for d in dups[:6])
                return _err(
                    "DUPLICATE_TEACHER_IN_BATCH",
                    f"同批存在重复教师编号（{dup_ids}），已整批拒绝导入，原教师名单、分组与版本保持不变",
                    parsed,
                )
            if parsed["row_errors"] or parsed["unknown_majors"] or parsed["disabled_majors"]:
                return _err(
                    "IMPORT_NEEDS_CONFIRMATION",
                    f"共发现 {len(parsed['row_errors'])} 行待修正或未识别专业，请先处理后再导入",
                    parsed,
                )
            if not parsed["teachers"]:
                return _err("INVALID_INPUT", "未解析到有效教师记录")

            # 纵深防御：写入前再次确保批次内编号绝对唯一
            if len({t.id for t in parsed["teachers"]}) != len(parsed["teachers"]):
                return _err(
                    "DUPLICATE_TEACHER_IN_BATCH",
                    "检测到同批重复教师编号，已整批拒绝导入",
                    parsed,
                )

            status_cn = {"formal": "正式", "reserve": "预备", "inactive": "不参评"}
            existing_by_id = {t.id: t for t in cfg.teachers}
            incoming_ids = {t.id for t in parsed["teachers"]}

            added_count = 0
            updated_count = 0
            unchanged_count = 0
            sensitive_updates: list[dict[str, Any]] = []

            for t in parsed["teachers"]:
                old = existing_by_id.get(t.id)
                if old is None:
                    added_count += 1
                    continue
                is_same = (
                    old.name == t.name
                    and list(old.major_ids) == list(t.major_ids)
                    and old.title == t.title
                    and bool(old.can_chair) == bool(t.can_chair)
                    and old.status == t.status
                )
                if is_same:
                    unchanged_count += 1
                else:
                    updated_count += 1
                    changed_fields: list[str] = []
                    if old.name != t.name:
                        changed_fields.append("姓名")
                    if old.status != t.status:
                        changed_fields.append("参评状态")
                    if list(old.major_ids) != list(t.major_ids):
                        changed_fields.append("所属专业")
                    if old.title != t.title:
                        changed_fields.append("职称")
                    if bool(old.can_chair) != bool(t.can_chair):
                        changed_fields.append("可任组长")
                    if old.name != t.name or old.status != t.status:
                        sensitive_updates.append(
                            {
                                "id": t.id,
                                "old_name": old.name,
                                "new_name": t.name,
                                "old_status": old.status,
                                "new_status": t.status,
                                "old_status_label": status_cn.get(old.status, old.status),
                                "new_status_label": status_cn.get(t.status, t.status),
                                "changed_fields": changed_fields,
                            }
                        )

            removed_count = (
                sum(1 for tid in existing_by_id if tid not in incoming_ids)
                if replace_existing
                else 0
            )

            if sensitive_updates and not confirm_updates:
                return _err(
                    "TEACHER_UPDATE_CONFIRM_REQUIRED",
                    f"检测到 {len(sensitive_updates)} 位已有教师涉及更名或参评身份切换，请核对变化后再确认导入",
                    {
                        "sensitive_updates": sensitive_updates,
                        "added_count": added_count,
                        "updated_count": updated_count,
                        "unchanged_count": unchanged_count,
                        "removed_count": removed_count,
                        "replace_existing": bool(replace_existing),
                    },
                )

            if added_count == 0 and updated_count == 0 and removed_count == 0:
                notice = f"教师批量录入校验通过：新增 0 人、更新 0 人、未变化 {unchanged_count} 人（当前名单无变动）。"
                return _ok(
                    {
                        "imported_count": 0,
                        "parsed_count": len(parsed["teachers"]),
                        "added_count": 0,
                        "updated_count": 0,
                        "unchanged_count": unchanged_count,
                        "removed_count": 0,
                        "total_after": len(cfg.teachers),
                        "notice": notice,
                        "state": self.build_view_state(),
                    }
                )

            if replace_existing:
                cfg.teachers = list(parsed["teachers"])
                notice = (
                    f"教师名单已替换：新增 {added_count} 人、更新 {updated_count} 人、"
                    f"未变化 {unchanged_count} 人、移除 {removed_count} 人（当前共 {len(cfg.teachers)} 人）。"
                )
            else:
                by_id = {t.id: t for t in cfg.teachers}
                for t in parsed["teachers"]:
                    by_id[t.id] = t
                cfg.teachers = list(by_id.values())
                notice = (
                    f"教师批量录入完成：新增 {added_count} 人、更新 {updated_count} 人、"
                    f"未变化 {unchanged_count} 人（当前共 {len(cfg.teachers)} 人）。"
                )

            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok(
                {
                    "imported_count": added_count + updated_count,
                    "parsed_count": len(parsed["teachers"]),
                    "added_count": added_count,
                    "updated_count": updated_count,
                    "unchanged_count": unchanged_count,
                    "removed_count": removed_count,
                    "total_after": len(cfg.teachers),
                    "notice": notice,
                    "state": self.build_view_state(),
                }
            )

    def import_students_paste(self, raw_text: str, *, replace_existing: bool = False) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            parsed = parse_students_tsv(raw_text, cfg.majors)
            if parsed.get("duplicate_students"):
                dups = parsed["duplicate_students"]
                dup_ids = "、".join(d["student_id"] for d in dups[:6])
                return _err(
                    "DUPLICATE_STUDENT_IN_BATCH",
                    f"同批存在重复学号（{dup_ids}），已整批拒绝导入，原学生名单与分组保持不变",
                    parsed,
                )
            if parsed["row_errors"] or parsed["unknown_majors"] or parsed["disabled_majors"]:
                return _err(
                    "IMPORT_NEEDS_CONFIRMATION",
                    f"共发现 {len(parsed['row_errors'])} 行待修正或未识别专业，请先处理后再导入",
                    parsed,
                )
            if not parsed["students"]:
                return _err("INVALID_INPUT", "未解析到有效学生记录")

            existing_by_id = {str(s["id"]): s for s in snap["input"]["students"]}
            added_count = 0
            updated_count = 0
            unchanged_count = 0
            for s in parsed["students"]:
                sid = str(s["id"])
                old = existing_by_id.get(sid)
                old_ext = cfg.student_ext.get(sid)
                new_ext = parsed["student_ext"].get(sid)
                if old is None:
                    added_count += 1
                elif (
                    old.get("name") == s.get("name")
                    and old.get("advisor") == s.get("advisor")
                    and old.get("locked") == s.get("locked")
                    and old_ext is not None
                    and new_ext is not None
                    and old_ext.class_name == new_ext.class_name
                    and old_ext.major_id == new_ext.major_id
                ):
                    unchanged_count += 1
                else:
                    updated_count += 1

            incoming_ids = {str(s["id"]) for s in parsed["students"]}
            removed_count = (
                sum(1 for sid in existing_by_id if sid not in incoming_ids)
                if replace_existing
                else 0
            )

            if replace_existing:
                snap["input"]["students"] = list(parsed["students"])
                cfg.student_ext = dict(parsed["student_ext"])
            else:
                stu_by_id = {str(s["id"]): s for s in snap["input"]["students"]}
                for s in parsed["students"]:
                    stu_by_id[str(s["id"])] = s
                snap["input"]["students"] = list(stu_by_id.values())
                cfg.student_ext.update(parsed["student_ext"])
            self._invalidate_audit_and_previews(clear_result=True, clear_undo=True)
            notice = (
                f"学生批量录入完成：新增 {added_count} 人、更新 {updated_count} 人、"
                f"未变化 {unchanged_count} 人（当前共 {len(snap['input']['students'])} 人）。"
            )
            return _ok(
                {
                    "imported_count": added_count + updated_count,
                    "parsed_count": len(parsed["students"]),
                    "added_count": added_count,
                    "updated_count": updated_count,
                    "unchanged_count": unchanged_count,
                    "removed_count": removed_count,
                    "notice": notice,
                    "state": self.build_view_state(),
                }
            )

    def upsert_constraint(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            cid = str(payload.get("constraint_id", "")).strip()
            kind = str(payload.get("kind", "")).strip()
            tids = list(dict.fromkeys(str(t).strip() for t in payload.get("teacher_ids", []) if str(t).strip()))
            note = str(payload.get("note", "")).strip()

            if kind not in CONSTRAINT_KINDS:
                return _err("INVALID_INPUT", f"不支持的限制类型：{kind}")
            if kind in ("must_same_group", "forbid_same_group") and len(tids) < 2:
                return _err("INVALID_INPUT", "同组/禁止同组限制至少需要选择 2 名正式教师")
            if kind in ("must_chair", "member_only") and len(tids) < 1:
                return _err("INVALID_INPUT", "角色限制至少需要选择 1 名正式教师")

            if not cid:
                cid = cfg.next_constraint_id()
                cfg.constraints.append(TeacherConstraint(cid, kind, tids, note))
            else:
                existing = next((c for c in cfg.constraints if c.constraint_id == cid), None)
                if existing is None:
                    cfg.constraints.append(TeacherConstraint(cid, kind, tids, note))
                else:
                    existing.kind = kind
                    existing.teacher_ids = tids
                    existing.note = note

            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            analysis = analyze_teacher_constraints(cfg, len(snap["input"]["groups"]))
            return _ok(
                {
                    "constraint_id": cid,
                    "constraint_ok": analysis["ok"],
                    "findings": [f.to_dict() for f in analysis["findings"]],
                    "state": self.build_view_state(),
                }
            )

    def delete_constraint(self, constraint_id: str) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            cfg.constraints = [c for c in cfg.constraints if c.constraint_id != constraint_id]
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
            return _ok({"state": self.build_view_state()})

    def update_group_staff(
        self,
        group_id: str,
        *,
        secretary: str | None = None,
        assistant: str | None = None,
        preferred_main_major_id: str | None = None,
        update_preferred_major: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not any(str(g["id"]) == group_id for g in snap["input"]["groups"]):
                return _err("INVALID_INPUT", f"未找到组 {group_id}")
            gext = cfg.group_ext.get(group_id) or GroupExtDef(group_id=group_id)
            if secretary is not None:
                gext.secretary = str(secretary).strip()
            if assistant is not None:
                gext.assistant = str(assistant).strip()
            if update_preferred_major:
                gext.preferred_main_major_id = str(preferred_main_major_id).strip() or None
            cfg.group_ext[group_id] = gext
            if update_preferred_major:
                self._invalidate_audit_and_previews(clear_result=False, clear_undo=False)
            else:
                # 秘书/助理不参与算法，但若之前已有审查凭证需刷新到新状态指纹
                if self._audit_passed:
                    self._audit_fingerprint = _compute_state_fingerprint(snap, cfg)
                self._sync_dirty_flag()
            return _ok({"state": self.build_view_state()})

    def update_rule_settings(self, *, max_size_diff: Any) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            parsed_val: Any = max_size_diff
            if isinstance(max_size_diff, str):
                s = max_size_diff.strip()
                if not s.isdigit():
                    return _err("INVALID_INPUT", f"“各组最多相差人数”必须为非负整数（当前输入：{s}）")
                parsed_val = int(s)
            val, err = validate_max_size_diff_setting(parsed_val)
            if err is not None:
                return _err("INVALID_INPUT", err.message)
            cfg.rule_settings.max_size_diff = val
            # 修改规则立即使原审查凭证与待确认预览失效（绝不允许绕过保存！）
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=False)
            return _ok({"state": self.build_view_state()})

    def clear_result_to_draft(self) -> dict[str, Any]:
        """由使用者明确确认清空当前排组结果，转为无结果草稿（绝不在保存时静默清掉结果）。"""
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            snap["result"] = None
            cfg.last_solve_meta = None
            self._invalidate_audit_and_previews(clear_result=True, clear_undo=True)
            return _ok({"notice": "已明确清空当前排组结果，当前为无结果草稿，可直接保存。", "state": self.build_view_state()})

    def link_history_project_dialog(self) -> dict[str, Any]:
        if self._dialog_provider is None:
            return _err("NO_DIALOG", "当前环境未接入系统文件选择器")
        picked = self._dialog_provider.choose_open_defense()
        if not picked:
            return _ok({"cancelled": True})
        return self.link_history_project_path(picked)

    def link_history_project_path(self, history_path: str | Path, *, rev: int | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            try:
                extracted = extract_history_chairs_from_project(history_path, rev=rev)
            except Exception as exc:
                code, msg = _map_store_error(exc)
                return _err(code, msg)
            if not extracted["ok"]:
                return _err("HISTORY_LINK_FAILED", extracted["reason"])
            cfg.history_link = HistoryLinkConfig(
                checked=True,
                source_label=extracted["source_label"],
                source_stage=extracted["source_stage"],
                source_round=extracted["source_round"],
                source_rev=extracted["source_rev"],
                chair_by_student=extracted["chair_by_student"],
            )
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=False)
            return _ok({"linked_students": extracted["student_count"], "state": self.build_view_state()})

    def clear_history_link(self) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                _, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            cfg.history_link = HistoryLinkConfig(checked=False)
            self._invalidate_audit_and_previews(clear_result=False, clear_undo=False)
            return _ok({"state": self.build_view_state()})

    # ------------------------------------------------------------------
    # 四、自动教师分组 & 联合自动排组试算
    # ------------------------------------------------------------------

    def start_auto_teacher_groups_trial(
        self,
        *,
        time_limit_sec: float = 3.0,
        clock: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            trial_id = str(uuid.uuid4())
            token = self._session_token
            fp = _compute_input_fingerprint(snap, cfg)
            cfg_copy = deepcopy(cfg)
            groups_copy = deepcopy(snap["input"]["groups"])
            cancel_ev = threading.Event()

            with self._trial_lock:
                old_ev = self._trial_state.get("cancel_event")
                if old_ev is not None:
                    old_ev.set()
                self._trial_state = {
                    "status": "running",
                    "kind": "teacher_groups",
                    "trial_id": trial_id,
                    "session_token": token,
                    "input_fingerprint": fp,
                    "cancel_event": cancel_ev,
                    "payload": None,
                    "summary": None,
                    "issues": [],
                    "suggestions": [],
                    "solver_status": "running",
                    "reason": "",
                    "message": "正在自动组合答辩教师...",
                }

        def _worker() -> None:
            try:
                kwargs: dict[str, Any] = {
                    "time_limit_sec": float(time_limit_sec),
                    "cancel_event": cancel_ev,
                }
                if clock is not None:
                    kwargs["clock"] = clock
                sol = solve_teacher_groups(cfg_copy, groups_copy, **kwargs)
            except Exception as exc:
                sol = {
                    "status": "error",
                    "reason": "internal_error",
                    "issues": [{"severity": "error", "code": "INTERNAL_ERROR", "message": f"计算发生内部异常：{exc}"}],
                    "elapsed_ms": 0.0,
                }
            with self._trial_lock:
                if cancel_ev.is_set() or self._trial_state.get("trial_id") != trial_id:
                    return
                if sol["status"] == "cancelled":
                    return
                if sol["status"] == "ok":
                    t_map = cfg_copy.teacher_map()
                    preview_groups = []
                    for g in sol["groups"]:
                        gid = str(g["id"])
                        ge = sol["group_ext"][gid]
                        ch_t = t_map.get(ge.chair_id or "")
                        mem_ts = [t_map.get(m) for m in ge.member_ids]
                        preview_groups.append(
                            {
                                "id": gid,
                                "room": g["room"],
                                "chair_id": ge.chair_id,
                                "chair_name": ch_t.name if ch_t else (ge.chair_id or ""),
                                "member_ids": list(ge.member_ids),
                                "member_names": [t.name if t else m for t, m in zip(mem_ts, ge.member_ids)],
                            }
                        )
                    self._trial_state.update(
                        {
                            "status": "ready",
                            "solver_status": "ok",
                            "reason": "ok",
                            "payload": {"groups": sol["groups"], "group_ext": sol["group_ext"]},
                            "summary": {
                                "group_count": len(preview_groups),
                                "elapsed_ms": sol["elapsed_ms"],
                                "proved_optimal": bool(sol.get("proved_optimal", False)),
                                "preview_groups": preview_groups,
                            },
                            "message": f"已完成 {len(preview_groups)} 组教师自动编组（耗时 {sol['elapsed_ms']} ms）。",
                        }
                    )
                else:
                    issues = sol.get("issues", [])
                    default_msg = (
                        "本次计算时间已到，暂未找到可用方案。可重试或检查限制。"
                        if sol.get("status") == "unknown"
                        else "教师自动分组无解"
                    )
                    self._trial_state.update(
                        {
                            "status": "failed",
                            "solver_status": str(sol.get("status") or "infeasible"),
                            "reason": str(sol.get("reason") or ""),
                            "issues": issues,
                            "message": issues[0]["message"] if issues else default_msg,
                        }
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return _ok({"trial_id": trial_id})

    def start_joint_solve_trial(
        self,
        *,
        keep_existing_teachers: bool = False,
        time_limit_sec: float = 8.0,
        clock: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            if self._is_legacy:
                return _err("LEGACY_READ_ONLY", "旧版项目以只读兼容模式打开，请先“另存为学院项目”并补录专业后再排组")

            assert self._college_cfg is not None
            trial_id = str(uuid.uuid4())
            token = self._session_token
            fp = _compute_input_fingerprint(self._snapshot, self._college_cfg)
            cfg_copy = deepcopy(self._college_cfg)
            groups_copy = deepcopy(self._snapshot["input"]["groups"])
            students_copy = deepcopy(self._snapshot["input"]["students"])
            cancel_ev = threading.Event()

            with self._trial_lock:
                old_ev = self._trial_state.get("cancel_event")
                if old_ev is not None:
                    old_ev.set()
                self._trial_state = {
                    "status": "running",
                    "kind": "joint_solve",
                    "trial_id": trial_id,
                    "session_token": token,
                    "input_fingerprint": fp,
                    "cancel_event": cancel_ev,
                    "payload": None,
                    "summary": None,
                    "issues": [],
                    "suggestions": [],
                    "solver_status": "running",
                    "reason": "",
                    "message": "正在执行教师与学生联合自动排组...",
                }

        def _worker() -> None:
            try:
                kwargs: dict[str, Any] = {
                    "keep_existing_teachers": keep_existing_teachers,
                    "time_limit_sec": float(time_limit_sec),
                    "cancel_event": cancel_ev,
                }
                if clock is not None:
                    kwargs["clock"] = clock
                sol = solve_college_joint(
                    cfg_copy,
                    groups_copy,
                    students_copy,
                    **kwargs,
                )
            except Exception as exc:
                sol = {
                    "status": "error",
                    "reason": "internal_error",
                    "issues": [{"severity": "error", "code": "INTERNAL_ERROR", "message": f"联合排组发生内部异常：{exc}"}],
                    "suggestions": ["保留上次有效分组与未保存编辑，请重试或导出项目排查"],
                    "solve_ms": 0.0,
                    "verify_ms": 0.0,
                    "elapsed_ms": 0.0,
                }
            with self._trial_lock:
                if cancel_ev.is_set() or self._trial_state.get("trial_id") != trial_id:
                    return
                if sol["status"] == "cancelled":
                    return
                if sol["status"] == "ok":
                    val = sol["validation"]
                    self._trial_state.update(
                        {
                            "status": "ready",
                            "solver_status": "ok",
                            "reason": "ok",
                            "payload": {
                                "groups": sol["groups"],
                                "group_ext": sol["group_ext"],
                                "assignments": sol["assignments"],
                                "validation": val,
                                "elapsed_ms": sol["elapsed_ms"],
                                "solve_ms": sol.get("solve_ms", sol["elapsed_ms"]),
                                "verify_ms": sol.get("verify_ms", 0.0),
                                "proved_optimal": bool(sol.get("proved_optimal", False)),
                                "search_note": sol.get("search_note", ""),
                            },
                            "summary": {
                                "elapsed_ms": sol["elapsed_ms"],
                                "solve_ms": sol.get("solve_ms", sol["elapsed_ms"]),
                                "verify_ms": sol.get("verify_ms", 0.0),
                                "proved_optimal": bool(sol.get("proved_optimal", False)),
                                "search_note": sol.get("search_note", ""),
                                "metrics": val["metrics"],
                                "group_count": len(sol["groups"]),
                                "student_count": len(sol["assignments"]),
                            },
                            "message": sol.get("search_note") or "联合自动排组已完成，可通过“应用预览”载入工作区。",
                        }
                    )
                else:
                    issues = sol.get("issues", [])
                    default_msg = (
                        "本次计算时间已到，暂未找到可用方案。可重试或检查限制。"
                        if sol.get("status") == "unknown"
                        else "自动排组无解"
                    )
                    self._trial_state.update(
                        {
                            "status": "failed",
                            "solver_status": str(sol.get("status") or "infeasible"),
                            "reason": str(sol.get("reason") or ""),
                            "issues": issues,
                            "suggestions": sol.get("suggestions", []),
                            "message": sol.get("message") or (issues[0]["message"] if issues else default_msg),
                        }
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return _ok({"trial_id": trial_id})

    def get_trial_status(self, trial_id: str | None = None) -> dict[str, Any]:
        with self._trial_lock:
            st = dict(self._trial_state)
        if trial_id and st.get("trial_id") != trial_id:
            return _ok({"trial": {"status": "stale", "message": "试算任务已过期"}})
        safe = {
            k: v
            for k, v in st.items()
            if k not in ("payload", "session_token", "input_fingerprint", "cancel_event")
        }
        return _ok({"trial": safe})

    def cancel_trial(self) -> dict[str, Any]:
        self._invalidate_trial()
        return _ok({"state": self.build_view_state()})

    def apply_trial(self, trial_id: str) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                snap, cfg = self._ensure_open_college()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            with self._trial_lock:
                tr = dict(self._trial_state)
            if tr.get("trial_id") != trial_id or tr.get("status") != "ready":
                return _err("STALE_PREVIEW", "当前试算预览已过期或未就绪，请重新试算")

            cur_in_fp = _compute_input_fingerprint(snap, cfg)
            if tr.get("session_token") != self._session_token or tr.get("input_fingerprint") != cur_in_fp:
                self._invalidate_trial()
                return _err("STALE_PREVIEW", "规则或名单已发生变更，旧试算预览已失效，请重新试算")

            kind = tr["kind"]
            payload = tr["payload"]
            old_gext = cfg.group_ext
            new_gext: dict[str, GroupExtDef] = deepcopy(payload["group_ext"])
            for gid, ge in new_gext.items():
                if gid in old_gext:
                    ge.secretary = old_gext[gid].secretary
                    ge.assistant = old_gext[gid].assistant
                    ge.preferred_main_major_id = old_gext[gid].preferred_main_major_id

            if kind == "teacher_groups":
                snap["input"]["groups"] = deepcopy(payload["groups"])
                cfg.group_ext = new_gext
                self._invalidate_audit_and_previews(clear_result=True, clear_undo=True)
                return _ok({"notice": "已应用自动教师分组结果。", "state": self.build_view_state()})

            if kind == "joint_solve":
                snap["input"]["groups"] = deepcopy(payload["groups"])
                cfg.group_ext = new_gext
                assigns: dict[str, str] = dict(payload["assignments"])
                moved = _recompute_moved_from_previous(snap, assigns)
                snap["result"] = {
                    "status": "ok",
                    "assignments": assigns,
                    "moved": moved,
                    "issues": [],
                }
                cfg.last_solve_meta = {
                    "elapsed_ms": payload.get("elapsed_ms"),
                    "search_note": payload.get("search_note", ""),
                }
                # 更换排组基线时清空撤销/重做栈，并要求执行独立检查后才允许保存或导出
                self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
                return _ok(
                    {
                        "notice": "已应用联合自动排组预览（尚未保存），请点击“独立检查”。",
                        "state": self.build_view_state(),
                    }
                )
            return _err("INTERNAL_ERROR", f"未知试算类型：{kind}")

    # ------------------------------------------------------------------
    # 五、独立规则审查、保存新版本（双保险门禁）、历史恢复（防覆盖）、导出与备份
    # ------------------------------------------------------------------

    def run_independent_audit(self) -> dict[str, Any]:
        """独立校验器复核（学院规则校验 + 标准 audit require_optimal=False 双重复核）。"""
        with self._lock:
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")

            result = self._snapshot.get("result")
            if result is None or not isinstance(result.get("assignments"), dict):
                return _err("NO_RESULT", "当前尚未形成正式排组结果，无法执行独立检查")

            if self._is_legacy or self._college_cfg is None:
                rep = std_audit(self._snapshot["input"], result, require_optimal=False)
                passed = rep.exit_code == AUDIT_EXIT_PASS
                self._audit_passed = passed
                self._audit_fingerprint = (
                    _compute_state_fingerprint(self._snapshot, None) if passed else ""
                )
                if not passed:
                    errs = [f.message for f in rep.errors()]
                    return _err("AUDIT_FAILED", errs[0] if errs else "独立检查未通过", {"findings": errs})
                return _ok({"state": self.build_view_state()})

            validation = validate_college_assignment(
                self._college_cfg,
                self._snapshot["input"]["groups"],
                self._snapshot["input"]["students"],
                result["assignments"],
            )
            self._last_validation = validation
            if not validation["ok"]:
                self._audit_passed = False
                self._audit_fingerprint = ""
                errs = [f["message"] for f in validation["findings"] if f["severity"] == "error"]
                return _err(
                    "AUDIT_FAILED",
                    errs[0] if errs else "独立学院规则校验未通过",
                    {"findings": validation["findings"]},
                )

            std_rep = std_audit(self._snapshot["input"], result, require_optimal=False)
            if std_rep.exit_code != AUDIT_EXIT_PASS:
                self._audit_passed = False
                self._audit_fingerprint = ""
                errs = [f.message for f in std_rep.errors()]
                return _err("AUDIT_FAILED", errs[0] if errs else "独立标准审计未通过", {"findings": errs})

            self._audit_passed = True
            self._audit_fingerprint = _compute_state_fingerprint(
                self._snapshot, self._college_cfg
            )
            return _ok({"validation": validation, "state": self.build_view_state()})

    def save_revision(
        self,
        *,
        note: str = "",
        target_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """保存新版本（第一阶段核心修复：拦截旧版只读写入 + 拦截不合规/未审查/过期结果落盘）。"""
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")

            # 修复问题二：旧版只读兼容项目在控制器层严格禁止原地保存/追加新版本
            if self._is_legacy:
                return _err(
                    "LEGACY_READ_ONLY",
                    "当前项目为旧版只读兼容格式，禁止原地保存或追加版本；如需编辑保存，请使用“另存为学院项目”并补录专业字段",
                )

            assert self._college_cfg is not None
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            has_result = self._snapshot.get("result") is not None

            # 修复问题一：携带非空 result 时，必须同时满足：
            # 1) 当前状态指纹已通过独立审查；
            # 2) 保存边界实时校验通过全部学院硬规则 + 标准审计（双保险）。
            # 失败时绝不清掉结果、绝不写入磁盘、完整保留内存编辑与撤销栈！
            if has_result:
                if not self._audit_passed or self._audit_fingerprint != cur_fp:
                    return _err(
                        "AUDIT_REQUIRED",
                        "当前排组结果尚未通过最新独立规则检查（或规则/名单变更后审查已失效），禁止保存；请先执行“独立检查”，或明确清空排组结果后再保存草稿",
                    )
                val = validate_college_assignment(
                    self._college_cfg,
                    self._snapshot["input"]["groups"],
                    self._snapshot["input"]["students"],
                    self._snapshot["result"]["assignments"],
                )
                if not val["ok"]:
                    self._audit_passed = False
                    self._audit_fingerprint = ""
                    self._last_validation = val
                    first_err = next(
                        (f["message"] for f in val["findings"] if f["severity"] == "error"),
                        "排组结果不符合当前规则",
                    )
                    return _err(
                        "RULE_VIOLATION",
                        f"保存被拒绝（排组结果违反当前学院规则）：{first_err}",
                        {"findings": val["findings"]},
                    )
                std_rep = std_audit(self._snapshot["input"], self._snapshot["result"], require_optimal=False)
                if std_rep.exit_code != AUDIT_EXIT_PASS:
                    self._audit_passed = False
                    self._audit_fingerprint = ""
                    errs = [f.message for f in std_rep.errors()]
                    return _err("RULE_VIOLATION", f"保存被拒绝：{errs[0] if errs else '标准审计未通过'}")

            is_draft = self._is_draft
            snap_copy = deepcopy(self._snapshot)
            cfg_copy = deepcopy(self._college_cfg)
            cur_path = self._project_path
            cur_base_rev = self._base_rev
            cur_token = self._session_token
            cur_epoch = self._transition_epoch

        save_path = Path(target_path) if target_path is not None else cur_path
        if is_draft and save_path is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定项目保存路径")
            default_name = f"{snap_copy['meta']['title']}.defense"
            picked = self._dialog_provider.choose_save_defense(default_name)
            if not picked:
                return _ok({"cancelled": True})
            save_path = Path(picked)

        assert save_path is not None
        with self._lock:
            self._write_in_progress = True
        try:
            if is_draft:
                res = create_college_project(
                    save_path,
                    snap_copy,
                    cfg_copy,
                    note=note.strip() or "初始版本",
                )
            else:
                assert cur_base_rev is not None
                res = save_college_revision(
                    save_path,
                    snap_copy,
                    cfg_copy,
                    base_rev=cur_base_rev,
                    note=note.strip() or f"第 {cur_base_rev + 1} 版保存",
                )
        except Exception as exc:
            code, msg = _map_store_error(exc)
            # 保存失败时绝不清空撤销栈与本地编辑
            return _err(code, msg)
        finally:
            with self._lock:
                self._write_in_progress = False

        with self._lock:
            if self._session_token != cur_token or self._transition_epoch != cur_epoch:
                return _ok({"persisted": True, "applied_to_workspace": False})
            self._is_draft = False
            self._project_path = save_path
            self._project_id = str(res["project_id"])
            self._base_rev = int(res["rev"])
            # 保存成功后更新基线并清空撤销/重做栈（按 ROUND-05.md 规范）
            if _compute_state_fingerprint(self._snapshot, self._college_cfg) == cur_fp:
                self._saved_baseline_fp = cur_fp
                r_obj = self._snapshot.get("result")
                self._saved_baseline_assignments = (
                    {str(k): str(v) for k, v in r_obj["assignments"].items()}
                    if isinstance(r_obj, dict) and isinstance(r_obj.get("assignments"), dict)
                    else {}
                )
                self._dirty = False
                self._clear_undo_redo()
            return _ok({"rev": res["rev"], "state": self.build_view_state()})

    def restore_revision(self, source_rev: int, *, force: bool = False) -> dict[str, Any]:
        """恢复历史版本为新版本（第一阶段修复：禁止旧版只读写回 + 保护未保存编辑）。"""
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._is_draft or self._project_path is None or self._base_rev is None:
                return _err("INVALID_INPUT", "当前草稿尚未保存，无法恢复历史版本")
            if self._is_legacy:
                return _err("LEGACY_READ_ONLY", "旧版只读兼容项目禁止原地恢复写回，请先另存为学院项目")
            try:
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            path = self._project_path
            base_rev = self._base_rev
            self._write_in_progress = True

        try:
            res = restore_college_revision(path, int(source_rev), base_rev=base_rev)
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        finally:
            with self._lock:
                self._write_in_progress = False

        return self.open_project_path(path, rev=res["rev"], force=True)

    def compare_revisions(self, old_rev: int, new_rev: int) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._is_draft or self._project_path is None:
                return _err("INVALID_INPUT", "项目尚未保存，无法对比历史版本")
            path = self._project_path
        try:
            old_data = read_college_revision(path, rev=int(old_rev))["snapshot"]
            new_data = read_college_revision(path, rev=int(new_rev))["snapshot"]
            text = format_history_diff_report(old_data, new_data)
            return _ok({"report_text": text})
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)

    def backup_project_file(self, output_path: str | Path | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._is_draft or self._project_path is None:
                return _err("INVALID_INPUT", "请先保存项目后再执行备份")
            src_path = self._project_path

        out_p = output_path
        if out_p is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定备份路径")
            out_p = self._dialog_provider.choose_save_defense(f"{src_path.stem}-备份.defense")
            if not out_p:
                return _ok({"cancelled": True})

        try:
            info = backup_project(src_path, out_p)
            verify_college_project(out_p)
            return _ok({"backup": info})
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)

    def export_excel(self, output_path: str | Path | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            if self._manual_previews:
                return _err("PENDING_PREVIEW", "当前存在尚未确认的手动换组预览，请先确认或取消后再导出")
            if self._snapshot.get("result") is None:
                return _err("NO_RESULT", "当前尚未形成正式排组结果，禁止导出")
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            if not self._audit_passed or self._audit_fingerprint != cur_fp:
                return _err("AUDIT_REQUIRED", "请先点击“独立检查”并通过校验后再导出核对表")
            snap_copy = deepcopy(self._snapshot)
            cfg_copy = deepcopy(self._college_cfg)
            is_legacy = self._is_legacy

        out_p = output_path
        if out_p is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定 Excel 导出路径")
            out_p = self._dialog_provider.choose_save_excel(
                f"{snap_copy['meta']['title']}-核对表.xlsx"
            )
            if not out_p:
                return _ok({"cancelled": True})

        try:
            if is_legacy or cfg_copy is None:
                from audit.model import parse_input
                from audit.xlsx_export import export_xlsx

                inst = parse_input(snap_copy["input"])
                export_xlsx(str(out_p), inst, snap_copy["result"]["assignments"])
                return _ok({"export": {"output_path": str(out_p), "student_rows": len(snap_copy["input"]["students"])}})
            info = export_college_excel(
                out_p,
                title=snap_copy["meta"]["title"],
                groups=snap_copy["input"]["groups"],
                students=snap_copy["input"]["students"],
                assignments=snap_copy["result"]["assignments"],
                config=cfg_copy,
            )
            return _ok({"export": info})
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)

    def close_project(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
                self._check_dirty_guard(force)
            except ServiceError as exc:
                return _err(exc.code.value, exc.message)

            self._transition_epoch += 1
            self._is_open = False
            self._is_draft = True
            self._is_legacy = False
            self._session_token = ""
            self._project_path = None
            self._project_id = None
            self._base_rev = None
            self._dirty = False
            self._saved_baseline_fp = ""
            self._saved_baseline_assignments = {}
            self._snapshot = None
            self._college_cfg = None
            self._audit_passed = False
            self._audit_fingerprint = ""
            self._last_validation = None
            self._clear_undo_redo()
            self._clear_manual_previews()
            self._invalidate_trial()
            return _ok({"state": self.build_view_state()})

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return _ok({"state": self.build_view_state()})

    # ------------------------------------------------------------------
    # 六、安全视图模型构建
    # ------------------------------------------------------------------

    def build_view_state(self) -> dict[str, Any]:
        if not self._is_open or self._snapshot is None:
            return {
                "is_open": False,
                "status": {
                    "dirty": False,
                    "is_draft": True,
                    "is_legacy": False,
                    "can_close_without_prompt": True,
                    "audit_passed": False,
                    "can_export_excel": False,
                    "can_save": False,
                    "conflict_count": 0,
                },
                "manual": {
                    "can_manual_adjust": False,
                    "disabled_reason": "",
                    "can_undo": False,
                    "can_redo": False,
                    "undo_count": 0,
                    "redo_count": 0,
                    "has_pending_preview": False,
                    "state_fingerprint": "",
                    "net_changed_from_saved": 0,
                },
                "groups": [],
                "students": [],
                "history": [],
                "college": None,
            }

        snap = self._snapshot
        meta = snap["meta"]
        raw_groups = snap["input"]["groups"]
        raw_students = snap["input"]["students"]
        raw_prev = snap["input"].get("previous") or {}
        raw_result = snap.get("result")

        if isinstance(raw_result, dict) and isinstance(raw_result.get("assignments"), dict):
            assignment_mode = "official"
            active_map: dict[str, str] = {str(k): str(v) for k, v in raw_result["assignments"].items()}
        elif raw_prev:
            assignment_mode = "previous_pending"
            active_map = {str(k): str(v) for k, v in raw_prev.items()}
        else:
            assignment_mode = "unassigned"
            active_map = {}

        cur_fp = _compute_state_fingerprint(snap, self._college_cfg)
        audit_valid = bool(self._audit_passed and self._audit_fingerprint == cur_fp)
        has_pending_preview = bool(self._manual_previews)
        can_manual, manual_reason = self._check_manual_adjust_ready()

        # 保存门禁可见状态：旧版只读禁原地保存；有结果时必须审查通过才允许保存
        can_save = (not self._is_legacy) and (
            (raw_result is None) or audit_valid
        )
        can_export = (
            audit_valid
            and assignment_mode == "official"
            and (not has_pending_preview)
        )

        history_list: list[dict[str, Any]] = []
        if not self._is_draft and self._project_path is not None and self._project_path.exists():
            try:
                history_list = list_history(self._project_path)
            except Exception:
                history_list = []

        college_view: dict[str, Any] | None = None
        group_views: list[dict[str, Any]] = []
        student_views: list[dict[str, Any]] = []
        all_conflicts: list[dict[str, Any]] = []

        if not self._is_legacy and self._college_cfg is not None:
            cfg = self._college_cfg
            major_map = cfg.major_map()
            teacher_map = cfg.teacher_map()
            constraint_analysis = analyze_teacher_constraints(cfg, len(raw_groups))
            teacher_group_check = validate_teacher_groups(cfg, raw_groups)

            live_validation = None
            if assignment_mode != "unassigned" and active_map:
                live_validation = validate_college_assignment(cfg, raw_groups, raw_students, active_map)
            elif self._last_validation is not None:
                live_validation = self._last_validation

            N = len(raw_students)
            G = len(raw_groups)
            theoretical_min_diff = 0 if (G == 0 or N % G == 0) else 1

            counts_by_g = Counter(active_map.values())
            for g in raw_groups:
                gid = str(g["id"])
                gext = cfg.group_ext.get(gid) or GroupExtDef(group_id=gid)
                chair_id = gext.chair_id or ""
                chair_t = teacher_map.get(chair_id)
                mem_objs = [
                    {"id": mid, "name": teacher_map[mid].name if mid in teacher_map else mid}
                    for mid in gext.member_ids
                ]
                gr_report = (
                    live_validation["group_reports"].get(gid)
                    if live_validation and "group_reports" in live_validation
                    else None
                )
                if live_validation:
                    g_findings = [
                        f for f in live_validation["findings"] if f.get("group_id") == gid and f.get("severity") == "error"
                    ]
                else:
                    g_findings = [
                        f.to_dict() for f in teacher_group_check["findings"] if f.group_id == gid and f.severity == "error"
                    ]
                all_conflicts.extend(g_findings)
                mm = gr_report["major_match"] if gr_report else None
                group_views.append(
                    {
                        "id": gid,
                        "room": str(g["room"]),
                        "capacity": int(g["capacity"]),
                        "count": int(counts_by_g.get(gid, 0)),
                        "teachers": [str(t) for t in g.get("teachers", [])],
                        "chair_id": chair_id,
                        "chair_name": chair_t.name if chair_t else chair_id,
                        "members": mem_objs,
                        "secretary": gext.secretary,
                        "assistant": gext.assistant,
                        "preferred_main_major_id": gext.preferred_main_major_id,
                        "main_major_id": mm["main_major_id"] if mm else None,
                        "main_major_name": mm["main_major_name"] if mm else "",
                        "main_major_tie": bool(mm["main_major_tie"]) if mm else False,
                        "tied_major_ids": list(mm["tied_major_ids"]) if mm else [],
                        "student_major_counts": mm["student_major_counts"] if mm else {},
                        "teacher_matches": mm["teacher_matches"] if mm else [],
                        "borrow_notes": mm["borrow_notes"] if mm else [],
                        "conflict_count": len(g_findings),
                        "conflict_label": g_findings[0]["message"][:16] if g_findings else "",
                        "conflicts": g_findings,
                    }
                )

            if live_validation:
                for f in live_validation["findings"]:
                    if f.get("severity") == "error" and not f.get("group_id"):
                        all_conflicts.append(f)
            else:
                for f in constraint_analysis["findings"]:
                    if f.severity == "error":
                        all_conflicts.append(f.to_dict())

            stu_conflicts_by_sid: dict[str, list[dict[str, Any]]] = {}
            if live_validation:
                for f in live_validation["findings"]:
                    sid_f = f.get("student_id")
                    if sid_f and f.get("severity") == "error":
                        stu_conflicts_by_sid.setdefault(sid_f, []).append(f)

            for s in raw_students:
                sid = str(s["id"])
                sext = cfg.student_ext.get(sid)
                mid = sext.major_id if sext else ""
                m_obj = major_map.get(mid)
                adv_id = str(s["advisor"])
                adv_t = teacher_map.get(adv_id)
                sc_list = stu_conflicts_by_sid.get(sid, [])
                student_views.append(
                    {
                        "id": sid,
                        "name": str(s["name"]),
                        "class_name": sext.class_name if sext else "",
                        "major_id": mid,
                        "major_name": m_obj.name if m_obj else "",
                        "advisor": adv_id,
                        "advisor_name": adv_t.name if adv_t else adv_id,
                        "locked": s.get("locked"),
                        "group_id": active_map.get(sid, ""),
                        "has_conflict": len(sc_list) > 0,
                        "conflict_label": sc_list[0]["code"] if sc_list else "",
                        "conflict_reason": sc_list[0]["message"] if sc_list else "",
                    }
                )

            majors_view = []
            for m in cfg.majors:
                allowed_details = []
                for idx_a, am_id in enumerate(m.allowed_teacher_majors):
                    am_obj = major_map.get(am_id)
                    if am_obj is None:
                        continue
                    is_mutual = am_id != m.major_id and m.major_id in am_obj.allowed_teacher_majors
                    allowed_details.append(
                        {
                            "major_id": am_id,
                            "name": am_obj.name,
                            "short_name": am_obj.short_name,
                            "enabled": am_obj.enabled,
                            "rank": idx_a + 1,
                            "direction": "self" if am_id == m.major_id else ("two_way" if is_mutual else "one_way"),
                        }
                    )
                majors_view.append(
                    {
                        "major_id": m.major_id,
                        "name": m.name,
                        "short_name": m.short_name,
                        "aliases": list(m.aliases),
                        "enabled": m.enabled,
                        "allowed_teacher_majors": list(m.allowed_teacher_majors),
                        "allowed_details": allowed_details,
                    }
                )

            teachers_view = [
                {
                    "id": t.id,
                    "name": t.name,
                    "major_ids": list(t.major_ids),
                    "major_names": [major_map[m].name if m in major_map else m for m in t.major_ids],
                    "title": t.title,
                    "can_chair": t.can_chair,
                    "status": t.status,
                }
                for t in cfg.teachers
            ]
            constraints_view = [
                {
                    "constraint_id": c.constraint_id,
                    "kind": c.kind,
                    "teacher_ids": list(c.teacher_ids),
                    "teacher_labels": [
                        f"{teacher_map[tid].name}（{tid}）" if tid in teacher_map else tid
                        for tid in c.teacher_ids
                    ],
                    "note": c.note,
                }
                for c in cfg.constraints
            ]

            formal_cnt = sum(1 for t in cfg.teachers if t.status == "formal")
            reserve_cnt = sum(1 for t in cfg.teachers if t.status == "reserve")
            chair_cnt = len(constraint_analysis["eligible_chair_ids"])

            college_view = {
                "majors": majors_view,
                "teachers": teachers_view,
                "constraints": constraints_view,
                "constraint_ok": constraint_analysis["ok"],
                "constraint_findings": [f.to_dict() for f in constraint_analysis["findings"]],
                "teacher_stats": {
                    "formal_count": formal_cnt,
                    "required_formal": len(raw_groups) * 3,
                    "reserve_count": reserve_cnt,
                    "eligible_chair_count": chair_cnt,
                    "required_chairs": len(raw_groups),
                },
                "rule_settings": {
                    "max_size_diff": cfg.rule_settings.max_size_diff,
                    "theoretical_min_diff": theoretical_min_diff,
                },
                "history_link": {
                    "checked": cfg.history_link.checked,
                    "source_label": cfg.history_link.source_label,
                    "source_stage": cfg.history_link.source_stage,
                    "source_round": cfg.history_link.source_round,
                    "mapped_count": len(cfg.history_link.chair_by_student),
                },
                "metrics": live_validation["metrics"] if live_validation else None,
                "last_solve_meta": cfg.last_solve_meta,
            }
        else:
            counts_by_g = Counter(active_map.values())
            g_teachers = {str(g["id"]): set(str(t) for t in g.get("teachers", [])) for g in raw_groups}
            stu_c_map: dict[str, str] = {}
            grp_c_map: dict[str, list[dict[str, Any]]] = {str(g["id"]): [] for g in raw_groups}
            for s in raw_students:
                sid = str(s["id"])
                gid = active_map.get(sid, "")
                if gid and str(s["advisor"]) in g_teachers.get(gid, set()):
                    reason = f"{s['name']}（{sid}）的指导教师 {s['advisor']} 是 {gid} 评委，需要回避"
                    stu_c_map[sid] = reason
                    item = {"severity": "error", "code": "ADVISOR_CONFLICT", "group_id": gid, "student_id": sid, "message": reason}
                    grp_c_map[gid].append(item)
                    all_conflicts.append(item)
                student_views.append(
                    {
                        "id": sid,
                        "name": str(s["name"]),
                        "class_name": "",
                        "major_id": "",
                        "major_name": "",
                        "advisor": str(s["advisor"]),
                        "advisor_name": str(s["advisor"]),
                        "locked": s.get("locked"),
                        "group_id": gid,
                        "has_conflict": sid in stu_c_map,
                        "conflict_label": "导师同组" if sid in stu_c_map else "",
                        "conflict_reason": stu_c_map.get(sid, ""),
                    }
                )
            for g in raw_groups:
                gid = str(g["id"])
                c_list = grp_c_map.get(gid, [])
                group_views.append(
                    {
                        "id": gid,
                        "room": str(g["room"]),
                        "capacity": int(g["capacity"]),
                        "count": int(counts_by_g.get(gid, 0)),
                        "teachers": [str(t) for t in g.get("teachers", [])],
                        "chair_id": "",
                        "chair_name": "",
                        "members": [],
                        "secretary": "",
                        "assistant": "",
                        "main_major_name": "",
                        "conflict_count": len(c_list),
                        "conflict_label": "导师同组" if c_list else "",
                        "conflicts": c_list,
                    }
                )

        net_changed = (
            sum(
                1
                for k, v in active_map.items()
                if self._saved_baseline_assignments.get(k) != v
            )
            if self._saved_baseline_assignments and assignment_mode == "official"
            else 0
        )

        return {
            "is_open": True,
            "meta": meta,
            "filename": self._project_path.name if self._project_path else "",
            "base_rev": self._base_rev,
            "assignment_mode": assignment_mode,
            "has_major_field": any(bool(s["major_name"]) for s in student_views),
            "has_class_field": any(bool(s["class_name"]) for s in student_views),
            "status": {
                "dirty": self._dirty,
                "is_draft": self._is_draft,
                "is_legacy": self._is_legacy,
                "can_close_without_prompt": not self._dirty,
                "audit_passed": audit_valid,
                "can_save": can_save,
                "can_export_excel": can_export,
                "conflict_count": len(all_conflicts),
            },
            "manual": {
                "can_manual_adjust": can_manual,
                "disabled_reason": manual_reason,
                "can_undo": len(self._undo_stack) > 0,
                "can_redo": len(self._redo_stack) > 0,
                "undo_count": len(self._undo_stack),
                "redo_count": len(self._redo_stack),
                "last_undo_label": self._undo_stack[-1].label if self._undo_stack else "",
                "last_redo_label": self._redo_stack[-1].label if self._redo_stack else "",
                "has_pending_preview": has_pending_preview,
                "state_fingerprint": cur_fp,
                "net_changed_from_saved": net_changed,
                "moved_from_previous_count": (
                    len(raw_result.get("moved", [])) if isinstance(raw_result, dict) else 0
                ),
            },
            "conflicts": all_conflicts,
            "groups": group_views,
            "students": student_views,
            "history": history_list,
            "college": college_view,
        }
