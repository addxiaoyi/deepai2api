"""在 RegisterSetup 加「域名池」面板：TransFur 同步 + 配 MX + 分线。

这一步解决的是邮箱来源：TransFur 免费给 .xwx.me / .net.fly / .site.tv 子域，
配好 MX 就是自有域 catch-all —— 邮箱矩阵里大部分线最想要的那种地址。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

STATE_OLD = "	let sms: any = { provider: '5sim', providers: [], detail: {} };"
STATE_NEW = """	let sms: any = { provider: '5sim', providers: [], detail: {} };
	let domains: any = { domains: [], stats: {}, hasKey: false, keySource: 'none' };
	let transfur: any = null;
	let domainKeyInput = '';
	let mxHost = '';
	let domainBusy = false;"""

LOAD_OLD = """			try {
				sms = await getSmsConfig(token());
			} catch {
				sms = null;
			}"""
LOAD_NEW = """			try {
				sms = await getSmsConfig(token());
			} catch {
				sms = null;
			}
			try {
				domains = await getDomains(token());
			} catch {
				domains = { domains: [], stats: {}, hasKey: false };
			}"""

FUNCS_ANCHOR = "	onMount(load);"
FUNCS = """	async function saveDomainKey() {
		if (!domainKeyInput.trim()) {
			toast.error('先粘贴 TransFur API key');
			return;
		}
		domainBusy = true;
		try {
			await saveDomainKeyApi(token(), domainKeyInput.trim());
			domainKeyInput = '';
			toast.success('key 已保存');
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '保存失败');
		}
		domainBusy = false;
	}

	async function checkTransfur() {
		domainBusy = true;
		try {
			transfur = await getTransfurStatus(token());
			if (transfur?.ok) toast.success(`余额 ${transfur.balance} 盒 · ${transfur.domains} 个域名`);
			else toast.error(transfur?.error ?? '检查失败');
		} catch (err: any) {
			toast.error(err?.message ?? '检查失败');
		}
		domainBusy = false;
	}

	async function syncDomains() {
		domainBusy = true;
		try {
			const result = await syncDomainsApi(token());
			toast.success(`同步 ${result.fetched} 个，池里共 ${result.total} 个`);
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '同步失败');
		}
		domainBusy = false;
	}

	async function setMx(fqdn: string) {
		if (!mxHost.trim()) {
			toast.error('先填 MX 主机（你的 IMAP 域名）');
			return;
		}
		domainBusy = true;
		try {
			const result = await setDomainMx(token(), { fqdn, mxHost: mxHost.trim() });
			toast.success(`${fqdn} → MX ${result.mxHost}`);
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '配置失败');
		}
		domainBusy = false;
	}

	onMount(load);"""

PANEL = """
	<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-3 flex flex-wrap items-center gap-2">
			<span class="font-medium">域名池（TransFur）</span>
			{#if domains?.hasKey}
				<span class="text-xs text-emerald-600">已配 key · {domains.keySource}</span>
			{:else}
				<span class="text-xs text-amber-600">未配 key</span>
			{/if}
			<span class="text-xs text-gray-500">
				共 {domains?.stats?.total ?? 0} 个 · 配了 MX {domains?.stats?.withMx ?? 0} 个
			</span>
		</div>

		<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
			TransFur 免费提供 .xwx.me / .net.fly / .site.tv 子域，带完整 DNS。
			配好 MX 就是自有域 catch-all —— 比 Gmail 和一次性邮箱都稳。
			<b>注册新域名必须在网页上点</b>（官方 API 不支持），这里管的是同步 + 配 MX。
		</div>

		<div class="mb-3 grid gap-2 text-xs md:grid-cols-3">
			<label class="flex flex-col gap-1 md:col-span-2">
				<span class="text-gray-500">TransFur API Key（留空表示不改）</span>
				<input
					type="password"
					class="rounded border px-2 py-1 font-mono dark:bg-gray-900"
					bind:value={domainKeyInput}
					placeholder="my.transfur.io/account → New key"
				/>
			</label>
			<label class="flex flex-col gap-1">
				<span class="text-gray-500">MX 主机（你的 IMAP）</span>
				<input
					class="rounded border px-2 py-1 font-mono dark:bg-gray-900"
					bind:value={mxHost}
					placeholder="mail.example.com"
				/>
			</label>
		</div>

		<div class="mb-3 flex flex-wrap gap-2 text-xs">
			<button
				class="rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
				on:click={saveDomainKey}
				disabled={domainBusy}>保存 key</button
			>
			<button
				class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800 dark:hover:bg-gray-700"
				on:click={checkTransfur}
				disabled={domainBusy}>查余额</button
			>
			<button
				class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800 dark:hover:bg-gray-700"
				on:click={syncDomains}
				disabled={domainBusy}>同步域名</button
			>
			{#if transfur?.ok}
				<span class="text-gray-500">余额 {transfur.balance} 盒 · {transfur.domains} 个域名</span>
			{:else if transfur?.error}
				<span class="text-red-500">{transfur.error}</span>
			{/if}
		</div>

		{#if (domains?.domains ?? []).length}
			<div class="max-h-64 overflow-y-auto rounded border border-gray-200 dark:border-gray-800">
				<table class="w-full text-xs">
					<thead class="bg-gray-50 text-left dark:bg-gray-900">
						<tr>
							<th class="px-2 py-1">域名</th>
							<th class="px-2 py-1">后缀</th>
							<th class="px-2 py-1">MX</th>
							<th class="px-2 py-1">分给</th>
							<th class="px-2 py-1"></th>
						</tr>
					</thead>
					<tbody>
						{#each domains.domains as row}
							<tr class="border-t border-gray-100 dark:border-gray-800">
								<td class="px-2 py-1 font-mono">{row.fqdn}</td>
								<td class="px-2 py-1 text-gray-500">{row.suffix ?? '—'}</td>
								<td class="px-2 py-1">
									{#if row.mx}
										<span class="text-emerald-600">{row.mx.host}</span>
									{:else}
										<span class="text-amber-600">未配</span>
									{/if}
								</td>
								<td class="px-2 py-1 text-gray-500">
									{(row.assigned ?? []).join(', ') || '—'}
								</td>
								<td class="px-2 py-1 text-right">
									<button
										class="rounded bg-gray-200 px-2 py-0.5 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800"
										on:click={() => setMx(row.fqdn)}
										disabled={domainBusy}>配 MX</button
									>
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{:else}
			<div class="rounded border border-dashed border-gray-300 p-3 text-center text-xs text-gray-500 dark:border-gray-700">
				池里还没有域名。配好 key 后点「同步域名」。
			</div>
		{/if}
	</div>
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "域名池（TransFur）" in t:
        print("已存在:", path)
        return

    assert STATE_OLD in t, f"state 锚点缺失: {path}"
    t = t.replace(STATE_OLD, STATE_NEW, 1)

    assert LOAD_OLD in t, f"load 锚点缺失: {path}"
    t = t.replace(LOAD_OLD, LOAD_NEW, 1)

    assert FUNCS_ANCHOR in t, f"onMount 锚点缺失: {path}"
    t = t.replace(FUNCS_ANCHOR, FUNCS, 1)

    old_import = """		startSocialRegister,
		importLineAccount
	} from '$lib/apis/deepai';"""
    new_import = """		startSocialRegister,
		importLineAccount,
		getDomains,
		getTransfurStatus,
		saveDomainKey as saveDomainKeyApi,
		syncDomains as syncDomainsApi,
		setDomainMx
	} from '$lib/apis/deepai';"""
    assert old_import in t, f"import 锚点缺失: {path}"
    t = t.replace(old_import, new_import, 1)

    index = t.rstrip().rfind("</div>")
    assert index > 0
    t = t[:index] + PANEL.strip() + "\n" + t[index:]

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加域名池面板:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/RegisterSetup.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/RegisterSetup.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/RegisterSetup.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
