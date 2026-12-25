"""第八轮 P0 C：多项目完整交接包、只读完整性验证与换机恢复。

核心安全与一致性保证（严格对齐 docs/ROUND-08.md P0 C、ROUND-08-START.md 与 ACCEPTANCE.md 05–08/12–15）：
1. 默认目录结构：
   - manifest.json（格式版本、兼容版本、相对路径、项目编号、届别/阶段/次数、最新版本、版本数、
     结果批次数、父版本关联、异常旧历史标记、大小与 SHA-256；绝不放姓名、学号、备注或绝对路径）
   - projects/<project_id>.defense（按内部编号命名）
   - 交接说明.txt（中文离线说明与清点摘要，不含任何个人隐私）
2. 交接导出采用独立隐藏临时目录 + SQLite 一致性在线备份（backup_project）：
   - 深度回读核验每一版的 revisions、college_ext_revisions 与全部第七轮 result_flow_revisions
     （原始意见、教师确认、公开授权、下轮决定与父子项目关联），绝不只比对人数与分组；
   - 区分合法旧版（legacy）与学院项目缺失扩展表记录；
   - 含不合规旧历史的项目原样保留并在 manifest 中明确标记 has_invalid_history / invalid_history_revs，
     绝不因此变成合规结果或绕过既有恢复/导出拦截；
   - 发布前获取跨进程锁二次复核每个源项目的身份、最新分组版本与结果批次，一旦中途被另一窗口修改、
     取消、磁盘空间不足、目标同名或异常中断，立即销毁临时目录，绝不发布半套成品，不动原件与既有目标。
3. 换机恢复：
   - 先完整只读校验交接目录（拦截路径穿越/绝对路径、文件缺失、SHA-256 损坏、版本断层、未知格式、重复目标）；
   - 恢复到全新工作目录（绝不直接编辑备份介质），先落盘临时目录复查全部版本与结果批次后原子落盘并登记；
   - 保留原 project_id、全部历史版本与结果批次；遇到工作目录同编号副本拒绝覆盖、拒绝自动合并；
   - 父子关系严格按 project_id 重连，完全不依赖旧电脑路径；恢复中断绝不污染现有本机索引。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Any
import uuid

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from audit.checker import EXIT_PASS as AUDIT_EXIT_PASS, audit as std_audit  # noqa: E402
from project_store import backup_project  # noqa: E402
from project_store.db import (  # noqa: E402
    inspect_and_validate_db,
    open_readonly,
    publish_temp_file_exclusive,
)
from project_store.errors import PathExistsError  # noqa: E402
from project_store.schema import compute_sha256, parse_json_strict, validate_snapshot  # noqa: E402

from ..college_rules.models import STAGE_LABELS, CollegeRulesConfig  # noqa: E402
from ..college_rules.storage import _has_college_ext_table, verify_college_project  # noqa: E402
from ..college_rules.validator import validate_college_assignment  # noqa: E402
from ..results_flow.storage import (  # noqa: E402
    has_result_flow_table,
    project_cross_process_lock,
    verify_result_flow_table,
)
from .registry import ArchiveProjectRegistry

HANDOVER_FORMAT_TAG = "defense_handover_bundle"
HANDOVER_SCHEMA_VERSION = 1
SUPPORTED_HANDOVER_VERSIONS = frozenset({1})
APP_COMPAT_VERSION = "round-08"
PRIVACY_NOTICE_TEXT = "包含历届个人信息、成绩和内部意见，文件未加密"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _deep_inspect_defense_db(path: Path) -> dict[str, Any]:
    """深度只读核验 .defense 全部版本连续性、学院扩展、第七轮结果批次及历史合规性。"""
    verify_college_project(path)
    conn = open_readonly(path)
    try:
        meta = inspect_and_validate_db(conn, path)
        rev_rows = conn.execute(
            """
            SELECT rev, created_at, title, student_count, group_count, has_result,
                   restored_from_rev, payload_json, payload_sha256
            FROM revisions
            ORDER BY rev ASC
            """
        ).fetchall()
        if not rev_rows:
            raise ValueError("项目不包含任何版本记录")

        revs = [int(r[0]) for r in rev_rows]
        expected_revs = list(range(1, len(rev_rows) + 1))
        if revs != expected_revs:
            raise ValueError(f"历史版本号不连续：实际 {revs}，预期 {expected_revs}")

        has_ext_tbl = _has_college_ext_table(conn)
        ext_map: dict[int, tuple[int, str, str]] = {}
        if has_ext_tbl:
            for er in conn.execute(
                "SELECT rev, ext_schema_version, payload_json, payload_sha256 FROM college_ext_revisions ORDER BY rev ASC"
            ).fetchall():
                r_num, ev, ej, esha = int(er[0]), int(er[1]), str(er[2]), str(er[3])
                if compute_sha256(ej) != esha:
                    raise ValueError(f"第 {r_num} 版学院扩展 SHA-256 校验失败")
                ext_map[r_num] = (ev, ej, esha)
            # 区分合法旧版（无扩展表）与学院项目缺扩展记录（表存在但缺某版记录）
            if len(ext_map) > 0:
                missing_ext_revs = [r for r in revs if r not in ext_map]
                if missing_ext_revs:
                    raise ValueError(f"学院项目缺失历史扩展配置版本：{missing_ext_revs}")

        is_legacy = not has_ext_tbl or len(ext_map) == 0

        # 逐版核验快照内容与历史合规性（不合规旧历史原样保留并显式标记）
        rev_digests: dict[int, str] = {}
        ext_digests: dict[int, str] = {}
        invalid_history_revs: list[int] = []
        latest_lineage: dict[str, Any] | None = None

        for row in rev_rows:
            r_num = int(row[0])
            p_json = str(row[7])
            p_sha = str(row[8])
            if compute_sha256(p_json) != p_sha:
                raise ValueError(f"第 {r_num} 版快照 SHA-256 校验失败")
            parsed_snap = parse_json_strict(p_json)
            validate_snapshot(parsed_snap)
            rev_digests[r_num] = p_sha

            if not is_legacy:
                _, e_json, e_sha = ext_map[r_num]
                ext_digests[r_num] = e_sha
                cfg = CollegeRulesConfig.from_dict(parse_json_strict(e_json))
                if r_num == revs[-1] and isinstance(cfg.lineage, dict):
                    latest_lineage = dict(cfg.lineage)
                res_obj = parsed_snap.get("result")
                if res_obj is not None:
                    val = validate_college_assignment(
                        cfg,
                        parsed_snap["input"]["groups"],
                        parsed_snap["input"]["students"],
                        res_obj.get("assignments", {}),
                    )
                    std_rep = std_audit(parsed_snap["input"], res_obj, require_optimal=False)
                    if (not val["ok"]) or (std_rep.exit_code != AUDIT_EXIT_PASS):
                        invalid_history_revs.append(r_num)

        # 核验全部第七轮结果批次（原始意见、确认、授权、下轮决定与外键关联）
        rf_info = verify_result_flow_table(conn)
        result_batch_digests: dict[int, tuple[int, str]] = {}
        latest_result_batch_rev = 0
        latest_result_batch_sha = ""
        if rf_info["has_table"]:
            b_rows = conn.execute(
                """
                SELECT batch_rev, bound_grouping_rev, payload_json, payload_sha256
                FROM result_flow_revisions
                ORDER BY batch_rev ASC
                """
            ).fetchall()
            for br in b_rows:
                b_num, g_num, bp_json, bp_sha = int(br[0]), int(br[1]), str(br[2]), str(br[3])
                if g_num not in rev_digests:
                    raise ValueError(f"结果批次第 {b_num} 版绑定了不存在的分组版本第 {g_num} 版")
                if compute_sha256(bp_json) != bp_sha:
                    raise ValueError(f"结果批次第 {b_num} 版 SHA-256 校验失败")
                result_batch_digests[b_num] = (g_num, bp_sha)
            if b_rows:
                latest_result_batch_rev = int(b_rows[-1][0])
                latest_result_batch_sha = str(b_rows[-1][3])

        parent_project_id = str((latest_lineage or {}).get("parent_project_id") or "")
        parent_grouping_rev = (latest_lineage or {}).get("parent_grouping_rev")
        parent_result_batch_rev = (latest_lineage or {}).get("parent_result_batch_rev")

        return {
            "project_id": str(meta.project_id),
            "cohort": int(meta.cohort),
            "stage": str(meta.stage),
            "round": int(meta.round_num),
            "latest_rev": revs[-1],
            "rev_count": len(revs),
            "is_legacy": is_legacy,
            "has_result_flow": bool(rf_info["has_table"] and len(result_batch_digests) > 0),
            "result_batch_count": len(result_batch_digests),
            "latest_result_batch_rev": latest_result_batch_rev,
            "latest_result_batch_sha": latest_result_batch_sha,
            "parent_project_id": parent_project_id,
            "parent_grouping_rev": int(parent_grouping_rev) if isinstance(parent_grouping_rev, int) else None,
            "parent_result_batch_rev": int(parent_result_batch_rev) if isinstance(parent_result_batch_rev, int) else None,
            "has_invalid_history": len(invalid_history_revs) > 0,
            "invalid_history_revs": invalid_history_revs,
            "rev_digests": rev_digests,
            "ext_digests": ext_digests,
            "result_batch_digests": result_batch_digests,
        }
    finally:
        conn.close()


def _assert_copy_matches_source(src_deep: dict[str, Any], copy_deep: dict[str, Any]) -> None:
    """逐版本、逐扩展、逐结果批次严格比对备份副本与源项目，绝不只比对人数与分组。"""
    if src_deep["project_id"] != copy_deep["project_id"]:
        raise ValueError("备份副本 project_id 与源项目不一致")
    if src_deep["rev_digests"] != copy_deep["rev_digests"]:
        raise ValueError("备份副本历史分组版本快照哈希与源项目不一致")
    if src_deep["ext_digests"] != copy_deep["ext_digests"]:
        raise ValueError("备份副本学院扩展配置快照哈希与源项目不一致")
    if src_deep["result_batch_digests"] != copy_deep["result_batch_digests"]:
        raise ValueError("备份副本第七轮结果批次（原始意见/确认/授权/下轮决定）与源项目不一致")
    if (
        src_deep["parent_project_id"] != copy_deep["parent_project_id"]
        or src_deep["parent_grouping_rev"] != copy_deep["parent_grouping_rev"]
    ):
        raise ValueError("备份副本父子项目关联与源项目不一致")


def _safe_relative_bundle_path(bundle_root: Path, rel_path: str) -> Path:
    """严格拦截绝对路径与路径穿越（..），确保目标始终严格位于交接目录内部。"""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("清单中的相对路径为空")
    rp = Path(rel_path)
    if rp.is_absolute() or rel_path.startswith(("/", "\\")) or ":" in rel_path.split("/")[0]:
        raise ValueError(f"交接清单包含禁止的绝对路径：{rel_path}")
    if ".." in rp.parts:
        raise ValueError(f"交接清单包含越界路径（..）：{rel_path}")
    resolved_root = bundle_root.resolve()
    resolved_target = (resolved_root / rp).resolve()
    if resolved_root not in resolved_target.parents:
        raise ValueError(f"路径越出交接目录范围：{rel_path}")
    return resolved_target


def _build_handover_readme_text(manifest: dict[str, Any]) -> str:
    lines = [
        "经管学院毕业论文答辩管理系统 — 离线完整交接说明",
        "=" * 56,
        f"交接创建时间（UTC）：{manifest['created_at']}",
        f"交接格式版本：v{manifest['bundle_schema_version']}（兼容版本：{manifest['app_compat_version']}）",
        f"安全提醒：{PRIVACY_NOTICE_TEXT}，请使用线下 U 盘/移动硬盘交接并妥善保管。",
        f"校验说明：manifest.json 中的 SHA-256 摘要用于发现文件损坏或缺失，不代表文件已加密。",
        "",
        f"本次交接项目共 {len(manifest['projects'])} 个：",
    ]
    for idx, p in enumerate(manifest["projects"], start=1):
        st_cn = STAGE_LABELS.get(p["stage"], p["stage"])
        extra = []
        if p.get("is_legacy"):
            extra.append("旧版只读格式")
        if p.get("result_batch_count", 0) > 0:
            extra.append(f"含第7轮结果批次 {p['result_batch_count']} 批")
        if p.get("parent_project_id"):
            extra.append(f"关联父项目 {p['parent_project_id'][:8]}… 第{p.get('parent_grouping_rev')}版")
        if p.get("has_invalid_history"):
            extra.append(f"含不合规旧历史版本 {p['invalid_history_revs']}（原样保留，不可直接恢复为合规新版）")
        lines.append(
            f"  {idx}. [{p['cohort']}届 第{p['round']}次{st_cn}] 编号 {p['project_id']} · "
            f"共 {p['rev_count']} 版（最新第 {p['latest_rev']} 版） · 文件 {p['relative_path']}"
            + (f"（{'；'.join(extra)}）" if extra else "")
        )
    lines.extend(
        [
            "",
            "换机接手步骤（无需联网、无需命令行）：",
            "  1. 在新电脑上打开“答辩管理”软件，进入左侧“历届项目”；",
            "  2. 点击“换机恢复”，选择本交接目录，软件会自动核验所有文件完整性；",
            "  3. 选择本机全新的工作目录保存恢复副本（不要直接打开或修改 U 盘里的交接文件）；",
            "  4. 恢复完成后即可拔出 U 盘，在“历届项目”中按届别查找往届记录，或通过“新建项目 → 沿用上届”开启新一届。",
        ]
    )
    return "\n".join(lines) + "\n"


def export_handover_bundle(
    source_paths: list[str | Path],
    output_dir: str | Path,
    *,
    confirm_unencrypted_privacy: bool = False,
    _before_publish_hook: Any = None,
    _per_project_hook: Any = None,
) -> dict[str, Any]:
    """在独立临时目录中执行 SQLite 一致性备份与全版本/全结果批次深度校验，全部通过后独占发布交接目录。"""
    if not confirm_unencrypted_privacy:
        return {
            "ok": False,
            "error_code": "PRIVACY_CONFIRM_REQUIRED",
            "message": f"完整交接{PRIVACY_NOTICE_TEXT}，请先明确勾选确认后再执行交接导出。",
        }
    if not source_paths:
        return {
            "ok": False,
            "error_code": "EMPTY_SELECTION",
            "message": "请至少选择 1 个已保存的 .defense 项目进行完整交接。",
        }

    target_dir = Path(output_dir)
    if target_dir.exists():
        if target_dir.is_file():
            return {"ok": False, "error_code": "PATH_EXISTS", "message": f"目标路径已是文件，拒绝覆盖：{target_dir}"}
        if any(target_dir.iterdir()):
            return {"ok": False, "error_code": "TARGET_DIR_NOT_EMPTY", "message": f"目标交接目录非空，拒绝覆盖：{target_dir}"}

    # 锁定选择时的源项目列表并校验无重复 project_id
    resolved_sources = [Path(p).resolve() for p in source_paths]
    locked_snapshots: list[tuple[Path, dict[str, Any]]] = []
    seen_pids: set[str] = set()
    for sp in resolved_sources:
        if not sp.is_file():
            return {"ok": False, "error_code": "SOURCE_MISSING", "message": f"源项目文件不存在：{sp}"}
        with project_cross_process_lock(sp):
            try:
                deep = _deep_inspect_defense_db(sp)
            except Exception as exc:
                return {
                    "ok": False,
                    "error_code": "SOURCE_INVALID",
                    "message": f"源项目校验失败（{sp.name}）：{exc}",
                    "failed_project": str(sp),
                }
        if deep["project_id"] in seen_pids:
            return {
                "ok": False,
                "error_code": "DUPLICATE_PROJECT_ID",
                "message": f"所选列表中包含重复项目编号 {deep['project_id']}（存在同编号副本），请先人工选用其中一份后再交接。",
            }
        seen_pids.add(deep["project_id"])
        locked_snapshots.append((sp, deep))

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = target_dir.parent / f".handover_staging_{uuid.uuid4().hex[:10]}"
    projects_dir = staging_dir / "projects"
    target_existed_empty = target_dir.exists() and target_dir.is_dir() and not any(target_dir.iterdir())

    try:
        projects_dir.mkdir(parents=True, exist_ok=False)
        manifest_projects: list[dict[str, Any]] = []

        for sp, locked_deep in locked_snapshots:
            pid = locked_deep["project_id"]
            rel_path = f"projects/{pid}.defense"
            dst_file = projects_dir / f"{pid}.defense"

            if _per_project_hook is not None:
                _per_project_hook(sp, pid)

            # 在跨进程互斥锁下：复核源项目未变动 + SQLite 一致性备份到临时目录
            with project_cross_process_lock(sp):
                live_deep = _deep_inspect_defense_db(sp)
                if (
                    live_deep["project_id"] != locked_deep["project_id"]
                    or live_deep["latest_rev"] != locked_deep["latest_rev"]
                    or live_deep["rev_digests"] != locked_deep["rev_digests"]
                    or live_deep["result_batch_digests"] != locked_deep["result_batch_digests"]
                ):
                    return {
                        "ok": False,
                        "error_code": "SOURCE_CHANGED_DURING_HANDOVER",
                        "message": f"交接期间源项目（{pid[:8]}…）的版本或结果批次已被其他窗口推进，已中止交接且不发布半成品，请重新核对后重试。",
                        "failed_project_id": pid,
                    }
                backup_project(sp, dst_file)

            # 在临时目录内深度回读校验副本的每一版快照、学院扩展与全部第七轮结果批次
            copy_deep = _deep_inspect_defense_db(dst_file)
            _assert_copy_matches_source(locked_deep, copy_deep)

            f_size = int(dst_file.stat().st_size)
            f_sha = _file_sha256(dst_file)
            # 严格白名单 manifest 条目：绝不放姓名、学号、备注、标题隐私或绝对路径
            manifest_projects.append(
                {
                    "project_id": pid,
                    "relative_path": rel_path,
                    "cohort": locked_deep["cohort"],
                    "stage": locked_deep["stage"],
                    "round": locked_deep["round"],
                    "latest_rev": locked_deep["latest_rev"],
                    "rev_count": locked_deep["rev_count"],
                    "is_legacy": locked_deep["is_legacy"],
                    "has_result_flow": locked_deep["has_result_flow"],
                    "result_batch_count": locked_deep["result_batch_count"],
                    "latest_result_batch_rev": locked_deep["latest_result_batch_rev"],
                    "parent_project_id": locked_deep["parent_project_id"],
                    "parent_grouping_rev": locked_deep["parent_grouping_rev"],
                    "parent_result_batch_rev": locked_deep["parent_result_batch_rev"],
                    "has_invalid_history": locked_deep["has_invalid_history"],
                    "invalid_history_revs": locked_deep["invalid_history_revs"],
                    "size_bytes": f_size,
                    "sha256": f_sha,
                }
            )

        # 检查包内父子完整性提示（仅 B 不带 A 允许交接，但明确标出缺少父项目）
        included_pids = {p["project_id"] for p in manifest_projects}
        missing_parents = [
            {
                "child_project_id": p["project_id"],
                "parent_project_id": p["parent_project_id"],
                "parent_grouping_rev": p["parent_grouping_rev"],
            }
            for p in manifest_projects
            if p["parent_project_id"] and p["parent_project_id"] not in included_pids
        ]

        manifest = {
            "format_tag": HANDOVER_FORMAT_TAG,
            "bundle_schema_version": HANDOVER_SCHEMA_VERSION,
            "app_compat_version": APP_COMPAT_VERSION,
            "created_at": _utc_now_iso(),
            "notice": PRIVACY_NOTICE_TEXT,
            "project_count": len(manifest_projects),
            "projects": manifest_projects,
            "missing_parents_in_bundle": missing_parents,
        }
        (staging_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (staging_dir / "交接说明.txt").write_text(
            _build_handover_readme_text(manifest), encoding="utf-8"
        )

        # 发布前完整只读复查临时目录本身
        pre_ver = verify_handover_bundle(staging_dir)
        if not pre_ver.get("ok"):
            return {
                "ok": False,
                "error_code": "STAGING_VERIFY_FAILED",
                "message": f"交接包发布前自检未通过：{pre_ver.get('message', '')}",
                "details": pre_ver,
            }

        # 发布前钩子（供测试模拟取消/空间不足/并发推进版本/中断）
        if _before_publish_hook is not None:
            _before_publish_hook()

        # 发布前跨进程一致性终审：复核全部源项目在打包窗口期内均未被其他窗口修改
        for sp, locked_deep in locked_snapshots:
            with project_cross_process_lock(sp):
                final_deep = _deep_inspect_defense_db(sp)
                if (
                    final_deep["latest_rev"] != locked_deep["latest_rev"]
                    or final_deep["rev_digests"] != locked_deep["rev_digests"]
                    or final_deep["result_batch_digests"] != locked_deep["result_batch_digests"]
                ):
                    return {
                        "ok": False,
                        "error_code": "SOURCE_CHANGED_DURING_HANDOVER",
                        "message": f"交接发布前检测到源项目（{locked_deep['project_id'][:8]}…）已被其他窗口更新，已中止发布并清理临时目录。",
                        "failed_project_id": locked_deep["project_id"],
                    }

        if target_dir.exists():
            if target_dir.is_file() or any(target_dir.iterdir()):
                return {"ok": False, "error_code": "TARGET_DIR_NOT_EMPTY", "message": f"发布前目标目录已非空，拒绝覆盖：{target_dir}"}
            if target_existed_empty:
                target_dir.rmdir()

        os.rename(str(staging_dir), str(target_dir))
        staging_dir = None
    except OSError as exc:
        return {
            "ok": False,
            "error_code": "HANDOVER_IO_ERROR",
            "message": f"交接导出写入失败（可能是空间不足或介质断开，已清理临时目录且未发布半成品）：{exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "HANDOVER_FAILED",
            "message": f"完整交接失败（已清理临时目录，原项目未受影响）：{exc}",
        }
    finally:
        if staging_dir is not None and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    return {
        "ok": True,
        "output_dir": str(target_dir.resolve()),
        "project_count": len(manifest_projects),
        "manifest": manifest,
        "missing_parents_in_bundle": missing_parents,
    }


def verify_handover_bundle(bundle_dir: str | Path) -> dict[str, Any]:
    """只读验证完整交接目录：核验格式、相对路径边界、大小、SHA-256、全部版本/扩展/结果批次与父子关联。"""
    root = Path(bundle_dir)
    if not root.exists() or not root.is_dir():
        return {"ok": False, "error_code": "BUNDLE_DIR_MISSING", "message": f"交接目录不存在：{root}", "issues": []}

    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return {
            "ok": False,
            "error_code": "MANIFEST_MISSING",
            "message": "交接目录缺少 manifest.json 清单文件。",
            "issues": [{"code": "MANIFEST_MISSING", "message": "缺少 manifest.json"}],
        }

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "error_code": "MANIFEST_INVALID_JSON",
            "message": f"manifest.json 解析失败：{exc}",
            "issues": [{"code": "MANIFEST_INVALID_JSON", "message": str(exc)}],
        }

    if not isinstance(manifest, dict) or manifest.get("format_tag") != HANDOVER_FORMAT_TAG:
        return {
            "ok": False,
            "error_code": "UNKNOWN_BUNDLE_FORMAT",
            "message": "不是有效的答辩系统完整交接目录（未知 format_tag）。",
            "issues": [{"code": "UNKNOWN_BUNDLE_FORMAT", "message": "未知 format_tag"}],
        }

    ver = manifest.get("bundle_schema_version")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver not in SUPPORTED_HANDOVER_VERSIONS:
        return {
            "ok": False,
            "error_code": "UNSUPPORTED_BUNDLE_VERSION",
            "message": f"不支持的交接格式版本：{ver!r}",
            "issues": [{"code": "UNSUPPORTED_BUNDLE_VERSION", "message": f"不支持版本 {ver!r}"}],
        }

    projects_raw = manifest.get("projects")
    if not isinstance(projects_raw, list) or len(projects_raw) == 0:
        return {
            "ok": False,
            "error_code": "EMPTY_BUNDLE",
            "message": "交接清单中不包含任何项目记录。",
            "issues": [{"code": "EMPTY_BUNDLE", "message": "空项目清单"}],
        }

    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    verified_projects: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    seen_targets: set[Path] = set()

    for idx, item in enumerate(projects_raw, start=1):
        if not isinstance(item, dict):
            issues.append({"code": "INVALID_ENTRY", "message": f"第 {idx} 项清单结构非法"})
            continue
        pid = str(item.get("project_id") or "").strip()
        rel = str(item.get("relative_path") or "").strip()
        if not pid:
            issues.append({"code": "MISSING_PROJECT_ID", "message": f"第 {idx} 项缺少 project_id"})
            continue
        if pid in seen_pids:
            issues.append({"code": "DUPLICATE_PROJECT_ID", "project_id": pid, "message": f"清单存在重复项目编号：{pid}"})
            continue
        seen_pids.add(pid)

        try:
            fpath = _safe_relative_bundle_path(root, rel)
        except ValueError as exc:
            issues.append({"code": "INVALID_RELATIVE_PATH", "project_id": pid, "message": str(exc)})
            continue

        if fpath in seen_targets:
            issues.append({"code": "DUPLICATE_TARGET_FILE", "project_id": pid, "message": f"清单存在重复目标文件：{rel}"})
            continue
        seen_targets.add(fpath)

        if not fpath.is_file():
            issues.append({"code": "PROJECT_FILE_MISSING", "project_id": pid, "message": f"缺少交接文件：{rel}"})
            continue

        actual_size = int(fpath.stat().st_size)
        expected_size = item.get("size_bytes")
        if not isinstance(expected_size, int) or actual_size != expected_size:
            issues.append(
                {
                    "code": "SIZE_MISMATCH",
                    "project_id": pid,
                    "message": f"文件 {rel} 大小不匹配（预期 {expected_size}，实际 {actual_size}）",
                }
            )
            continue

        actual_sha = _file_sha256(fpath)
        expected_sha = str(item.get("sha256") or "")
        if actual_sha != expected_sha:
            issues.append(
                {
                    "code": "SHA256_MISMATCH",
                    "project_id": pid,
                    "message": f"文件 {rel} SHA-256 摘要校验失败，文件可能已损坏或被篡改。",
                }
            )
            continue

        try:
            deep = _deep_inspect_defense_db(fpath)
        except Exception as exc:
            issues.append(
                {
                    "code": "DB_INTEGRITY_FAILED",
                    "project_id": pid,
                    "message": f"文件 {rel} 数据库完整性核验失败：{exc}",
                }
            )
            continue

        if deep["project_id"] != pid:
            issues.append(
                {
                    "code": "PROJECT_ID_MISMATCH",
                    "project_id": pid,
                    "message": f"文件 {rel} 内部 project_id（{deep['project_id']}）与清单不符",
                }
            )
            continue
        if deep["latest_rev"] != int(item.get("latest_rev") or 0) or deep["rev_count"] != int(item.get("rev_count") or 0):
            issues.append(
                {
                    "code": "REVISION_COUNT_MISMATCH",
                    "project_id": pid,
                    "message": f"文件 {rel} 版本数量或最新版本号与清单不一致",
                }
            )
            continue
        if deep["result_batch_count"] != int(item.get("result_batch_count") or 0):
            issues.append(
                {
                    "code": "RESULT_BATCH_MISMATCH",
                    "project_id": pid,
                    "message": f"文件 {rel} 第七轮结果批次数与清单不一致",
                }
            )
            continue

        if deep["has_invalid_history"]:
            warnings.append(
                {
                    "code": "CONTAINS_INVALID_HISTORY",
                    "project_id": pid,
                    "invalid_history_revs": deep["invalid_history_revs"],
                    "message": f"项目 {pid[:8]}… 包含不合规旧历史版本 {deep['invalid_history_revs']}（已原样保留，恢复为有效新版及正式导出仍受门禁拦截）。",
                }
            )

        verified_projects.append(
            {
                **item,
                "stage_label": STAGE_LABELS.get(str(deep["stage"]), str(deep["stage"])),
                "resolved_file": str(fpath),
                "has_invalid_history": deep["has_invalid_history"],
                "invalid_history_revs": deep["invalid_history_revs"],
            }
        )

    # 检查父子关系缺失提示（不阻断单项目独立恢复，但必须明确提示）
    included_pids = {p["project_id"] for p in verified_projects}
    missing_parents: list[dict[str, Any]] = []
    for p in verified_projects:
        ppid = str(p.get("parent_project_id") or "")
        if ppid and ppid not in included_pids:
            mp = {
                "child_project_id": p["project_id"],
                "parent_project_id": ppid,
                "parent_grouping_rev": p.get("parent_grouping_rev"),
                "message": f"子项目 {p['project_id'][:8]}… 指向的父项目 {ppid[:8]}…（第 {p.get('parent_grouping_rev')} 版）不在本交接包中，恢复后仍可独立打开但需另行补齐父项目。",
            }
            missing_parents.append(mp)
            warnings.append({"code": "MISSING_PARENT_IN_BUNDLE", **mp})

    ok = len(issues) == 0 and len(verified_projects) == len(projects_raw)
    return {
        "ok": ok,
        "error_code": "" if ok else issues[0]["code"],
        "message": (
            f"交接资料验证通过：共 {len(verified_projects)} 个项目，全部版本与结果批次完整一致。"
            if ok
            else f"交接资料校验未通过（发现 {len(issues)} 项错误）：{issues[0]['message']}"
        ),
        "bundle_dir": str(root.resolve()),
        "manifest": manifest,
        "verified_count": len(verified_projects),
        "projects": verified_projects,
        "missing_parents": missing_parents,
        "warnings": warnings,
        "issues": issues,
    }


def preview_handover_restore(
    bundle_dir: str | Path,
    target_work_dir: str | Path | None = None,
    *,
    registry: ArchiveProjectRegistry | None = None,
) -> dict[str, Any]:
    """换机恢复前置校验与预览：拒绝损坏包、检查目标目录同名/同编号冲突、提示缺失父项目。"""
    ver = verify_handover_bundle(bundle_dir)
    if not ver.get("ok"):
        return ver

    conflicts: list[dict[str, Any]] = []
    existing_pids: set[str] = set()
    if registry is not None:
        listed = registry.list_projects()
        existing_pids = {str(e.get("project_id") or "") for e in listed.get("items") or []}

    work_dir_path = Path(target_work_dir).resolve() if target_work_dir else None
    if work_dir_path is not None:
        # 严禁将交接目录本身或其任意子目录作为恢复工作目录
        bundle_root = Path(bundle_dir).resolve()
        if work_dir_path == bundle_root or work_dir_path.is_relative_to(bundle_root):
            return {
                "ok": False,
                "error_code": "CANNOT_RESTORE_INTO_BUNDLE",
                "message": "禁止将交接介质目录或其子目录作为恢复工作目录，请另选本机全新工作目录。",
            }

    for p in ver["projects"]:
        pid = p["project_id"]
        if pid in existing_pids:
            conflicts.append(
                {
                    "code": "DUPLICATE_IN_REGISTRY",
                    "project_id": pid,
                    "message": f"本机历届列表中已存在同编号项目 {pid[:8]}…，恢复将拒绝覆盖或自动合并。",
                }
            )
        if work_dir_path is not None:
            dst_file = work_dir_path / f"{pid}.defense"
            if dst_file.exists():
                conflicts.append(
                    {
                        "code": "TARGET_FILE_EXISTS",
                        "project_id": pid,
                        "message": f"目标工作目录已存在文件 {dst_file.name}，拒绝覆盖。",
                    }
                )

    return {
        "ok": True,
        "can_restore": len(conflicts) == 0,
        "verification": ver,
        "projects": ver["projects"],
        "warnings": ver["warnings"],
        "missing_parents": ver["missing_parents"],
        "conflicts": conflicts,
    }


def restore_handover_bundle(
    bundle_dir: str | Path,
    target_work_dir: str | Path,
    *,
    registry: ArchiveProjectRegistry | None = None,
    _before_register_hook: Any = None,
) -> dict[str, Any]:
    """将已验证的完整交接目录原子恢复到全新工作目录，复查后登记到本机索引（绝不修改原交接介质）。"""
    pv = preview_handover_restore(bundle_dir, target_work_dir, registry=registry)
    if not pv.get("ok"):
        return pv
    if not pv.get("can_restore"):
        first = pv["conflicts"][0]
        return {
            "ok": False,
            "error_code": first["code"],
            "message": first["message"],
            "conflicts": pv["conflicts"],
        }

    work_dir = Path(target_work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = work_dir / f".restore_staging_{uuid.uuid4().hex[:10]}"
    # 仅记录归属本次操作且已独占发布成功的目标文件及其完整身份指纹（inode/dev/size/sha256），
    # 回滚时绝不仅凭路径删除被外部程序替换或修改过的文件
    owned_published_records: list[dict[str, Any]] = []
    # 仅记录本次真正新增写入本机索引的 entry_id，回滚时绝不影响已有及其他进程并发新增条目
    newly_registered_entry_ids: list[str] = []

    try:
        staging_dir.mkdir(parents=True, exist_ok=False)
        staged_pairs: list[tuple[dict[str, Any], Path, Path]] = []
        for p in pv["projects"]:
            pid = p["project_id"]
            src_f = Path(p["resolved_file"])
            stg_f = staging_dir / f"{pid}.defense"
            final_f = work_dir / f"{pid}.defense"
            if final_f.exists():
                raise PathExistsError(f"目标工作目录已存在同名项目文件，拒绝覆盖：{final_f}")
            shutil.copyfile(src_f, stg_f)
            # 恢复后二次校验文件哈希与深度数据库一致性
            if _file_sha256(stg_f) != p["sha256"]:
                raise ValueError(f"恢复副本 {pid}.defense SHA-256 复查失败")
            src_deep = _deep_inspect_defense_db(src_f)
            stg_deep = _deep_inspect_defense_db(stg_f)
            _assert_copy_matches_source(src_deep, stg_deep)
            staged_pairs.append((p, stg_f, final_f))

        if _before_register_hook is not None:
            _before_register_hook()

        # 全部复查通过后使用内核级独占原子发布到工作目录（严禁 os.replace 覆盖同名目标）
        for p_item, stg_f, final_f in staged_pairs:
            try:
                publish_temp_file_exclusive(stg_f, final_f)
            except PathExistsError:
                raise
            except OSError as pub_exc:
                raise RuntimeError(
                    f"目标目录不支持安全独占发布，已拒绝继续以防覆盖风险（请更换本机常规目录）：{pub_exc}"
                ) from pub_exc
            pub_stat = os.lstat(final_f)
            owned_published_records.append(
                {
                    "path": final_f,
                    "project_id": str(p_item["project_id"]),
                    "expected_sha256": str(p_item["sha256"]),
                    "expected_size": int(pub_stat.st_size),
                    "st_dev": int(pub_stat.st_dev),
                    "st_ino": int(pub_stat.st_ino),
                }
            )

        # 全部独占落盘成功后再登记到本机索引；若中途任意项失败，精确回滚本次新增索引与确认归属的未变文件
        registered_entries: list[dict[str, Any]] = []
        if registry is not None:
            for rec in owned_published_records:
                final_f = rec["path"]
                reg = registry.register_project(final_f)
                if not reg.get("ok"):
                    raise RuntimeError(reg.get("message") or f"登记失败：{final_f}")
                entry = reg["entry"]
                registered_entries.append(entry)
                if reg.get("was_new", True):
                    newly_registered_entry_ids.append(str(entry["entry_id"]))

        return {
            "ok": True,
            "work_dir": str(work_dir),
            "restored_count": len(owned_published_records),
            "restored_paths": [str(rec["path"]) for rec in owned_published_records],
            "registered_entries": registered_entries,
            "missing_parents": pv["missing_parents"],
            "warnings": pv["warnings"],
        }
    except Exception as exc:
        rollback_errors: list[str] = []
        preserved_unowned_files: list[dict[str, Any]] = []

        # 1) 精确回滚本次新增写入本机索引的条目（绝不覆盖已有及其他进程并发新增的索引）
        if registry is not None and newly_registered_entry_ids:
            try:
                rb_res = registry.remove_entries_exact(newly_registered_entry_ids)
                if not rb_res.get("ok"):
                    rollback_errors.append(f"索引回滚未完成：{rb_res.get('message', '')}")
            except Exception as rb_exc:
                rollback_errors.append(f"索引回滚异常：{rb_exc}")

        # 2) 严格核验身份后才回收目标文件：仅删除确认归属本次操作且未被替换、未被修改的原副本；
        #    一旦发现已被外部替换（inode/设备号变化、变成符号链接）或被追加修改（大小/SHA-256 变化），
        #    严禁调用 unlink，完整保留磁盘文件并列明供人工核对！
        for rec in owned_published_records:
            mf: Path = rec["path"]
            try:
                try:
                    cur_stat = os.lstat(mf)
                except FileNotFoundError:
                    # 撤销时目标已不存在，安全跳过
                    continue
                is_regular_same_inode = (
                    (not mf.is_symlink())
                    and int(cur_stat.st_dev) == rec["st_dev"]
                    and int(cur_stat.st_ino) == rec["st_ino"]
                )
                if not is_regular_same_inode:
                    preserved_unowned_files.append(
                        {
                            "path": str(mf),
                            "project_id": rec["project_id"],
                            "reason": "该路径文件已被其他程序替换，系统已保留现存文件未删除，请人工核对。",
                        }
                    )
                    continue
                if int(cur_stat.st_size) != rec["expected_size"] or _file_sha256(mf) != rec["expected_sha256"]:
                    preserved_unowned_files.append(
                        {
                            "path": str(mf),
                            "project_id": rec["project_id"],
                            "reason": "该文件内容在恢复中断前已被修改或追加新版本，系统已保留现存文件未删除，请人工核对。",
                        }
                    )
                    continue
                mf.unlink(missing_ok=True)
            except OSError as rm_exc:
                rollback_errors.append(f"临时恢复文件清理失败（{mf.name}）：{rm_exc}")

        if rollback_errors:
            return {
                "ok": False,
                "error_code": "RESTORE_ROLLBACK_INCOMPLETE",
                "message": f"换机恢复失败且回滚未完全清理，请人工检查：{exc}；回滚异常：{'；'.join(rollback_errors)}",
                "rollback_errors": rollback_errors,
                "preserved_files": preserved_unowned_files,
            }

        if preserved_unowned_files:
            names = "、".join(Path(x["path"]).name for x in preserved_unowned_files)
            return {
                "ok": False,
                "error_code": "RESTORE_FAILED_PRESERVED_EXTERNAL_FILES",
                "message": (
                    f"换机恢复中断（{exc}）：已撤销本次新增索引，但检测到 {names} 在恢复期间已被替换或修改，"
                    "为避免误删外部数据已完整保留，请人工核对后再另选目录重试。"
                ),
                "preserved_files": preserved_unowned_files,
            }

        err_code = "TARGET_FILE_EXISTS" if isinstance(exc, PathExistsError) else "RESTORE_FAILED"
        return {
            "ok": False,
            "error_code": err_code,
            "message": f"换机恢复失败（已完整回滚本次写入的文件与索引，原交接介质与现有记录未受影响）：{exc}",
        }
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
