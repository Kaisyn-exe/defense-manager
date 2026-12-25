"""命令行入口：python -m project_store <command> ...

仅负责参数解析、调用 store.py 业务函数以及格式化 stdout/stderr 输出与退出码。
所有命令成功返回 0，失败返回非零并将中文原因写入 stderr，绝不打印整份名单。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .errors import ProjectStoreError
from .store import (
    backup_project,
    create_project,
    export_revision,
    list_history,
    restore_revision,
    save_revision,
    verify_project,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m project_store",
        description="经管学院毕业论文答辩本地项目存储工具（.defense SQLite）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="创建新 .defense 项目并写入第 1 版")
    p_create.add_argument("project_path", help="新项目文件路径（.defense，已存在则拒绝）")
    p_create.add_argument("snapshot_path", help="第 1 版 JSON 文件路径")
    p_create.add_argument("--note", default="初始版本", help="版本备注（默认：初始版本）")

    p_history = sub.add_parser("history", help="以 JSON 数组输出项目历史版本摘要")
    p_history.add_argument("project_path", help="项目文件路径（.defense）")

    p_save = sub.add_parser("save", help="基于指定版本追加新版本（乐观锁防并发覆盖）")
    p_save.add_argument("project_path", help="项目文件路径（.defense）")
    p_save.add_argument("snapshot_path", help="新版本 JSON 文件路径")
    p_save.add_argument("--base", type=int, required=True, help="当前基准版本号 N")
    p_save.add_argument("--note", default="", help="本次保存备注说明")

    p_export = sub.add_parser("export", help="精确导出指定版本为共同 JSON 文件")
    p_export.add_argument("project_path", help="项目文件路径（.defense）")
    p_export.add_argument("rev", type=int, help="要导出的整数版本号 N")
    p_export.add_argument("output_path", help="新 JSON 输出路径（已存在则拒绝）")

    p_restore = sub.add_parser("restore", help="将历史第 N 版追加恢复为 M+1 版")
    p_restore.add_argument("project_path", help="项目文件路径（.defense）")
    p_restore.add_argument("rev", type=int, help="要恢复的历史版本号 N")
    p_restore.add_argument("--base", type=int, required=True, help="当前基准版本号 M")
    p_restore.add_argument("--note", default=None, help="自定义恢复备注（可选）")

    p_backup = sub.add_parser("backup", help="一致性备份为可跨电脑独立打开的 .defense 文件")
    p_backup.add_argument("project_path", help="源项目文件路径（.defense）")
    p_backup.add_argument("output_path", help="新备份文件路径（已存在则拒绝）")

    p_verify = sub.add_parser("verify", help="校验 .defense 文件完整性与所有历史版本哈希")
    p_verify.add_argument("project_path", help="项目文件路径（.defense）")

    return parser


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "create":
            summary = create_project(
                args.project_path,
                args.snapshot_path,
                note=args.note,
            )
            _print_json(summary)
        elif args.command == "history":
            records = list_history(args.project_path)
            _print_json(records)
        elif args.command == "save":
            summary = save_revision(
                args.project_path,
                args.snapshot_path,
                base_rev=args.base,
                note=args.note,
            )
            _print_json(summary)
        elif args.command == "export":
            summary = export_revision(
                args.project_path,
                args.rev,
                args.output_path,
            )
            _print_json(summary)
        elif args.command == "restore":
            summary = restore_revision(
                args.project_path,
                args.rev,
                base_rev=args.base,
                note=args.note,
            )
            _print_json(summary)
        elif args.command == "backup":
            summary = backup_project(
                args.project_path,
                args.output_path,
            )
            _print_json(summary)
        elif args.command == "verify":
            summary = verify_project(args.project_path)
            _print_json(summary)
        else:
            print(f"错误：未知子命令 {args.command}", file=sys.stderr)
            return 2
    except ProjectStoreError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"错误：文件读写失败：{exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
