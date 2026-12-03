<script lang="ts">
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import {
		getRegisterReadiness,
		getMailhubConfig,
		saveMailhubConfig,
		probeMailhub,
		getMailPolicy,
		getSmsConfig,
		saveSmsConfig,
		getSmsBalance,
		startSocialRegister,
		importLineAccount,
		getDomains,
		getTransfurStatus,
		saveDomainKey as saveDomainKeyApi,
		syncDomains as syncDomainsApi,
		setDomainMx,
		getOhmy,
		installOhmy,
		startOhmy,
		stopOhmy,
		solveOhmy,
		getPigeon,
		savePigeonKey as savePigeonKeyApi,
		togglePigeon as togglePigeonApi
	} from '$lib/apis/deepai';

	// 注册前置面板。
	//
	// 背景：21 条线里 20 条一个账号都没有，点「开始注册」只会失败。
	// 失败原因（缺邮箱 / 缺验证码 / 注册机没装）以前藏在日志里，现在直接摆在这里，
	// 顺带把邮箱配置做成表单——不用再手改 data/mailhub.json。
	const token = () => localStorage.token ?? '';

	let loading = true;
	let saving = false;
	let probing = false;
	let readiness: any = null;
	let mail: any = null;
	let policy: any = null;
	let sms: any = { provider: '5sim', providers: [], detail: {} };
	let domains: any = { domains: [], stats: {}, hasKey: false, keySource: 'none' };
	let ohmy: any = null;
	let ohmyBusy = false;
	let ohmyTest: any = null;
	let pigeon: any = null;
	let pigeonKeyInput = '';
	let pigeonBusy = false;
	let transfur: any = null;
	let domainKeyInput = '';
	let mxHost = '';
	let domainBusy = false;
	let smsBalance: any = null;
	let socialAccounts = '';
	let socialProvider = 'google';
	let socialBusy = false;
	let giteeToken = '';
	let giteeBusy = false;

	let form = {
		provider: 'imap',
		host: '',
		user: '',
		password: '',
		domain: ''
	};

	const PROVIDERS = [
		{ id: 'imap', label: 'IMAP（自有域 catch-all，最稳）' },
		{ id: 'outlook', label: 'Outlook（accounts 文件）' },
		{ id: 'cloudflare', label: 'Cloudflare Worker' },
		{ id: 'duckmail', label: 'DuckMail' },
		{ id: 'manual', label: '手工（不取码）' }
	];

	async function load() {
		loading = true;
		try {
			const [r, m] = await Promise.all([getRegisterReadiness(token()), getMailhubConfig(token())]);
			readiness = r;
			mail = m;
			try {
				policy = await getMailPolicy(token());
			} catch {
				policy = null;
			}
			try {
				sms = await getSmsConfig(token());
			} catch {
				sms = null;
			}
			try {
				domains = await getDomains(token());
			} catch {
				domains = { domains: [], stats: {}, hasKey: false };
			}
			try {
				ohmy = await getOhmy(token());
			} catch {
				ohmy = null;
			}
			try {
				pigeon = await getPigeon(token());
			} catch {
				pigeon = null;
			}
			if (m?.provider) form.provider = m.provider;
			if (m?.detail?.host) form.host = m.detail.host;
			if (m?.detail?.user) form.user = m.detail.user;
			if (m?.domain) form.domain = m.domain;
		} catch (err: any) {
			toast.error(err?.message ?? '读取注册前置失败');
		}
		loading = false;
	}

	async function save() {
		saving = true;
		try {
			await saveMailhubConfig(token(), form);
			toast.success('邮箱配置已保存');
			form.password = '';
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '保存失败');
		}
		saving = false;
	}

	async function probe() {
		probing = true;
		try {
			const result = await probeMailhub(token());
			if (result?.ok) toast.success(`探活成功：${result?.report?.address ?? 'ok'}`);
			else toast.error(result?.report?.error ?? '探活失败');
		} catch (err: any) {
			toast.error(err?.message ?? '探活失败');
		}
		probing = false;
	}

	async function saveSms() {
		try {
			await saveSmsConfig(token(), {
				provider: sms?.provider || '5sim',
				api_key: '',
				country: '',
				operator: ''
			});
			toast.success('短信通道已保存');
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '保存失败');
		}
	}

	async function checkSmsBalance() {
		try {
			smsBalance = await getSmsBalance(token());
			if (smsBalance?.ok) toast.success(`余额：${smsBalance.balance} ${smsBalance.currency ?? ''}`);
			else toast.error(smsBalance?.error ?? '查询失败');
		} catch (err: any) {
			toast.error(err?.message ?? '查询失败');
		}
	}

	async function startSocial() {
		const accounts = socialAccounts
			.split('\n')
			.map((line) => line.trim())
			.filter(Boolean);
		if (!accounts.length) {
			toast.error('先粘贴 Google 账号（email:password[:totp]）');
			return;
		}
		socialBusy = true;
		try {
			await startSocialRegister(token(), { provider: socialProvider, accounts });
			toast.success('社交注册任务已启动');
		} catch (err: any) {
			toast.error(err?.message ?? '启动失败');
		}
		socialBusy = false;
	}

	async function importGitee() {
		if (!giteeToken.trim()) {
			toast.error('先粘贴 Gitee token');
			return;
		}
		giteeBusy = true;
		try {
			await importLineAccount(token(), 'giteeai', { email: 'gitee@local', apiKey: giteeToken.trim() });
			toast.success('已入池');
			giteeToken = '';
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '导入失败');
		}
		giteeBusy = false;
	}

	async function savePigeonKey() {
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

	async function ohmyAction(action: 'install' | 'start' | 'stop') {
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

	async function saveDomainKey() {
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

	onMount(load);
</script>

<div class="flex flex-col gap-4 text-sm">
	<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-2 flex flex-wrap items-center gap-2">
			<span class="font-medium">注册前置</span>
			{#if readiness}
				<span
					class="rounded px-1.5 py-0.5 text-[10px] {readiness.ready === readiness.total
						? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900 dark:text-emerald-200'
						: 'bg-amber-100 text-amber-700 dark:bg-amber-900 dark:text-amber-200'}"
				>
					{readiness.ready} / {readiness.total} 就绪
				</span>
			{/if}
			<button
				class="ml-auto rounded bg-gray-100 px-2 py-1 text-xs hover:bg-gray-200 disabled:opacity-50 dark:bg-gray-800 dark:hover:bg-gray-700"
				on:click={load}
				disabled={loading}>刷新</button
			>
		</div>

		{#if loading}
			<div class="text-xs text-gray-500">读取中…</div>
		{:else if readiness}
			<div class="mb-3 grid gap-2 text-xs md:grid-cols-2">
				<div class="rounded border border-gray-200 p-2 dark:border-gray-800">
					<div class="font-medium">邮箱通道</div>
					<div class="text-gray-500">
						{#if readiness.mail?.configured}
							{#if readiness.mail.mock}
								<span class="text-amber-600">占位服务</span> · {readiness.mail.provider}（不能真收信）
							{:else}
								<span class="text-emerald-600">已配置</span> · {readiness.mail.provider}
							{/if}
						{:else}
							<span class="text-amber-600">未配置</span> · 下面表单填完点保存
						{/if}
					</div>
				</div>
				<div class="rounded border border-gray-200 p-2 dark:border-gray-800">
					<div class="font-medium">验证码</div>
					<div class="text-gray-500">
						{#if readiness.captcha?.configured}
							{#if readiness.captcha.mock}
								<span class="text-amber-600">占位服务</span> · 返回的 token 上游不认
							{:else}
								<span class="text-emerald-600">已配置</span> ·
								{readiness.captcha.cloudProviders?.join(' / ')}
							{/if}
						{:else}
							<span class="text-amber-600">未配置</span> · 需要 data/captchahub.json 或本地 solver
						{/if}
		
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
			</div>
				</div>
			</div>

			<details class="mb-3">
				<summary class="cursor-pointer text-xs text-gray-600 dark:text-gray-300">
					逐条线状态（{readiness.lines?.length ?? 0} 条）
				</summary>
				<div class="mt-2 max-h-64 overflow-y-auto">
					<table class="w-full text-left text-xs">
						<thead class="text-gray-500">
							<tr>
								<th class="py-1 pr-2">线</th>
								<th class="py-1 pr-2">状态</th>
								<th class="py-1">缺什么</th>
							</tr>
						</thead>
						<tbody>
							{#each readiness.lines ?? [] as row}
								<tr class="border-t border-gray-100 dark:border-gray-900">
									<td class="py-1 pr-2">{row.name ?? row.id}</td>
									<td class="py-1 pr-2">
										{#if row.ready}
											<span class="text-emerald-600">就绪</span>
										{:else}
											<span class="text-amber-600">未就绪</span>
										{/if}
									</td>
									<td class="py-1 text-gray-500">
										{row.blockers?.length ? row.blockers.join('；') : '—'}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			</details>
		{/if}
	</div>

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

	<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-3 font-medium">邮箱配置（data/mailhub.json）</div>

		<div class="grid gap-2 text-xs md:grid-cols-2">
			<label class="flex flex-col gap-1">
				<span class="text-gray-500">类型</span>
				<select
					class="rounded border px-2 py-1 dark:bg-gray-900"
					bind:value={form.provider}
				>
					{#each PROVIDERS as provider}
						<option value={provider.id}>{provider.label}</option>
					{/each}
				</select>
			</label>

			<label class="flex flex-col gap-1">
				<span class="text-gray-500">域名（catch-all）</span>
				<input
					class="rounded border px-2 py-1 dark:bg-gray-900"
					bind:value={form.domain}
					placeholder="example.com"
				/>
			</label>

			{#if form.provider === 'imap'}
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">IMAP 主机</span>
					<input
						class="rounded border px-2 py-1 dark:bg-gray-900"
						bind:value={form.host}
						placeholder="imap.example.com"
					/>
				</label>
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">账号</span>
					<input
						class="rounded border px-2 py-1 dark:bg-gray-900"
						bind:value={form.user}
						placeholder="box@example.com"
					/>
				</label>
				<label class="flex flex-col gap-1 md:col-span-2">
					<span class="text-gray-500">
						密码 / 授权码（留空表示保持原值{mail?.detail?.hasPassword ? '，当前已配置' : ''}）
					</span>
					<input
						type="password"
						class="rounded border px-2 py-1 dark:bg-gray-900"
						bind:value={form.password}
						placeholder={mail?.detail?.hasPassword ? '已配置（留空则不改）' : '授权码'}
					/>
				</label>
			{/if}
		</div>

		<div class="mt-3 flex flex-wrap gap-2">
			<button
				class="rounded bg-blue-600 px-3 py-1 text-xs text-white hover:bg-blue-700 disabled:opacity-50"
				on:click={save}
				disabled={saving}>{saving ? '保存中…' : '保存'}</button
			>
			<button
				class="rounded bg-gray-200 px-3 py-1 text-xs hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800 dark:hover:bg-gray-700"
				on:click={probe}
				disabled={probing || !mail?.configured}>{probing ? '探活中…' : '探活'}</button
			>
			<span class="text-[11px] text-gray-500">
				探活只拿地址，不发信、不注册
			</span>
		</div>
	</div>
<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-3 font-medium">人工辅助</div>
		<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
			这几步上游要求真人，但可以压缩成「填框 + 点一下」。
		</div>

		<!-- 短信通道 -->
		<div class="mb-4 rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 flex flex-wrap items-center gap-2 text-xs">
				<span class="font-medium">短信通道（poe / aws / apple）</span>
				{#if sms?.configured}
					<span class="text-emerald-600">已配置 · {sms.provider}</span>
				{:else}
					<span class="text-amber-600">未配置</span>
				{/if}
			</div>
			<div class="grid gap-2 text-xs md:grid-cols-3">
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">平台</span>
					<select class="rounded border px-2 py-1 dark:bg-gray-900" bind:value={sms.provider}>
						{#each sms?.providers ?? [] as item}
							<option value={item.id}>{item.label}</option>
						{/each}
					</select>
				</label>
				<label class="flex flex-col gap-1 md:col-span-2">
					<span class="text-gray-500">API Key（留空表示不改）</span>
					<input
						type="password"
						class="rounded border px-2 py-1 dark:bg-gray-900"
						placeholder={sms?.detail?.hasKey ? `${sms.detail.keyPreview}（已配置）` : '粘贴 key'}
						on:input={(event) => (sms.apiKeyInput = event.currentTarget.value)}
					/>
				</label>
			</div>
			<div class="mt-2 flex flex-wrap gap-2 text-xs">
				<button
					class="rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700"
					on:click={async () => {
						try {
							await saveSmsConfig(token(), {
								provider: sms?.provider || '5sim',
								api_key: sms?.apiKeyInput || ''
							});
							toast.success('已保存');
							await load();
						} catch (err: any) {
							toast.error(err?.message ?? '保存失败');
						}
					}}>保存</button
				>
				<button
					class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={checkSmsBalance}>查余额</button
				>
				{#if smsBalance?.ok}
					<span class="text-gray-500">余额 {smsBalance.balance} {smsBalance.currency}</span>
				{/if}
			</div>
		</div>

		<!-- DeepAI 社交登录 -->
		<div class="mb-4 rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 text-xs font-medium">DeepAI 社交登录（只认 Google / Apple）</div>
			<div class="mb-2 grid gap-2 text-xs md:grid-cols-4">
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">类型</span>
					<select class="rounded border px-2 py-1 dark:bg-gray-900" bind:value={socialProvider}>
						<option value="google">Google</option>
						<option value="apple">Apple</option>
					</select>
				</label>
				<label class="flex flex-col gap-1 md:col-span-3">
					<span class="text-gray-500">账号（一行一个：email:password[:totp]）</span>
					<textarea
						class="h-20 rounded border px-2 py-1 font-mono dark:bg-gray-900"
						bind:value={socialAccounts}
						placeholder="me@gmail.com:password"
					/>
				</label>
			</div>
			<button
				class="rounded bg-blue-600 px-3 py-1 text-xs text-white hover:bg-blue-700 disabled:opacity-50"
				on:click={startSocial}
				disabled={socialBusy}>{socialBusy ? '启动中…' : '开始社交注册'}</button
			>
		</div>

		<!-- Gitee AI -->
		<div class="rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 text-xs font-medium">Gitee AI（没有注册机，只能导入 token）</div>
			<div class="flex flex-wrap items-end gap-2 text-xs">
				<label class="flex min-w-[240px] flex-1 flex-col gap-1">
					<span class="text-gray-500">个人令牌</span>
					<input
						type="password"
						class="rounded border px-2 py-1 font-mono dark:bg-gray-900"
						bind:value={giteeToken}
						placeholder="gitee token"
					/>
				</label>
				<button
					class="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
					on:click={importGitee}
					disabled={giteeBusy}>{giteeBusy ? '导入中…' : '导入号池'}</button
				>
			</div>
		</div>
	</div>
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
</div>
