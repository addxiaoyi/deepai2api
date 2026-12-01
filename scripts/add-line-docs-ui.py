"""把「使用方法 / 注意事项 / 注册机」渲染到号池右栏，并做注册机↔号池联动。

数据来自 /api/admin/lines 的 displayName / tagline / registrar / usage / notes / docs
（见 src/line-docs.mjs）。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

HELPER = """	const registrarLabel = (type: string) =>
		({
			protocol: '协议注册',
			browser: '浏览器注册',
			none: '无需注册',
			external: '手工导入',
			unknown: '未登记'
		})[type] ?? type ?? '未登记';

"""

CARD = """			<!-- 使用说明：名字 / 怎么用 / 注意什么 / 注册机在哪 -->
			{#if active.tagline || active.usage?.length || active.notes?.length}
				<div
					class="mb-3 rounded-lg border border-gray-200 bg-gray-50/60 p-3 text-xs dark:border-gray-800 dark:bg-gray-900/40"
				>
					<div class="mb-2 flex flex-wrap items-center gap-2">
						<span class="font-medium">使用说明</span>
						<span class={badge(active.registrar?.type !== 'none', registrarLabel(active.registrar?.type))}>
							{registrarLabel(active.registrar?.type)}
						</span>
						{#if active.registrar?.label}
							<span class="text-gray-500">{active.registrar.label}</span>
						{/if}
					</div>

					{#if active.tagline}
						<div class="mb-2 text-gray-600 dark:text-gray-300">{active.tagline}</div>
					{/if}

					{#if active.usage?.length}
						<details open class="mb-1">
							<summary class="cursor-pointer text-gray-700 dark:text-gray-200">
								使用方法（{active.usage.length} 步）
							</summary>
							<ol class="ml-4 mt-1 list-decimal space-y-0.5 text-gray-600 dark:text-gray-300">
								{#each active.usage as step}
									<li>{step}</li>
								{/each}
							</ol>
						</details>
					{/if}

					{#if active.notes?.length}
						<details class="mb-1">
							<summary class="cursor-pointer text-amber-700 dark:text-amber-400">
								注意事项（{active.notes.length} 条）
							</summary>
							<ul class="ml-4 mt-1 list-disc space-y-0.5 text-gray-600 dark:text-gray-300">
								{#each active.notes as note}
									<li>{note}</li>
								{/each}
							</ul>
						</details>
					{/if}

					{#if active.registrar?.command}
						<div class="mt-2 flex items-start gap-2">
							<span class="shrink-0 text-gray-500">注册命令</span>
							<code
								class="min-w-0 flex-1 break-all rounded bg-gray-100 px-1.5 py-0.5 font-mono text-[11px] dark:bg-gray-800"
							>
								{active.registrar.command}
							</code>
						</div>
					{/if}

					<div class="mt-2 flex flex-wrap gap-3 text-[11px]">
						{#if active.docs}
							<a class="text-blue-600 hover:underline" href={`/${active.docs}`} target="_blank">详细文档</a>
						{/if}
						<a class="text-blue-600 hover:underline" href={`#/pools/${active.id}`}>号池单独页</a>
						{#if active.registrar?.type === 'none'}
							<span class="text-gray-500">这条线不需要注册机</span>
						{:else}
							<a class="text-blue-600 hover:underline" href="#/pools/registrar">去注册机分类</a>
						{/if}
					</div>
				</div>
			{/if}

"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "registrarLabel" in t:
        print("已有说明卡，跳过:", path)
        return

    # 1) helper 放到 </script> 之前
    anchor = "</script>"
    assert anchor in t
    t = t.replace(anchor, HELPER + anchor, 1)

    # 2) 说明卡插在标题栏之后、非反代线提示之前
    marker = """			{#if active.kind && active.kind !== 'openai-relay'}"""
    assert marker in t, f"标题栏后锚点缺失: {path}"
    t = t.replace(marker, CARD + marker, 1)

    # 3) 左栏用 displayName 优先
    old_name = '<span class="truncate">{row.name}</span>'
    if old_name in t:
        t = t.replace(old_name, '<span class="truncate">{row.displayName || row.name}</span>', 1)

    # 4) 右栏标题也用 displayName
    old_active = '<div class="text-sm font-medium">{active.name}</div>'
    if old_active in t:
        t = t.replace(old_active, '<div class="text-sm font-medium">{active.displayName || active.name}</div>', 1)

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加说明卡与联动:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/LinePools.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/LinePools.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/LinePools.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")