<script lang="ts">
	import { onMount, onDestroy, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import {
		getPoeAccounts,
		deletePoeAccount,
		setPoeAccountStatus,
		getPoeRegister,
		startPoeRegister,
		stopPoeRegister,
		downloadPoeLog
	} from '$lib/apis/deepai';

	// 从 DeepAI.svelte 抽出来的独立面板。
	//
	// 为什么抽：Poe 是**另一条线**，池子、注册流程、凭据类型（p-b cookie）全都不一样。
	// 放在 DeepAI Code 页里会让人以为它们是一回事，而且一屏塞十几张卡片根本找不到。
	const i18n = getContext('i18n');
	const token = () => localStorage.token ?? '';
	let busy = '';

	const formatDuration = (seconds: number | null | undefined) => {
		if (seconds === null || seconds === undefined) return '—';
		const total = Math.max(0, Math.round(seconds));
		const minutes = Math.floor(total / 60);
		const rest = total % 60;
		return minutes > 0 ? `${minutes} 分 ${rest} 秒` : `${rest} 秒`;
	};

	// ------------------------------------------------------------- poe pool
	//
	// Poe is a separate pool with its own life cycle. Worth knowing before
	// reading the numbers: with no SMS provider every account stops at
	// email_verified/phone_required — Poe refuses to create the account until a
	// phone was verified recently. That is a Poe rule, not a bug here.

	let poe: any = null;
	let poeAccounts: any[] = [];
	let poeCounts: any = {};
	let poeTimer: any = null;
	let poeWasRunning = false;
	let poeCount = 1;
	let poeEngine: 'auto' | 'protocol' | 'browser' = 'protocol';
	let poeMail: 'tempmail_lol' | 'mailtm' | 'imap' | 'fixed' = 'tempmail_lol';
	let poeSms: 'off' | 'manual' | 'sms_activate' | 'smspool' = 'off';

	const poeJob = () => poe?.job ?? null;
	const poePct = () =>
		Math.max(0, Math.min(100, Math.round((poeJob()?.progress?.ratio ?? 0) * 100)));

	async function loadPoe() {
		try {
			const [job, pool] = await Promise.all([getPoeRegister(token()), getPoeAccounts(token(), 100)]);
			poe = job;
			poeAccounts = pool?.accounts ?? [];
			poeCounts = pool?.counts ?? {};
			const running = job?.running === true;
			if (running) {
				ensurePoePoller();
			} else if (poeWasRunning) {
				stopPoePoller();
				if ((poeJob()?.created ?? 0) > 0) toast.success('Poe 注册结束，账号已进独立号池');
			}
			poeWasRunning = running;
		} catch (err) {
			console.error(err);
		}
	}

	function ensurePoePoller() {
		if (poeTimer) return;
		poeTimer = setInterval(loadPoe, 3000);
	}

	function stopPoePoller() {
		if (!poeTimer) return;
		clearInterval(poeTimer);
		poeTimer = null;
	}

	async function startPoe() {
		busy = 'poe-start';
		try {
			poe = await startPoeRegister(token(), {
				count: Number(poeCount) || 1,
				engine: poeEngine,
				concurrency: 1,
				mailProvider: poeMail,
				mailDomains: [],
				smsProvider: poeSms,
				headless: true
			});
			poeWasRunning = true;
			ensurePoePoller();
			toast.success('Poe 注册已开始');
		} catch (err: any) {
			toast.error(err?.message ?? '启动失败');
		}
		busy = '';
	}

	async function stopPoe() {
		busy = 'poe-stop';
		try {
			poe = await stopPoeRegister(token());
			stopPoePoller();
			poeWasRunning = false;
			toast.success('已请求停止');
		} catch (err: any) {
			toast.error(err?.message ?? '停止失败');
		}
		busy = '';
	}

	async function removePoe(account: any) {
		if (!confirm(`移除 Poe 账号 ${account.email}？`)) return;
		busy = 'poe-' + account.id;
		try {
			await deletePoeAccount(token(), account.id);
			toast.success('已移除');
			await loadPoe();
		} catch (err: any) {
			toast.error(err?.message ?? '移除失败');
		}
		busy = '';
	}

	async function markPoe(account: any, status: string) {
		busy = 'poe-' + account.id;
		try {
			await setPoeAccountStatus(token(), account.email, status);
			await loadPoe();
		} catch (err: any) {
			toast.error(err?.message ?? '状态更新失败');
		}
		busy = '';
	}

	async function exportPoeLog() {
		try {
			const blob = await downloadPoeLog(token(), '');
			const url = URL.createObjectURL(blob);
			const anchor = document.createElement('a');
			anchor.href = url;
			anchor.download = 'poe-register.log';
			anchor.click();
			URL.revokeObjectURL(url);
			toast.success('日志已导出');
		} catch (err: any) {
			toast.error(err?.message ?? '导出失败');
		}
	}
</script>

<div class="flex flex-1 min-h-0 flex-col gap-5 overflow-y-auto scrollbar-hover pr-1.5 text-sm">
	<!-- poe pool -->
	<div class="rounded-xl border border-gray-100 p-4 dark:border-gray-800">
		<div class="mb-1 flex items-center gap-2">
			<span class="font-medium">Poe 号池（独立）</span>
			<span class="text-[11px] text-gray-400">
				凭据是 p-b cookie，和上面的 DeepAI api_key 池完全隔离
			</span>
		</div>
		<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
			Poe 的注册流程：邮箱验证码 → <span class="font-mono">Verify</span> → 要求手机号。
			<b>没有短信供应商时账号会停在</b> <span class="font-mono">email_verified</span> /
			<span class="font-mono">phone_required</span>，这是 Poe 的规则：它只给"最近验证过手机号"的会话建号。
		</div>

		<div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
			<label class="flex flex-col gap-1">
				<span class="text-xs text-gray-500 dark:text-gray-400">数量</span>
				<input
					type="number"
					min="1"
					max="50"
					bind:value={poeCount}
					class="w-full rounded-lg bg-transparent px-2 py-1.5 text-sm outline-none ring-1 ring-gray-200 dark:ring-gray-700"
				/>
			</label>
			<label class="flex flex-col gap-1">
				<span class="text-xs text-gray-500 dark:text-gray-400">引擎</span>
				<select
					bind:value={poeEngine}
					class="w-full rounded-lg bg-transparent px-2 py-1.5 text-sm outline-none ring-1 ring-gray-200 dark:ring-gray-700"
				>
					<option value="protocol">protocol（页内 GraphQL）</option>
					<option value="browser">browser（Camoufox 表单）</option>
					<option value="auto">auto</option>
				</select>
			</label>
			<label class="flex flex-col gap-1">
				<span class="text-xs text-gray-500 dark:text-gray-400">邮箱来源</span>
				<select
					bind:value={poeMail}
					class="w-full rounded-lg bg-transparent px-2 py-1.5 text-sm outline-none ring-1 ring-gray-200 dark:ring-gray-700"
				>
					<option value="tempmail_lol">tempmail.lol</option>
					<option value="mailtm">mail.tm</option>
					<option value="imap">自有域名 catch-all</option>
					<option value="fixed">固定地址 +tag</option>
				</select>
			</label>
			<label class="flex flex-col gap-1">
				<span class="text-xs text-gray-500 dark:text-gray-400">短信</span>
				<select
					bind:value={poeSms}
					class="w-full rounded-lg bg-transparent px-2 py-1.5 text-sm outline-none ring-1 ring-gray-200 dark:ring-gray-700"
				>
					<option value="off">off（停在手机号门槛）</option>
					<option value="manual">manual（手动输码）</option>
					<option value="sms_activate">sms-activate</option>
					<option value="smspool">smspool</option>
				</select>
			</label>
		</div>

		<div class="mt-3 flex flex-wrap items-center gap-2">
			<button
				class="rounded-lg bg-black px-3 py-1.5 text-sm text-white disabled:opacity-50 dark:bg-white dark:text-black"
				on:click={startPoe}
				disabled={busy === 'poe-start' || poe?.running}
			>
				开始 Poe 注册
			</button>
			{#if poe?.running}
				<button
					class="rounded-lg px-3 py-1.5 text-sm text-red-500 ring-1 ring-red-200 disabled:opacity-50 dark:ring-red-900"
					on:click={stopPoe}
					disabled={busy === 'poe-stop'}>停止</button
				>
			{/if}
			<button class="rounded-lg px-3 py-1.5 text-sm ring-1 ring-gray-200 dark:ring-gray-700" on:click={loadPoe}>
				刷新
			</button>
			<button
				class="rounded-lg px-3 py-1.5 text-sm ring-1 ring-gray-200 disabled:opacity-50 dark:ring-gray-700"
				on:click={exportPoeLog}
				disabled={!poeJob()}>导出日志</button
			>
			<span class="text-xs text-gray-500 dark:text-gray-400">
				验证 {poeCounts.email_verified ?? 0} · 待手机 {poeCounts.phone_required ?? 0} · 可用
				{poeCounts.active ?? 0} · 失效 {poeCounts.dead ?? 0}
			</span>
		</div>

		{#if poeJob()}
			<div class="mt-3">
				<div class="mb-1 flex items-center justify-between text-xs text-gray-500 dark:text-gray-400">
					<span>进度 {poeJob().created ?? 0}/{poeJob().requested ?? 0}（{poePct()}%）· {poeJob().status}</span>
					<span>
						{#if poe?.running && poeJob()?.progress?.etaSeconds !== null}
							预计剩余 {formatDuration(poeJob().progress?.etaSeconds)}
						{:else}
							用时 {formatDuration(poeJob().progress?.elapsedSeconds)}
						{/if}
					</span>
				</div>
				<div class="h-2 w-full overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800">
					<div
						class="h-full rounded-full {poeJob().status === 'running' ? 'bg-purple-500' : 'bg-green-500'}"
						style="width: {poePct()}%"
					></div>
				</div>
			</div>
			{#if (poeJob()?.lines ?? []).length > 0}
				<pre
					class="mt-2 max-h-40 overflow-y-auto rounded-lg bg-gray-50 p-2 font-mono text-[11px] leading-4 text-gray-600 dark:bg-gray-900 dark:text-gray-300">{(poeJob().lines ?? [])
						.slice(-60)
						.map((line: any) => `${line.at?.slice(11, 19) ?? ''} ${line.text}`)
						.join('\n')}</pre>
			{/if}
		{/if}

		{#if poeAccounts.length > 0}
			<div class="mt-3 max-h-64 overflow-y-auto">
				<table class="w-full text-xs">
					<thead class="sticky top-0 bg-white text-gray-500 dark:bg-gray-900 dark:text-gray-400">
						<tr>
							<th class="py-1 text-left font-normal">邮箱</th>
							<th class="py-1 text-left font-normal">状态</th>
							<th class="py-1 text-left font-normal">引擎</th>
							<th class="py-1 text-left font-normal">Cookie</th>
							<th></th>
						</tr>
					</thead>
					<tbody>
						{#each poeAccounts as account (account.id)}
							<tr class="border-t border-gray-100 dark:border-gray-800">
								<td class="py-1.5 font-mono">{account.email}</td>
								<td class="py-1.5">
									<span
										class={account.status === 'active'
											? 'text-green-600'
											: account.status === 'dead'
												? 'text-red-500'
												: 'text-amber-600'}>{account.status}</span
									>
								</td>
								<td class="py-1.5">{account.engine || '—'}</td>
								<td class="py-1.5">{(account.cookieNames ?? []).length} 个</td>
								<td class="py-1.5 text-right">
									{#if account.status !== 'active'}
										<button
											class="mr-2 text-green-600 disabled:opacity-50"
											on:click={() => markPoe(account, 'active')}
											disabled={busy === 'poe-' + account.id}>标记可用</button
										>
									{/if}
									<button
										class="text-red-500 disabled:opacity-50"
										on:click={() => removePoe(account)}
										disabled={busy === 'poe-' + account.id}>移除</button
									>
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	</div>
</div>
