"""在号池说明卡里显示「注册前置」状态。

数据来自 `/api/admin/lines` 每条线的 `readiness` 字段
（见 src/register-readiness.mjs）：注册机装了没、邮箱配了没、验证码配了没。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

BLOCK = """					<!-- 注册前置：缺什么直接说，不用点一次失败才知道 -->
					{#if active.readiness}
						<div
							class="mb-2 rounded border px-2 py-1.5 text-[11px] {active.readiness.ready
								? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300'
								: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300'}"
						>
							{#if active.readiness.ready}
								注册前置就绪
							{:else}
								<div class="font-medium">注册前置未就绪</div>
								<ul class="ml-3 mt-0.5 list-disc">
									{#each active.readiness.blockers as blocker}
										<li>{blocker}</li>
									{/each}
								</ul>
							{/if}
						</div>
					{/if}

"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "readiness.blockers" in t:
        print("已有，跳过:", path)
        return

    anchor = """					{#if active.tagline}
						<div class="mb-2 text-gray-600 dark:text-gray-300">{active.tagline}</div>
					{/if}
"""
    assert anchor in t, f"锚点缺失: {path}"
    t = t.replace(anchor, anchor + "\n" + BLOCK, 1)
    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加注册前置状态:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/LinePools.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/LinePools.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/LinePools.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")