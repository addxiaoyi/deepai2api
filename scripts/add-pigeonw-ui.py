"""面板加 Pigeonw 备用打码一行（在 OhMyCaptcha 卡片下面）。"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

STATE_OLD = "	let ohmyTest: any = null;"
STATE_NEW = """	let ohmyTest: any = null;
	let pigeon: any = null;
	let pigeonKeyInput = '';
	let pigeonBusy = false;"""

LOAD_OLD = """			try {
				ohmy = await getOhmy(token());
			} catch {
				ohmy = null;
			}"""
LOAD_NEW = """			try {
				ohmy = await getOhmy(token());
			} catch {
				ohmy = null;
			}
			try {
				pigeon = await getPigeon(token());
			} catch {
				pigeon = null;
			}"""

FUNCS_ANCHOR = "	async function ohmyAction(action: 'install' | 'start' | 'stop') {"
FUNCS = """	async function savePigeonKey() {
		pigeonBusy = true;
		try {
			await savePigeonKeyApi(token(), pigeonKeyInput.trim());
			pigeonKeyInput = '';
			toast.success('Pigeonw 令牌已保存');
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '保存失败');
		}
		pigeonBusy = false;
	}

	async function togglePigeon() {
		pigeonBusy = true;
		try {
			await togglePigeonApi(token(), pigeon?.enabled === false);
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '切换失败');
		}
		pigeonBusy = false;
	}

	async function ohmyAction(action: 'install' | 'start' | 'stop') {"""

PANEL = """
				<div class="mt-2 rounded border border-dashed border-gray-300 p-2 dark:border-gray-700">
					<div class="flex flex-wrap items-center gap-2">
						<span class="font-medium">Pigeonw（Cloudflare 备用）</span>
						{#if pigeon?.configured}
							<span class="text-emerald-600">已配令牌</span>
						{:else}
							<span class="text-amber-600">未配令牌</span>
						{/if}
						{#if pigeon?.enabled === false}
							<span class="text-red-500">已停用</span>
						{/if}
						{#if pigeon?.balance !== null && pigeon?.balance !== undefined}
							<span class="text-gray-500">余额 {JSON.stringify(pigeon.balance)}</span>
						{/if}
					</div>
					<div class="mt-1 text-xs text-gray-500 dark:text-gray-400">
						整页 Cloudflare 质询（cf_clearance）本地经常过不去，这里当兜底。按成功计费。
					</div>
					<div class="mt-2 flex flex-wrap items-center gap-2 text-xs">
						<input
							type="password"
							class="min-w-[16rem] flex-1 rounded border px-2 py-1 font-mono dark:bg-gray-900"
							bind:value={pigeonKeyInput}
							placeholder="粘贴 Pigeonw API 令牌（留空表示不改）"
						/>
						<button
							class="rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
							on:click={savePigeonKey}
							disabled={pigeonBusy}>保存</button
						>
						<button
							class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800"
							on:click={togglePigeon}
							disabled={pigeonBusy || !pigeon?.configured}
							>{pigeon?.enabled === false ? '启用' : '停用'}</button
						>
					</div>
					{#if pigeon?.error}
						<div class="mt-1 text-xs text-red-500">{pigeon.error}</div>
					{/if}
				</div>
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "Pigeonw（Cloudflare 备用）" in t:
        print("已存在:", path)
        return

    assert STATE_OLD in t, f"state 锚点缺失: {path}"
    t = t.replace(STATE_OLD, STATE_NEW, 1)

    assert LOAD_OLD in t, f"load 锚点缺失: {path}"
    t = t.replace(LOAD_OLD, LOAD_NEW, 1)

    assert FUNCS_ANCHOR in t, f"funcs 锚点缺失: {path}"
    t = t.replace(FUNCS_ANCHOR, FUNCS, 1)

    old_import = """		solveOhmy
	} from '$lib/apis/deepai';"""
    new_import = """		solveOhmy,
		getPigeon,
		savePigeonKey as savePigeonKeyApi,
		togglePigeon as togglePigeonApi
	} from '$lib/apis/deepai';"""
    assert old_import in t, f"import 锚点缺失: {path}"
    t = t.replace(old_import, new_import, 1)

    # 插在 OhMyCaptcha 卡片之后（那个 div 的收尾）
    marker = "OhMyCaptcha（本地打码）"
    idx = t.index(marker)
    # 从 marker 往后找第一个 `\n\t\t\t</div>\n` 作为卡片结束
    end = t.index("\n				</div>\n", idx) + len("\n				</div>\n")
    t = t[:end] + PANEL + t[end:]

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加 Pigeonw 行:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/RegisterSetup.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/RegisterSetup.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/RegisterSetup.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
