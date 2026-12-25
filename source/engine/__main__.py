"""命令行入口：python -m engine input.json result.json [--timeout SEC]"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .io_utils import InputFormatError, OutputExistsError, load_json_strict, write_result_exclusive
from .models import SolveResult
from .solver import solve_from_dict


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m engine",
        description="经管学院毕业论文答辩核心排组引擎（离线精确求解）",
    )
    parser.add_argument("input_path", help="输入 JSON 文件路径")
    parser.add_argument("output_path", help="输出 JSON 文件路径（拒绝覆盖已存在文件）")
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="求解超时时间（秒），默认 30.0；设为 0 或负数时将立即触发超时测试",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    input_path = Path(args.input_path)
    output_path = Path(args.output_path)

    # 先检查输出路径，拒绝覆盖已有文件
    if output_path.exists():
        print(f"错误：输出文件已存在，拒绝覆盖：{output_path}", file=sys.stderr)
        return 2

    if not input_path.exists() or not input_path.is_file():
        print(f"错误：输入文件不存在或不是普通文件：{input_path}", file=sys.stderr)
        return 2

    try:
        raw_data = load_json_strict(input_path)
    except InputFormatError as exc:
        result = SolveResult(
            status="invalid",
            assignments={},
            moved=[],
            issues=[str(exc)],
        )
    except OSError as exc:
        print(f"错误：读取输入文件失败：{exc}", file=sys.stderr)
        return 2
    else:
        result = solve_from_dict(raw_data, timeout_seconds=args.timeout)

    try:
        write_result_exclusive(output_path, result)
    except OutputExistsError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：写入输出文件失败：{exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
