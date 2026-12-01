"""给 fork 新增的页签补 i18n 键（en-US / zh-CN）。

不补的后果：`$i18n.t('注册机')` 找不到键会返回键名本身，中文界面看着正常，
英文界面也显示中文——不算崩，但语言切换是假的。
"""

from __future__ import annotations

import json
from pathlib import Path

KEYS = {
    "注册机": "Registrars",
    "反代线": "Relay lines",
    "GPU / 代理池": "GPU / Proxy pools",
    "会话池": "Session pools",
    "Poe 号池": "Poe pool",
    "MoonAI": "MoonAI",
    "单线面板": "Line panels",
    "Clever AI": "Clever AI",
    "Gab AI": "Gab AI",
    "ProxyScrape": "ProxyScrape",
    "JEV AI": "JEV AI",
    "AMD 开发者云": "AMD Developer Cloud",
    "DeepAI 社交登录": "DeepAI social sign-in",
    "Pools": "Pools",
}

ZH = {
    "注册机": "注册机",
    "反代线": "反代线",
    "GPU / 代理池": "GPU / 代理池",
    "会话池": "会话池",
    "Poe 号池": "Poe 号池",
    "MoonAI": "MoonAI",
    "单线面板": "单线面板",
    "Clever AI": "Clever AI",
    "Gab AI": "Gab AI",
    "ProxyScrape": "ProxyScrape",
    "JEV AI": "JEV AI",
    "AMD 开发者云": "AMD 开发者云",
    "DeepAI 社交登录": "DeepAI 社交登录",
    "Pools": "号池",
}

ROOT = Path("vendor/open-webui/src/lib/i18n/locales")


def patch(path: Path, values: dict[str, str]) -> None:
    if not path.exists():
        print("跳过（不存在）:", path)
        return
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    added = 0
    for key, value in values.items():
        if key not in data:
            data[key] = value
            added += 1
    if added:
        path.write_text(json.dumps(data, ensure_ascii=False, indent="\t") + "\n", encoding="utf-8")
        print(f"{path.parent.name}: 补了 {added} 个键")
    else:
        print(f"{path.parent.name}: 无缺失")


patch(ROOT / "en-US" / "translation.json", KEYS)
patch(ROOT / "zh-CN" / "translation.json", ZH)

# 同步 patches
import shutil

for locale in ("en-US", "zh-CN"):
    src = ROOT / locale / "translation.json"
    dst = Path("patches/files/src/lib/i18n/locales") / locale / "translation.json"
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        print("已同步:", dst)
