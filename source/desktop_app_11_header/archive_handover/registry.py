"""第八轮 P0 A：本机历届项目索引、指定文件夹扫描、失联重定位、副本/分叉识别与归档只读标记。

核心铁律（严格对齐 docs/ROUND-08.md P0 A 与 ACCEPTANCE.md 01–04）：
1. 本机索引可完全由 .defense 文件重建，仅存定位与必要摘要，严禁缓存任何学生姓名、学号、成绩、评语或内部备注；
2. 扫描文件夹默认不递归、不扫描整机、自动跳过含 manifest.json 的交接/备份目录；
3. 移出列表绝不删除磁盘 .defense 文件；归档仅在本机索引标记为默认只读，不移动或修改原文件；
   旧格式项目即使解除归档仍保持旧格式只读限制；
4. 失联重定位严格校验 project_id 与版本内容兼容，绝不按标题/文件名认领错误项目；
5. 同名不同 project_id 独立并列保留；同 project_id 不同路径标为副本；同 project_id 同版本号但内容 SHA-256
   不同明确标为“分叉（forked）”，要求人工选用，绝不按修改时间自动合并；
6. 记录第七轮父子项目关系（parent_project_id + parent_grouping_rev），缺少父项目时子项目仍可打开并提示来源缺失。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from ..baseline import activate_patched_baseline

activate_patched_baseline()

from project_store.db import inspect_and_validate_db, open_readonly  # noqa: E402
from project_store.schema import compute_sha256, parse_json_strict  # noqa: E402

from ..college_rules.models import STAGE_LABELS, CollegeRulesConfig  # noqa: E402
from ..college_rules.storage import _has_college_ext_table  # noqa: E402
from ..results_flow.storage import has_result_flow_table, project_cross_process_lock  # noqa: E402

from ..runtime_env import get_registry_path  # noqa: E402

REGISTRY_SCHEMA_VERSION = 1


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_registry_path() -> Path:
    return get_registry_path()


def inspect_defense_file_summary(path: str | Path) -> dict[str, Any]:
    """只读提取单个 .defense 文件的轻量摘要（绝不读取/缓存师生名单、成绩或内部备注）。"""
    p = Path(path)
    if not p.exists():
        return {
            "ok": False,
            "status": "missing",
            "path": str(p),
            "error_code": "FILE_MISSING",
            "message": "项目文件已移动或不存在，可重新定位",
        }
    if not p.is_file():
        return {
            "ok": False,
            "status": "error",
            "path": str(p),
            "error_code": "NOT_A_FILE",
            "message": "目标路径不是有效文件",
        }

    conn: sqlite3.Connection | None = None
    try:
        conn = open_readonly(p)
        meta = inspect_and_validate_db(conn, p)
        rows = conn.execute(
            """
            SELECT rev, created_at, title, student_count, group_count, has_result,
                   restored_from_rev, payload_sha256
            FROM revisions
            ORDER BY rev ASC
            """
        ).fetchall()
        if not rows:
            return {
                "ok": False,
                "status": "error",
                "path": str(p.resolve()),
                "error_code": "EMPTY_REVISIONS",
                "message": "项目文件缺少有效版本记录",
            }
        latest = rows[-1]
        latest_rev = int(latest[0])
        last_saved_at = str(latest[1])
        title = str(latest[2])
        student_count = int(latest[3])
        group_count = int(latest[4])
        has_result = bool(latest[5])
        latest_payload_sha256 = str(latest[7])
        rev_shas = {int(r[0]): str(r[7]) for r in rows}

        # 检查学院扩展配置与父子血缘（仅提取 lineage 中的项目/版本编号，绝不缓存学生或备注）
        is_legacy = True
        parent_project_id = ""
        parent_grouping_rev: int | None = None
        parent_result_batch_rev: int | None = None
        parent_stage = ""
        parent_round: int | None = None
        if _has_college_ext_table(conn):
            ext_rows = conn.execute(
                "SELECT rev, payload_json, payload_sha256 FROM college_ext_revisions ORDER BY rev ASC"
            ).fetchall()
            if ext_rows:
                is_legacy = False
                for er_rev, e_json, e_sha in ext_rows:
                    er_num = int(er_rev)
                    e_json_s, e_sha_s = str(e_json), str(e_sha)
                    if er_num in rev_shas:
                        # 合并主快照与学院扩展摘要，确保仅改专业/秘书/教师时的同版本分叉也能精准识别
                        rev_shas[er_num] = f"{rev_shas[er_num]}|{e_sha_s}"
                    if er_num == latest_rev:
                        if compute_sha256(e_json_s) != e_sha_s:
                            return {
                                "ok": False,
                                "status": "error",
                                "path": str(p.resolve()),
                                "error_code": "CORRUPTED_COLLEGE_EXT",
                                "message": f"第 {latest_rev} 版学院扩展配置校验失败",
                            }
                        parsed_ext = parse_json_strict(e_json_s)
                        cfg = CollegeRulesConfig.from_dict(parsed_ext)
                        if isinstance(cfg.lineage, dict):
                            parent_project_id = str(cfg.lineage.get("parent_project_id") or "")
                            pg = cfg.lineage.get("parent_grouping_rev")
                            pb = cfg.lineage.get("parent_result_batch_rev")
                            pr = cfg.lineage.get("parent_round")
                            parent_grouping_rev = int(pg) if isinstance(pg, int) else None
                            parent_result_batch_rev = int(pb) if isinstance(pb, int) else None
                            parent_stage = str(cfg.lineage.get("parent_stage") or "")
                            parent_round = int(pr) if isinstance(pr, int) else None

        # 第七轮结果批次摘要（仅计数与批次号+摘要，绝不缓存原始意见或内部备注）
        result_batch_count = 0
        latest_result_batch_rev = 0
        result_batch_shas: dict[int, str] = {}
        if has_result_flow_table(conn):
            b_rows = conn.execute(
                "SELECT batch_rev, bound_grouping_rev, payload_sha256 FROM result_flow_revisions ORDER BY batch_rev ASC"
            ).fetchall()
            result_batch_count = len(b_rows)
            for br in b_rows:
                result_batch_shas[int(br[0])] = f"{int(br[1])}|{str(br[2])}"
            if b_rows:
                latest_result_batch_rev = int(b_rows[-1][0])

        stat = p.stat()
        return {
            "ok": True,
            "status": "ok",
            "path": str(p.resolve()),
            "project_id": str(meta.project_id),
            "title": title,
            "cohort": int(meta.cohort),
            "stage": str(meta.stage),
            "stage_label": STAGE_LABELS.get(str(meta.stage), str(meta.stage)),
            "round": int(meta.round_num),
            "latest_rev": latest_rev,
            "rev_count": len(rows),
            "last_saved_at": last_saved_at,
            "student_count": student_count,
            "group_count": group_count,
            "has_result": has_result,
            "is_legacy": is_legacy,
            "latest_payload_sha256": rev_shas.get(latest_rev, latest_payload_sha256),
            "rev_shas": rev_shas,
            "result_batch_shas": result_batch_shas,
            "result_batch_count": result_batch_count,
            "latest_result_batch_rev": latest_result_batch_rev,
            "parent_project_id": parent_project_id,
            "parent_grouping_rev": parent_grouping_rev,
            "parent_result_batch_rev": parent_result_batch_rev,
            "parent_stage": parent_stage,
            "parent_round": parent_round,
            "file_size": int(stat.st_size),
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "path": str(p.resolve()) if p.exists() else str(p),
            "error_code": "INSPECT_FAILED",
            "message": f"项目文件无法读取或已损坏：{exc}",
        }
    finally:
        if conn is not None:
            conn.close()


def scan_directory_for_defense_files(
    folder_path: str | Path,
    *,
    recursive: bool = False,
) -> dict[str, Any]:
    """扫描老师指定的本地文件夹（默认不递归、自动排除交接/备份目录），仅返回预览列表不自动登记。"""
    root = Path(folder_path)
    if not root.exists() or not root.is_dir():
        return {"ok": False, "error_code": "INVALID_DIR", "message": f"目录不存在或不可访问：{root}"}

    # 跳过交接包/备份介质目录（含 manifest.json 与 projects/），防止把备份介质误当工作项目收录
    if (root / "manifest.json").is_file() and (root / "projects").is_dir():
        return {
            "ok": False,
            "error_code": "BACKUP_BUNDLE_DIR_EXCLUDED",
            "message": "所选目录为交接/备份目录（含 manifest.json），默认不直接登记备份介质；请使用“换机恢复”将其恢复到新的工作目录。",
        }

    candidates: list[Path] = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            # 剪枝：跳过备份/交接目录与隐藏目录
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and not ((dp / d / "manifest.json").is_file() and (dp / d / "projects").is_dir())
                and "backup" not in d.lower()
                and "备份" not in d
            ]
            for fn in sorted(filenames):
                if fn.endswith(".defense") and not fn.startswith("."):
                    candidates.append(dp / fn)
    else:
        for item in sorted(root.iterdir()):
            if item.is_file() and item.name.endswith(".defense") and not item.name.startswith("."):
                candidates.append(item)

    items: list[dict[str, Any]] = []
    for cand in candidates:
        info = inspect_defense_file_summary(cand)
        items.append(
            {
                "path": str(cand.resolve()),
                "filename": cand.name,
                "valid": bool(info.get("ok")),
                "project_id": info.get("project_id", ""),
                "title": info.get("title", cand.stem),
                "cohort": info.get("cohort"),
                "stage": info.get("stage", ""),
                "stage_label": info.get("stage_label", ""),
                "round": info.get("round"),
                "latest_rev": info.get("latest_rev", 0),
                "last_saved_at": info.get("last_saved_at", ""),
                "is_legacy": bool(info.get("is_legacy", False)),
                "error_message": "" if info.get("ok") else str(info.get("message") or ""),
            }
        )

    return {
        "ok": True,
        "folder": str(root.resolve()),
        "recursive": bool(recursive),
        "count": len(items),
        "items": items,
    }


class ArchiveProjectRegistry:
    """本机历届项目轻量级索引管理器（仅存定位与摘要，零敏感缓存，可由文件重建）。"""

    def __init__(self, registry_path: str | Path | None = None) -> None:
        self._path = Path(registry_path) if registry_path else _default_registry_path()

    @property
    def registry_path(self) -> Path:
        return self._path

    def _load_raw(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"schema_version": REGISTRY_SCHEMA_VERSION, "entries": []}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                return data
        except (OSError, ValueError):
            pass
        return {"schema_version": REGISTRY_SCHEMA_VERSION, "entries": []}

    def _save_raw(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f".{self._path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self._path))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _entry_from_summary(
        self,
        summary: dict[str, Any],
        *,
        entry_id: str | None = None,
        archived: bool = False,
        registered_at: str | None = None,
    ) -> dict[str, Any]:
        """严格白名单字段构造索引项，绝不存入学生姓名、学号、成绩、评语或内部备注。"""
        return {
            "entry_id": entry_id or f"REG-{uuid.uuid4().hex[:10]}",
            "path": str(summary["path"]),
            "project_id": str(summary["project_id"]),
            "title": str(summary["title"]),
            "cohort": int(summary["cohort"]),
            "stage": str(summary["stage"]),
            "round": int(summary["round"]),
            "latest_rev": int(summary["latest_rev"]),
            "rev_count": int(summary["rev_count"]),
            "last_saved_at": str(summary["last_saved_at"]),
            "latest_payload_sha256": str(summary["latest_payload_sha256"]),
            "is_legacy": bool(summary["is_legacy"]),
            "result_batch_count": int(summary.get("result_batch_count", 0)),
            "latest_result_batch_rev": int(summary.get("latest_result_batch_rev", 0)),
            "parent_project_id": str(summary.get("parent_project_id") or ""),
            "parent_grouping_rev": summary.get("parent_grouping_rev"),
            "parent_result_batch_rev": summary.get("parent_result_batch_rev"),
            "archived": bool(archived),
            "registered_at": registered_at or _utc_now_iso(),
        }

    def register_project(self, project_path: str | Path, *, archived: bool | None = None) -> dict[str, Any]:
        """登记或刷新单个已保存的 .defense 文件（跨进程锁保护；返回 was_new 标记供精确回滚）。"""
        p = Path(project_path).resolve()
        summary = inspect_defense_file_summary(p)
        if not summary.get("ok"):
            return {
                "ok": False,
                "error_code": summary.get("error_code") or "INVALID_PROJECT",
                "message": summary.get("message") or "无法登记该项目文件",
            }

        with project_cross_process_lock(self._path):
            data = self._load_raw()
            entries: list[dict[str, Any]] = list(data.get("entries") or [])
            existing = next((e for e in entries if Path(str(e.get("path", ""))).resolve() == p), None)
            if existing is not None:
                keep_archived = existing.get("archived", False) if archived is None else bool(archived)
                updated = self._entry_from_summary(
                    summary,
                    entry_id=str(existing["entry_id"]),
                    archived=keep_archived,
                    registered_at=str(existing.get("registered_at") or _utc_now_iso()),
                )
                entries = [updated if e["entry_id"] == existing["entry_id"] else e for e in entries]
                out_entry = updated
                was_new = False
            else:
                out_entry = self._entry_from_summary(summary, archived=bool(archived))
                entries.append(out_entry)
                was_new = True

            data["entries"] = entries
            self._save_raw(data)
            return {"ok": True, "entry": out_entry, "was_new": was_new}

    def register_projects_batch(self, project_paths: list[str | Path]) -> dict[str, Any]:
        """批量预校验并一次性原子提交多条索引（全部通过才落盘，绝不残留半截登记）。"""
        summaries: list[tuple[Path, dict[str, Any]]] = []
        for raw_p in project_paths or []:
            p = Path(raw_p).resolve()
            summary = inspect_defense_file_summary(p)
            if not summary.get("ok"):
                return {
                    "ok": False,
                    "error_code": summary.get("error_code") or "INVALID_PROJECT",
                    "message": summary.get("message") or f"无法登记项目文件：{p}",
                }
            summaries.append((p, summary))

        with project_cross_process_lock(self._path):
            data = self._load_raw()
            entries: list[dict[str, Any]] = list(data.get("entries") or [])
            out_entries: list[dict[str, Any]] = []
            new_ids: list[str] = []
            for p, summary in summaries:
                existing = next((e for e in entries if Path(str(e.get("path", ""))).resolve() == p), None)
                if existing is not None:
                    updated = self._entry_from_summary(
                        summary,
                        entry_id=str(existing["entry_id"]),
                        archived=bool(existing.get("archived", False)),
                        registered_at=str(existing.get("registered_at") or _utc_now_iso()),
                    )
                    entries = [updated if e["entry_id"] == existing["entry_id"] else e for e in entries]
                    out_entries.append(updated)
                else:
                    created = self._entry_from_summary(summary, archived=False)
                    entries.append(created)
                    out_entries.append(created)
                    new_ids.append(created["entry_id"])
            data["entries"] = entries
            self._save_raw(data)
            return {"ok": True, "entries": out_entries, "new_entry_ids": new_ids}

    def remove_entry(self, entry_id: str) -> dict[str, Any]:
        """从本机列表中移出登记项，绝不删除磁盘 .defense 文件。"""
        with project_cross_process_lock(self._path):
            data = self._load_raw()
            before = list(data.get("entries") or [])
            after = [e for e in before if str(e.get("entry_id")) != str(entry_id)]
            if len(after) == len(before):
                return {"ok": False, "error_code": "ENTRY_NOT_FOUND", "message": "未找到对应的历届项目登记项"}
            data["entries"] = after
            self._save_raw(data)
            return {"ok": True, "removed_entry_id": entry_id}

    def remove_entries_exact(self, entry_ids: list[str]) -> dict[str, Any]:
        """精确批量移出指定 entry_id 列表（用于失败回滚：仅撤销本次新增项，绝不触碰原有及其他进程并发新增项）。"""
        id_set = {str(x) for x in (entry_ids or []) if str(x)}
        if not id_set:
            return {"ok": True, "removed_count": 0}
        with project_cross_process_lock(self._path):
            data = self._load_raw()
            before = list(data.get("entries") or [])
            after = [e for e in before if str(e.get("entry_id") or "") not in id_set]
            removed_count = len(before) - len(after)
            if removed_count > 0:
                data["entries"] = after
                self._save_raw(data)
            return {"ok": True, "removed_count": removed_count}

    def set_archived(self, entry_id: str, archived: bool) -> dict[str, Any]:
        """在本机列表中标记归档/解除归档（按固定锁序：先项目文件锁再索引锁，与写入路径严格串行协调）。"""
        # 先只读探测目标项目路径，用于与项目写入路径统一锁序（项目锁 -> 索引锁）
        target_path_str = ""
        with project_cross_process_lock(self._path):
            probe_data = self._load_raw()
            probe_target = next(
                (e for e in (probe_data.get("entries") or []) if str(e.get("entry_id")) == str(entry_id)),
                None,
            )
            if probe_target is None:
                return {"ok": False, "error_code": "ENTRY_NOT_FOUND", "message": "未找到对应的历届项目登记项"}
            target_path_str = str(probe_target.get("path") or "")

        def _apply_archive_flag() -> dict[str, Any]:
            with project_cross_process_lock(self._path):
                data = self._load_raw()
                entries = list(data.get("entries") or [])
                target = next((e for e in entries if str(e.get("entry_id")) == str(entry_id)), None)
                if target is None:
                    return {"ok": False, "error_code": "ENTRY_NOT_FOUND", "message": "未找到对应的历届项目登记项"}
                target["archived"] = bool(archived)
                self._save_raw(data)
                return {"ok": True, "entry": deepcopy(target)}

        if target_path_str:
            with project_cross_process_lock(target_path_str):
                return _apply_archive_flag()
        return _apply_archive_flag()

    def is_path_archived(self, project_path: str | Path) -> bool:
        try:
            resolved = Path(project_path).resolve()
        except OSError:
            return False
        with project_cross_process_lock(self._path):
            data = self._load_raw()
            for e in data.get("entries") or []:
                try:
                    if Path(str(e.get("path", ""))).resolve() == resolved and bool(e.get("archived")):
                        return True
                except OSError:
                    continue
        return False

    def find_entry_by_id(self, entry_id: str) -> dict[str, Any] | None:
        if not entry_id:
            return None
        with project_cross_process_lock(self._path):
            data = self._load_raw()
            for e in data.get("entries") or []:
                if str(e.get("entry_id") or "") == str(entry_id):
                    return deepcopy(e)
        return None

    def find_entry_by_path(self, project_path: str | Path) -> dict[str, Any] | None:
        try:
            resolved = Path(project_path).resolve()
        except OSError:
            return None
        with project_cross_process_lock(self._path):
            data = self._load_raw()
            for e in data.get("entries") or []:
                try:
                    if Path(str(e.get("path", ""))).resolve() == resolved:
                        return deepcopy(e)
                except OSError:
                    continue
        return None

    def relocate_entry(self, entry_id: str, new_path: str | Path) -> dict[str, Any]:
        """重新定位已失联的项目文件：严格校验 project_id 与历史版本内容兼容，绝不按标题认错项目。"""
        np = Path(new_path).resolve()
        summary = inspect_defense_file_summary(np)
        if not summary.get("ok"):
            return {
                "ok": False,
                "error_code": summary.get("error_code") or "INVALID_PROJECT",
                "message": summary.get("message") or "所选文件无法读取",
            }

        with project_cross_process_lock(self._path):
            data = self._load_raw()
            entries = list(data.get("entries") or [])
            target = next((e for e in entries if str(e.get("entry_id")) == str(entry_id)), None)
            if target is None:
                return {"ok": False, "error_code": "ENTRY_NOT_FOUND", "message": "未找到需要重新定位的登记项"}

            expected_pid = str(target.get("project_id") or "")
            actual_pid = str(summary.get("project_id") or "")
            if expected_pid and actual_pid != expected_pid:
                return {
                    "ok": False,
                    "error_code": "PROJECT_ID_MISMATCH",
                    "message": (
                        f"拒绝认领错误项目：原登记项目编号为 {expected_pid[:8]}…，"
                        f"所选文件“{summary.get('title', '')}”的项目编号为 {actual_pid[:8]}…（绝不按标题匹配）。"
                    ),
                }

            # 核对已有登记版本的内容摘要（如新位置包含旧版本号，则该版本哈希必须一致，防止误指分叉副本）
            old_rev = int(target.get("latest_rev") or 0)
            old_sha = str(target.get("latest_payload_sha256") or "")
            new_rev_shas: dict[int, str] = summary.get("rev_shas") or {}
            if old_rev > 0 and old_sha and old_rev in new_rev_shas and new_rev_shas[old_rev] != old_sha:
                return {
                    "ok": False,
                    "error_code": "PROJECT_CONTENT_FORKED",
                    "message": f"所选文件虽然项目编号相同，但第 {old_rev} 版内容摘要与原登记不一致（存在分叉），拒绝直接覆盖定位；请另行登记并人工比对。",
                }

            # 防止与另一条已存在路径重复
            dup = next(
                (e for e in entries if e["entry_id"] != entry_id and Path(str(e.get("path", ""))).resolve() == np),
                None,
            )
            if dup is not None:
                return {
                    "ok": False,
                    "error_code": "PATH_ALREADY_REGISTERED",
                    "message": "该路径已在历届项目列表中登记，无需重复定位。",
                }

            updated = self._entry_from_summary(
                summary,
                entry_id=entry_id,
                archived=bool(target.get("archived", False)),
                registered_at=str(target.get("registered_at") or _utc_now_iso()),
            )
            data["entries"] = [updated if e["entry_id"] == entry_id else e for e in entries]
            self._save_raw(data)
            return {"ok": True, "entry": updated}

    def list_projects(
        self,
        *,
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
        query: str = "",
        include_archived: bool = True,
    ) -> dict[str, Any]:
        """实时核验每条登记项状态，精准识别失联、副本、同号同版内容分叉与父子项目关联。"""
        data = self._load_raw()
        raw_entries = list(data.get("entries") or [])

        enriched: list[dict[str, Any]] = []
        by_pid: dict[str, list[dict[str, Any]]] = {}

        for raw in raw_entries:
            p = Path(str(raw.get("path") or ""))
            live = inspect_defense_file_summary(p)
            if live.get("ok"):
                item = {
                    **self._entry_from_summary(
                        live,
                        entry_id=str(raw["entry_id"]),
                        archived=bool(raw.get("archived", False)),
                        registered_at=str(raw.get("registered_at") or ""),
                    ),
                    "status": "ok",
                    "status_message": "",
                    "stage_label": live["stage_label"],
                    "student_count": live["student_count"],
                    "group_count": live["group_count"],
                    "has_result": live["has_result"],
                    "rev_shas": live["rev_shas"],
                }
            else:
                item = {
                    **deepcopy(raw),
                    "status": str(live.get("status") or "missing"),
                    "status_message": str(live.get("message") or "文件失联"),
                    "stage_label": STAGE_LABELS.get(str(raw.get("stage") or ""), str(raw.get("stage") or "")),
                    "student_count": None,
                    "group_count": None,
                    "has_result": None,
                    "rev_shas": {},
                }
            enriched.append(item)
            pid = str(item.get("project_id") or "")
            if pid:
                by_pid.setdefault(pid, []).append(item)

        # 副本与分叉识别（同 project_id 不同路径；同版本号但 SHA-256 不同 -> forked！）
        for pid, group in by_pid.items():
            if len(group) <= 1:
                group[0]["duplicate_group_size"] = 1
                group[0]["is_duplicate_copy"] = False
                group[0]["is_forked"] = False
                group[0]["fork_revs"] = []
                continue

            # 统计所有在线副本在每个版本号与结果批次号上出现的不同 SHA-256 集合
            rev_sha_sets: dict[int, set[str]] = {}
            batch_sha_sets: dict[int, set[str]] = {}
            for g in group:
                for rv, sha in (g.get("rev_shas") or {}).items():
                    rev_sha_sets.setdefault(int(rv), set()).add(str(sha))
                for bv, bsha in (g.get("result_batch_shas") or {}).items():
                    batch_sha_sets.setdefault(int(bv), set()).add(str(bsha))
            fork_revs = sorted(rv for rv, shas in rev_sha_sets.items() if len(shas) > 1)
            fork_batches = sorted(bv for bv, shas in batch_sha_sets.items() if len(shas) > 1)
            for g in group:
                g["duplicate_group_size"] = len(group)
                g["is_duplicate_copy"] = True
                g["is_forked"] = bool(fork_revs or fork_batches)
                g["fork_revs"] = fork_revs
                g["fork_batches"] = fork_batches
                if (fork_revs or fork_batches) and g["status"] == "ok":
                    g["status"] = "forked"
                    parts = []
                    if fork_revs:
                        parts.append(f"分组第 {', '.join(str(x) for x in fork_revs)} 版")
                    if fork_batches:
                        parts.append(f"结果批次第 {', '.join(str(x) for x in fork_batches)} 版")
                    g["status_message"] = (
                        f"检测到同项目编号存在内容分叉（{'、'.join(parts)}内容不同），请人工核对选用，系统绝不自动合并。"
                    )

        # 父子项目关系关联（严格按 project_id，绝不按名称匹配）
        for item in enriched:
            ppid = str(item.get("parent_project_id") or "")
            if ppid:
                parents = by_pid.get(ppid) or []
                online_parents = [x for x in parents if x["status"] in ("ok", "forked")]
                if online_parents:
                    item["parent_status"] = "linked"
                    item["parent_entries"] = [
                        {
                            "entry_id": x["entry_id"],
                            "title": x["title"],
                            "path": x["path"],
                            "latest_rev": x["latest_rev"],
                        }
                        for x in online_parents
                    ]
                else:
                    item["parent_status"] = "missing"
                    item["parent_entries"] = []
            else:
                item["parent_status"] = "none"
                item["parent_entries"] = []

            # 反向查找子项目
            my_pid = str(item.get("project_id") or "")
            children = [
                {
                    "entry_id": c["entry_id"],
                    "project_id": c["project_id"],
                    "title": c["title"],
                    "cohort": c["cohort"],
                    "stage_label": c["stage_label"],
                    "round": c["round"],
                    "parent_grouping_rev": c.get("parent_grouping_rev"),
                    "status": c["status"],
                }
                for c in enriched
                if str(c.get("parent_project_id") or "") == my_pid and my_pid
            ]
            item["child_entries"] = children

        # 移除内部比对用的 rev_shas / result_batch_shas 保持返回轻量
        for item in enriched:
            item.pop("rev_shas", None)
            item.pop("result_batch_shas", None)

        # 筛选
        q = (query or "").strip().lower()
        filtered: list[dict[str, Any]] = []
        for item in enriched:
            if not include_archived and item.get("archived"):
                continue
            if cohort is not None and int(item.get("cohort") or 0) != int(cohort):
                continue
            if stage and str(item.get("stage") or "") != str(stage):
                continue
            if round_num is not None and int(item.get("round") or 0) != int(round_num):
                continue
            if q:
                hay = " ".join(
                    [
                        str(item.get("title") or ""),
                        str(item.get("cohort") or ""),
                        str(item.get("stage_label") or ""),
                        str(item.get("project_id") or ""),
                        str(item.get("path") or ""),
                    ]
                ).lower()
                if q not in hay:
                    continue
            filtered.append(item)

        # 按届别倒序、阶段、次数、登记时间排序
        filtered.sort(
            key=lambda x: (
                -int(x.get("cohort") or 0),
                0 if x.get("stage") == "proposal" else 1,
                int(x.get("round") or 0),
                str(x.get("title") or ""),
            )
        )

        cohorts = sorted({int(e.get("cohort") or 0) for e in enriched if e.get("cohort")}, reverse=True)
        return {
            "ok": True,
            "total": len(enriched),
            "filtered_count": len(filtered),
            "cohorts": cohorts,
            "items": filtered,
        }
