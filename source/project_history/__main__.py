import argparse
import json
import sys
from pathlib import Path
from . import diff, report, template


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数错误，请用 --help 检查命令和选项。\n")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 中存在重复字段")
    return obj


def invalid_number(_):
    raise ValueError("数值无效")


def read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"),
                          object_pairs_hook=unique, parse_constant=invalid_number)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValueError("无法解析 UTF-8 JSON") from exc


def write(path, value):
    body = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    payload = body.encode("utf-8")
    with Path(path).open("xb") as stream:
        stream.write(payload)


def run(action):
    try:
        action()
    except FileExistsError:
        sys.exit("目标已存在，请使用新路径。")
    except OSError:
        sys.exit("文件读写失败，请检查路径、权限和磁盘空间。")
    except ValueError as exc:
        sys.exit(f"处理失败，{exc}")


def main():
    parser = Parser(description="比较两个版本，或为下一届创建空模板")
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("diff", "report", "template"):
        sub = commands.add_parser(cmd)
        sub.add_argument("old")
        if cmd != "template":
            sub.add_argument("new")
        else:
            for field in ("title", "stage", "cohort", "round"):
                sub.add_argument("--" + field, required=True,
                                 type=int if field in ("cohort", "round") else str)
        sub.add_argument("out")
    args = parser.parse_args()
    old = read(args.old)
    if args.command == "template":
        write(args.out, template(old, title=args.title, stage=args.stage,
                                 cohort=args.cohort, round=args.round))
        print("新模板保留了评委编号，请重新确认评委和教室。", file=sys.stderr)
    else:
        fn = diff if args.command == "diff" else report
        write(args.out, fn(old, read(args.new)))


if __name__ == "__main__":
    run(main)
