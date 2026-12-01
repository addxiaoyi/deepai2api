"""全面体检：把「还缺什么」变成可量化的清单。

检查项分四类：
  A. 数据一致性（线条数、字段、统计口径）
  B. 界面完整性（页签、图标、i18n、滚动）
  C. 工程质量（测试覆盖、文档、脚本）
  D. 真实可用性（有没有真账号、真 Key、真请求）
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path.cwd()
GATEWAY = "http://127.0.0.1:8787"
TOKEN = "localtest"
WEBUI = "http://127.0.0.1:3000"
WEBUI_EMAIL = "admin@dcg.local"
WEBUI_PASSWORD = "DcgAdmin123!"

findings: list[tuple[str, str, str]] = []  # (级别, 项目, 说明)


def add(level: str, item: str, note: str) -> None:
    findings.append((level, item, note))


def get(url: str, token: str = TOKEN) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


# ---------------------------------------------------------------- A. 数据一致性
lines = get(f"{GATEWAY}/api/admin/lines")["lines"]
add("OK", "线条数", f"{len(lines)} 条")

missing_fields = []
for row in lines:
    for field in ("displayName", "tagline", "usage", "notes", "registrar"):
        if not row.get(field):
            missing_fields.append(f"{row['id']}.{field}")
add("OK" if not missing_fields else "FAIL", "说明字段", "齐全" if not missing_fields else str(missing_fields[:6]))

bad_stats = []
for row in lines:
    stats = row.get("stats") or {}
    if "total" not in stats or "keys" not in stats or "active" not in stats:
        bad_stats.append(row["id"])
add("OK" if not bad_stats else "FAIL", "统计口径", "统一 total/keys/active" if not bad_stats else str(bad_stats))

# 每个 id 的四个动作
bad_routes = []
for row in lines:
    for action in ("status", "pool", "keys", "connect"):
        try:
            get(f"{GATEWAY}/api/admin/{row['id']}/{action}")
        except Exception:  # noqa: BLE001
            bad_routes.append(f"{row['id']}/{action}")
add("OK" if not bad_routes else "FAIL", "per-line 路由", "84 个全 200" if not bad_routes else str(bad_routes[:8]))

# /pools 渲染
try:
    with urllib.request.urlopen(f"{GATEWAY}/pools?token={TOKEN}", timeout=20) as response:
        html = response.read().decode()
    rows = html.count("<tr")
    add("OK", "/pools 页", f"{rows} 行")
except Exception as exc:  # noqa: BLE001
    add("FAIL", "/pools 页", str(exc)[:60])

# ---------------------------------------------------------------- B. 界面完整性
modal = ROOT / "vendor/open-webui/src/lib/components/chat/SettingsModal.svelte"
import re

tabs = re.findall(r"id: 'admin:([a-z0-9-]+)',", modal.read_text(encoding="utf-8"))
add("OK", "admin 页签", f"{len(set(tabs))} 个")

icon = (ROOT / "vendor/open-webui/src/lib/components/admin/Settings/AdminTabIcon.svelte").read_text(encoding="utf-8")
no_icon = [t for t in set(tabs) if f"'{t}'" not in icon]
add("OK" if not no_icon else "WARN", "页签图标", "全部有" if not no_icon else f"缺 {len(no_icon)}: {no_icon[:6]}")

# 滚动契约
deepai = (ROOT / "vendor/open-webui/src/lib/components/admin/Settings/DeepAI.svelte").read_text(encoding="utf-8")
has_scroll = "overflow-y-auto" in deepai
add("OK" if has_scroll else "FAIL", "DeepAI 滚动", "有 overflow-y-auto" if has_scroll else "缺")

panel_flex = "flex flex-1 min-h-0 flex-col overflow-hidden" in modal.read_text(encoding="utf-8")
add("OK" if panel_flex else "FAIL", "面板 flex 容器", "已修" if panel_flex else "未修")

# ---------------------------------------------------------------- C. 工程质量
patches = list((ROOT / "patches/files").rglob("*"))
patch_files = [p for p in patches if p.is_file()]
missing_in_vendor = []
for path in patch_files:
    rel = path.relative_to(ROOT / "patches/files")
    if not (ROOT / "vendor/open-webui" / rel).exists():
        missing_in_vendor.append(str(rel))
add("OK" if not missing_in_vendor else "FAIL", "补丁同步", f"{len(patch_files)} 个文件" if not missing_in_vendor else str(missing_in_vendor[:4]))

tests = [p.name for p in (ROOT / "tests").glob("*.test.mjs")]
add("OK", "node 测试", f"{len(tests)} 个文件")

has_docs_test = "line-docs.test.mjs" in tests
add("OK" if has_docs_test else "WARN", "line-docs 测试", "有" if has_docs_test else "缺")

scripts = [p.name for p in (ROOT / "scripts").glob("*.py")]
add("OK", "python 脚本", f"{len(scripts)} 个")

docs = [p.name for p in (ROOT / "docs").glob("*.md")]
add("OK", "文档", f"{len(docs)} 篇")

# ---------------------------------------------------------------- D. 真实可用性
total_accounts = sum((row.get("stats") or {}).get("total") or 0 for row in lines)
total_keys = sum((row.get("stats") or {}).get("keys") or 0 for row in lines)
add("WARN" if total_accounts == 0 else "OK", "真实账号", f"{total_accounts} 个")
add("OK" if total_keys > 0 else "WARN", "网关 Key", f"{total_keys} 把（各线）")

try:
    keys = get(f"{GATEWAY}/api/admin/keys")
    add("OK", "网关 Key 总数", f"{len(keys.get('keys', []))} 把")
except Exception as exc:  # noqa: BLE001
    add("FAIL", "网关 Key 总数", str(exc)[:50])

# 注册机实际能不能跑：看有没有 python 工具目录
tools = [p.name for p in (ROOT / "tools").iterdir() if p.is_dir() and p.name.endswith("-reg")]
add("OK", "注册机工具目录", f"{len(tools)} 个")

# ---------------------------------------------------------------- 输出
order = {"FAIL": 0, "WARN": 1, "OK": 2}
findings.sort(key=lambda row: order[row[0]])

print("=" * 70)
for level, item, note in findings:
    mark = {"OK": "✓", "WARN": "!", "FAIL": "✗"}[level]
    print(f"{mark} {item:16} {note}")
print("=" * 70)

fails = [f for f in findings if f[0] == "FAIL"]
warns = [f for f in findings if f[0] == "WARN"]
print(f"失败 {len(fails)} 项 / 待完善 {len(warns)} 项 / 通过 {len(findings) - len(fails) - len(warns)} 项")
