"""面板加 OhMyCaptcha 卡片：安装 / 启动 / 停止 / 配置 / 试打一次。

位置放在「验证码」状态卡片下面。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

STATE_OLD = "	let domains: any = { domains: [], stats: {}, hasKey: false, keySource: 'none' };"
STATE_NEW = """	let domains: any = { domains: [], stats: {}, hasKey: false, keySource: 'none' };
	let ohmy: any = null;
	let ohmyBusy = false;
	let ohmyTest: any = null;"""

LOAD_OLD = """			try {
				domains = await getDomains(token());
			} catch {
				domains = { domains: [], stats: {}, hasKey: false };
			}"""
LOAD_NEW = """			try {
				domains = await getDomains(token());
			} catch {
				domains = { domains: [], stats: {}, hasKey: false };
			}
			try {
				ohmy = await getOhmy(token());
			} catch {
				ohmy = null;
			}"""

FUNCS_ANCHOR = "	async function saveDomainKey() {"
FUNCS = """	async function ohmyAction(action: 'install' | 'start' | 'stop') {
		ohmyBusy = true;
		try {
			if (action === 'install') {
				await installOhmy(token());
				toast.success('安装已开始，约 3-5 分钟（轮询状态看进度）');
			} else if (action === 'start') {
				const r = await startOhmy(token());
				toast[r?.ok ? 'success' : 'error'](r?.ok ? '已启动' : '启动失败，看日志');
			} else {
				await stopOhmy(token());
				toast.success('已停止');
			}
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '操作失败');
		}
		ohmyBusy = false;
	}

	async function ohmyTrySolve() {
		ohmyBusy = true;
		ohmyTest = null;
		try {
			// 用 Cloudflare 官方测试 sitekey：永远通过，纯粹验证链路
			const r = await solveOhmy(token(), {
				type: 'TurnstileTaskProxyless',
				websiteURL: 'https://demo.turnstile.workers.dev/',
				websiteKey: '1x00000000000000000000AA'
			});
			ohmyTest = r;
			toast[r?.ok ? 'success' : 'error'](r?.ok ? '链路正常，拿到 token' : '没拿到 token');
		} catch (err: any) {
			ohmyTest = { ok: false, error: err?.message };
			toast.error(err?.message ?? '测试失败');
		}
		ohmyBusy = false;
	}

	async function saveDomainKey() {"""

PANEL = """
			<div class="mt-3 rounded border border-gray-200 p-2 dark:border-gray-800">
				<div class="flex flex-wrap items-center gap-2">
					<span class="font-medium">OhMyCaptcha（本地打码）</span>
					{#if ohmy?.running}
						<span class="text-emerald-600">运行中 · 端口 {ohmy.port}</span>
					{:else if ohmy?.installed}
						<span class="text-amber-600">已安装 · 未运行</span>
					{:else if ohmy?.cloned}
						<span class="text-amber-600">已克隆 · 未安装</span>
					{:else}
						<span class="text-amber-600">未安装</span>
					{/if}
					{#if ohmy?.job?.running}
						<span class="text-blue-600">安装中…</span>
					{/if}
				</div>
				<div class="mt-1 text-xs text-gray-500 dark:text-gray-400">
					本机自建的 YesCaptcha 兼容服务（Playwright + 视觉模型），不花钱、不出网。
					Turnstile / hCaptcha / reCAPTCHA v2 用它比外部服务干净。
				</div>
				<div class="mt-2 flex flex-wrap gap-2 text-xs">
					<button
						class="rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
						on:click={() => ohmyAction('install')}
						disabled={ohmyBusy || ohmy?.job?.running}>安装/更新</button
					>
					<button
						class="rounded bg-emerald-600 px-2 py-1 text-white hover:bg-emerald-700 disabled:opacity-50"
						on:click={() => ohmyAction('start')}
						disabled={ohmyBusy || !ohmy?.installed || ohmy?.running}>启动</button
					>
					<button
						class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800"
						on:click={() => ohmyAction('stop')}
						disabled={ohmyBusy || !ohmy?.running}>停止</button
					>
					<button
						class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800"
						on:click={ohmyTrySolve}
						disabled={ohmyBusy || !ohmy?.running}>试打一次</button
					>
				</div>
				{#if ohmyTest}
					<div class="mt-2 rounded bg-gray-50 p-2 font-mono text-[11px] dark:bg-gray-900">
						{#if ohmyTest.ok}
							token: {(ohmyTest.response?.solution?.token ?? '').slice(0, 40)}…
						{:else}
							失败：{ohmyTest.error ?? ohmyTest.response?.errorCode ?? ohmyTest.stage}
						{/if}
					</div>
				{/if}
				{#if (ohmy?.job?.steps ?? []).length}
					<details class="mt-2 text-[11px] text-gray-500">
						<summary class="cursor-pointer">安装日志（{ohmy.job.steps.length} 条）</summary>
						<div class="mt-1 max-h-40 overflow-y-auto font-mono">
							{#each ohmy.job.steps as step}
								<div>{step.at?.slice(11, 19)} {step.message}</div>
							{/each}
						</div>
					</details>
				{/if}
			</div>
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "OhMyCaptcha（本地打码）" in t:
        print("已存在:", path)
        return

    assert STATE_OLD in t, f"state 锚点缺失: {path}"
    t = t.replace(STATE_OLD, STATE_NEW, 1)

    assert LOAD_OLD in t, f"load 锚点缺失: {path}"
    t = t.replace(LOAD_OLD, LOAD_NEW, 1)

    assert FUNCS_ANCHOR in t, f"funcs 锚点缺失: {path}"
    t = t.replace(FUNCS_ANCHOR, FUNCS, 1)

    old_import = """		setDomainMx
	} from '$lib/apis/deepai';"""
    new_import = """		setDomainMx,
		getOhmy,
		installOhmy,
		startOhmy,
		stopOhmy,
		solveOhmy
	} from '$lib/apis/deepai';"""
    assert old_import in t, f"import 锚点缺失: {path}"
    t = t.replace(old_import, new_import, 1)

    # 插在「验证码」卡片之后
    marker = """				<div class="rounded border border-gray-200 p-2 dark:border-gray-800">
					<div class="font-medium">验证码</div>"""
    idx = t.index(marker)
    end = t.index("			</div>", idx)
    t = t[:end] + PANEL + t[end:]

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加 OhMyCaptcha 卡片:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/RegisterSetup.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/RegisterSetup.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/RegisterSetup.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
