# 第二轮 B 角色交接

已完成 P0 和 P1。Python 3.12.16 在 macOS 上运行 13 项测试，13 通过，0 失败。只依赖标准库。所有命令从项目根目录执行，输出使用新路径。

```sh
python3.12 -m unittest discover -s project_history
D="$(mktemp -d)"
python3.12 -m project_history.samples "$D/模拟 名单"
A="$D/模拟 名单/v1.json"
B="$D/模拟 名单/v2.json"
python3.12 -m project_history diff "$A" "$B" "$D/明细.json"
python3.12 -m project_history report "$A" "$B" "$D/摘要.txt"
python3.12 -m project_history template "$B" "$D/跨届.json" --cohort 2028 --stage proposal --round 1 --title "模拟2028届开题"
cat "$D/摘要.txt"
```

## 供界面调用

直接从 project_history 导入 diff(old, new)、report(old, new)、template(old, title=..., cohort=..., stage=..., round=...)。参数为解析后的版本字典，返回明细字典、汇总文本或新模板字典。校验失败抛出 ValueError。文件入口另检查重复 JSON 键。使用 project_store export 导出的版本，禁止直接读取数据库。

- diff 按学号、组号字符串匹配。统计类别见 LABELS。每类 count 和 items 分别表示数量和明细。增删和 affected 的明细为编号列表，其他变更以 id、before、after 表示。缺少排组结果时 assignments_comparable 为 false，moved 和 affected 的数量与明细均为 null。不要显示为零。
- affected_by_group 列出评委成员或教室改变时仍留在原组的学生。两种变化同时发生只计一次。仅调顺序单列。换组不依赖旧安排字段，两版间的变动与单次排组的 moved 可以不同。
- report 仅返回汇总数字。明细含学号和评委编号，按内部资料保管。模板只继承组号、评委编号、教室、容量，新一届须重新确认。标题由调用方新填。空模板不承担二次答辩筛选。

## 验证记录与限制

用虚构 519 人 15 组实跑 docs/ROUND-02.md 联调流程。两个导出版本与原样例内容一致，2 人换组，1 组换评委，另 1 组换教室，68 名留组学生受影响。恢复后副本有 3 版，第 3 版与第 1 版内容一致。新项目 ID 独立，只有 1 版，15 组、0 人、无结果，回读完全匹配新模板。58 人 3 组测试中 2 人换组，37 名留组学生受影响。

本轮无未完成的 B 角色条目。未验证 Windows 或真实跨机器迁移。完整备份未加密，含全部历史。仅比较同届、同阶段、同轮次版本，交换格式不含项目 ID，调用方须确认两版来源。正式导出前仍需独立审查。
