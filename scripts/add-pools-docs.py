"""给 Pools.svelte 的单线面板也加「使用方法 / 注意事项」。

单线面板（Clever AI / Gab AI / ProxyScrape / JEV AI / AMD / DeepAI 社交登录）
用的是 Pools.svelte 的 `only` 模式，不经过 LinePools，所以说明卡要单独加。

数据同样来自 /api/admin/lines（describeLine 已经把 usage/notes 带上了）。
`deepai-social` 映射到线上的 `deepai`。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

SCRIPT = """
	// ---------------------------------------------------------------- 线说明
	// 单线面板要显示「使用方法 / 注意事项」。数据来自 /api/admin/lines
	// （那里已经合并了 src/line-docs.mjs 的说明）。
	const DOC_ALIAS = { 'deepai-social': 'deepai' };
	let lineDoc: any = null;

	const loadLineDoc = async () => {
		if (!only) {
			lineDoc = null;
			return;
		}
		try {
			const list = await getLinesOverview(token());
			const wanted = DOC_ALIAS[only] ?? only;
			lineDoc = (list?.lines ?? []).find((row: any) => row.id === wanted) ?? null;
		} catch {
			lineDoc = null;
		}
	};

	$: if (only) {
		loadLineDoc();
	}
"""

CARD = """	{#if only && lineDoc}
		<!-- 使用方法 / 注意事项：每张单线卡片自带说明 -->
		<div
			class="rounded-lg border border-gray-200 bg-gray-50/60 p-4 text-sm dark:border-gray-800 dark:bg-gray-900/40"
		>
			<div class="mb-2 flex flex-wrap items-center gap-2">
				<span class="font-medium">{lineDoc.displayName || lineDoc.name}</span>
				{#if lineDoc.registrar?.label}
					<span
						class="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] text-gray-600 dark:bg-gray-800 dark:text-gray-300"
					>
						{lineDoc.registrar.label}
					</span>
				{/if}
			</div>
			{#if lineDoc.tagline}
				<div class="mb-2 text-xs text-gray-600 dark:text-gray-300">{lineDoc.tagline}</div>
			{/if}
			{#if lineDoc.usage?.length}
				<details open class="mb-1 text-xs">
					<summary class="cursor-pointer text-gray-700 dark:text-gray-200">
						使用方法（{lineDoc.usage.length} 步）
					</summary>
					<ol class="ml-4 mt-1 list-decimal space-y-0.5 text-gray-600 dark:text-gray-300">
						{#each lineDoc.usage as step}
							<li>{step}</li>
						{/each}
					</ol>
				</details>
			{/if}
			{#if lineDoc.notes?.length}
				<details class="text-xs">
					<summary class="cursor-pointer text-amber-700 dark:text-amber-400">
						注意事项（{lineDoc.notes.length} 条）
					</summary>
					<ul class="ml-4 mt-1 list-disc space-y-0.5 text-gray-600 dark:text-gray-300">
						{#each lineDoc.notes as note}
							<li>{note}</li>
						{/each}
					</ul>
				</details>
			{/if}
			{#if lineDoc.registrar?.command}
				<div class="mt-2 flex items-start gap-2 text-xs">
					<span class="shrink-0 text-gray-500">注册命令</span>
					<code
						class="min-w-0 flex-1 break-all rounded bg-gray-100 px-1.5 py-0.5 font-mono text-[11px] dark:bg-gray-800"
					>
						{lineDoc.registrar.command}
					</code>
				</div>
			{/if}
		</div>
	{/if}
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "lineDoc" in t:
        print("已有说明，跳过:", path)
        return

    # 1) script：加状态与加载
    anchor = "\texport let only = '';"
    assert anchor in t, f"only prop 缺失: {path}"
    t = t.replace(anchor, anchor + "\n" + SCRIPT, 1)

    # 2) 模板：插在根容器第一行之后
    root = '<div class="mt-4 flex flex-col gap-4">'
    assert root in t, f"根容器缺失: {path}"
    t = t.replace(root, root + "\n" + CARD, 1)

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加说明:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/Pools.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/Pools.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/Pools.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")