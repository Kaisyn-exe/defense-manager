from copy import deepcopy
from pathlib import Path
from . import diff
from .__main__ import Parser, run, write


def versions(n=519, k=15):
    if not n >= k >= 3:
        raise ValueError("模拟名单至少需要三组，每组至少一人")
    groups = [dict(id=f"G{i+1:02}", room=f"X{3301+i}", capacity=(n+k-1)//k,
                   teachers=[f"T{3*i+j:03}" for j in range(1, 4)]) for i in range(k)]
    students, a = [], {}
    for i in range(n):
        sid = f"{i+1:06}"
        advisor = groups[2 if i < 2 else (i+1) % k]["teachers"][1]
        students.append(dict(id=sid, name=f"模拟学生{i+1}", advisor=advisor))
        a[sid] = groups[i % k]["id"]
    v1 = dict(schema=1, meta=dict(title="模拟开题", stage="proposal", cohort=2027, round=1),
              input=dict(groups=groups, students=students),
              result=dict(status="ok", assignments=a, moved=[], issues=[]))
    v2 = deepcopy(v1)
    v2["input"]["previous"] = a.copy()
    v2["input"]["groups"][0]["teachers"][0] = "T9999"
    v2["input"]["groups"][1]["room"] = "X4001"
    b = v2["result"]["assignments"]
    x, y = "000001", "000002"
    b[x], b[y] = b[y], b[x]
    v2["result"]["moved"] = [x, y]
    return v1, v2


def main():
    parser = Parser(description="在新目录生成两版虚构名单")
    parser.add_argument("directory", type=Path)
    dest = parser.parse_args().directory
    v1, v2 = versions()
    stats = diff(v1, v2)
    dest.mkdir()
    write(dest / "v1.json", v1)
    write(dest / "v2.json", v2)
    print(f"519 人 15 组，换组 {stats['moved']['count']} 人，更换评委和教室各 1 组，"
          f"影响留组学生 {stats['affected']['count']} 人。")


if __name__ == "__main__":
    run(main)
