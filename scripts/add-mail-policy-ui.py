"""在注册前置面板里加「邮箱类型适配」表。

回答的问题：我配的这个邮箱，哪些线能用、哪些线用了也白用。
数据来自 /api/admin/mailhub/policy（src/line-mail.mjs）。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

SCRIPT_ADD = """
	const [policy, setPolicy] = (() => {
		let value = (undefined as any);
		return [() => value, (next: any) => (value = next)] as const;
	})();
"""

# 更简单：直接加变量与加载
SCRIPT_PATCH_OLD = """	let readiness: any = null;
	let mail: any = null;"""
SCRIPT_PATCH_NEW = """	let readiness: any = null;
	let mail: any = null;
	let policy: any = null;"""

LOAD_OLD = """			const [r, m] = await Promise.all([getRegisterReadiness(token()), getMailhubConfig(token())]);
			readiness = r;
			mail = m;"""
LOAD_NEW = """			const [r, m] = await Promise.all([getRegisterReadiness(token()), getMailhubConfig(token())]);
			readiness = r;
			mail = m;
			try {
				policy = await getMailPolicy(token());
			} catch {
				policy = null;
			}"""

TABLE = """
	{#if policy?.rows?.length}
		<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
			<div class="mb-1 font-medium">邮箱类型适配</div>
			<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
				哪些线能用自有域、哪些必须 Gmail / iCloud。带 ⚠ 的是「用了也白用」。
			</div>
			<div class="max-h-72 overflow-auto">
				<table class="w-full text-left text-xs">
					<thead class="text-gray-500">
						<tr>
							<th class="py-1 pr-2">线</th>
							<th class="py-1 pr-2">自有域</th>
							<th class="py-1 pr-2">Gmail</th>
							<th class="py-1 pr-2">iCloud</th>
							<th class="py-1 pr-2">Outlook</th>
							<th class="py-1">说明</th>
						</tr>
					</thead>
					<tbody>
						{#each policy.rows as row}
							<tr class="border-t border-gray-100 dark:border-gray-900">
								<td class="py-1 pr-2 font-mono">{row.id}</td>
								{#each ['domain', 'gmail', 'icloud', 'outlook'] as kind}
									<td class="py-1 pr-2">
										{#if row.accepts[kind] === 'ok'}
											<span class="text-emerald-600">✓</span>
										{:else if row.accepts[kind] === 'blocked'}
											<span class="text-red-500">✗</span>
										{:else if row.accepts[kind] === 'n/a'}
											<span class="text-gray-400">—</span>
										{:else}
											<span class="text-gray-400">?</span>
										{/if}
									</td>
								{/each}
								<td class="py-1 text-gray-500">{row.note}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
				<div class="mt-2 text-[11px] text-gray-500">
					必须手机号：{policy.needsPhone?.join(' / ') || '无'} ·
					拒 Gmail：{policy.domainOnly?.join(' / ') || '无'} ·
					只认社交：{policy.socialOnly?.join(' / ') || '无'}
				</div>
			</div>
		{/if}
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "邮箱类型适配" in t:
        print("已存在:", path)
        return

    assert SCRIPT_PATCH_OLD in t, f"state 锚点缺失: {path}"
    t = t.replace(SCRIPT_PATCH_OLD, SCRIPT_PATCH_NEW, 1)

    assert LOAD_OLD in t, f"load 锚点缺失: {path}"
    t = t.replace(LOAD_OLD, LOAD_NEW, 1)

    # import
    old_import = """	import {
		getRegisterReadiness,
		getMailhubConfig,
		saveMailhubConfig,
		probeMailhub
	} from '$lib/apis/deepai';"""
    new_import = """	import {
		getRegisterReadiness,
		getMailhubConfig,
		saveMailhubConfig,
		probeMailhub,
		getMailPolicy
	} from '$lib/apis/deepai';"""
    assert old_import in t, f"import 锚点缺失: {path}"
    t = t.replace(old_import, new_import, 1)

    # 在邮箱配置卡片前插入表格
    anchor = """	<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-3 font-medium">邮箱配置（data/mailhub.json）</div>"""
    assert anchor in t, f"卡片锚点缺失: {path}"
    t = t.replace(anchor, TABLE.strip() + "\n\n" + anchor, 1)

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加邮箱类型适配表:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/RegisterSetup.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/RegisterSetup.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/RegisterSetup.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
