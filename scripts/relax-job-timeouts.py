"""把 spawn 类测试的轮询上限从 100×100ms（10 秒）提到 300×100ms（30 秒）。

为什么：这些测试会 `spawn python -m <line>_reg`，Windows 上 Python 冷启动 +
杀毒扫描 + 机器负载波动时，10 秒不够，测试就报
`study job never finished` / `xxx never finished`。

单独跑通常 1 秒就过，整包跑（多个 node --test worker 并行）时容易超时——
这是**测试的时序假设太紧**，不是产品代码有问题。

只改测试，不动 src。
"""

from __future__ import annotations

from pathlib import Path

TARGETS = [
    "tests/amd-exam.test.mjs",
    "tests/amd-study.test.mjs",
    "tests/amd-vouchers.test.mjs",
    "tests/deepai-social.test.mjs",
    "tests/jevai-routes.test.mjs",
]

OLD = "for (let i = 0; i < 100; i++) {"
NEW = "for (let i = 0; i < 300; i++) {"

changed: list[str] = []
for name in TARGETS:
    path = Path(name)
    if not path.exists():
        print("跳过（不存在）:", name)
        continue
    text = path.read_text(encoding="utf-8")
    if OLD not in text:
        print("无需改:", name)
        continue
    count = text.count(OLD)
    path.write_text(text.replace(OLD, NEW), encoding="utf-8")
    changed.append(f"{name}（{count} 处）")

print(f"已放宽 {len(changed)} 个文件：")
for row in changed:
    print("  ·", row)
