<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	const token = () => localStorage.token ?? '';
	import {
		getLinesOverview,
		getLineStatus,
		startLineRegister,
		stopLineRegister,
		getLinePool,
		getLineKeys,
		applyLine,
		getLineConnect,
		downloadLineKeys,
		deleteLineAccount
	} from '$lib/apis/deepai';

	// 六条 OpenAI 兼容线的"每条一页"视图：左边是号池列表（等于侧边栏），右边是该线的独立页面。
	// `initial` 让路由页（/admin/pools/[line]）能直接指定打开哪条线。
	export let initial = '';

	let lines: any[] = [];
	let current = initial || '';
	let status: any = null;
	let pool: any = null;
	let keys: any[] = [];
	let connect: any = null;
	let loading = true;
	let busy = '';
	let timer: any = null;

	let count = 1;
	let domains = '';
	let keyName = '';
	let importEmail = '';
	let importKey = '';
	let revealed = '';

	// 按 kind 分组：注册机 / 反代线 / GPU 池 / 会话池 / 路由线
	const KIND_ORDER = ['registrar', 'openai-relay', 'gpu-pool', 'session-pool', 'router'];
	const KIND_LABEL: Record<string, string> = {
		registrar: '注册机',
		'openai-relay': '反代线',
		'gpu-pool': 'GPU 池',
		'session-pool': '会话池',
		router: '路由线'
	};

	const kindLabel = (kind: string) => {
		switch (kind) {
			case 'registrar':
				return '注册机';
			case 'gpu-pool':
				return 'GPU 池';
			case 'session-pool':
				return '会话池';
			default:
				return '反代线';
		}
	};

	const list = (value: string) =>
		String(value ?? '')
			.split(/[\s,]+/)
			.map((v) => v.trim())
			.filter(Boolean);

	async function loadOverview() {
		try {
			const r = await getLinesOverview(token());
			lines = r?.lines ?? [];
			if (current && !lines.some((line) => line.id === current)) current = '';
			if (!current && lines.length) current = initial || hashLine() || lines[0].id;
			syncHash(current);
		} catch (e: any) {
			lines = [];
			toast.error(e?.message ?? '读取线列表失败');
		}
		loading = false;
	}

	async function loadLine(id: string) {
		if (!id) return;
		try {
			const [st, pl, ks, cn] = await Promise.all([
				getLineStatus(token(), id),
				getLinePool(token(), id, 200),
				getLineKeys(token(), id),
				getLineConnect(token(), id).catch(() => null)
			]);
			status = st;
			pool = pl;
			keys = ks?.keys ?? [];
			connect = cn;
		} catch (e: any) {
			status = null;
			toast.error(e?.message ?? `读取 ${id} 失败`);
		}
	}

	// 每条线一个独立地址：`#/pools/<id>`。这样"号池"不再是 deepai 设置页里的内嵌块，
	// 而是可以被侧边栏直接指向、被收藏、被分享的独立页面。
	function syncHash(id: string) {
		if (typeof window === 'undefined') return;
		const target = id ? `#/pools/${id}` : '#/pools';
		if (window.location.hash !== target) window.history.replaceState(null, '', target);
	}

	function hashLine(): string {
		if (typeof window === 'undefined') return '';
		const match = /^#\/pools\/([a-z0-9_-]+)$/i.exec(window.location.hash || '');
		return match ? match[1] : '';
	}

	async function select(id: string) {
		if (id === current) return;
		current = id;
		syncHash(id);
		busy = 'switch';
		await loadLine(id);
		busy = '';
	}

	async function refresh() {
		await loadOverview();
		if (current) await loadLine(current);
	}

	async function startRegister() {
		busy = 'start';
		try {
			await startLineRegister(token(), current, {
				count,
				concurrency: 1,
				mail_provider: 'imap',
				mail_domains: list(domains),
				key_name: keyName,
				proxies: [],
				verify_email: true,
				export: 'keys'
			});
			toast.success(`已启动 ${current} 注册`);
			await loadLine(current);
		} catch (e: any) {
			toast.error(e?.message ?? '启动失败');
		} finally {
			busy = '';
		}
	}

	async function stopRegister() {
		busy = 'stop';
		try {
			await stopLineRegister(token(), current);
			toast.success('已停止');
			await loadLine(current);
		} catch (e: any) {
			toast.error(e?.message ?? '停止失败');
		} finally {
			busy = '';
		}
	}

	async function exportKeys() {
		busy = 'export';
		try {
			const r = await applyLine(token(), current);
			toast.success(`已导出 ${r?.keys ?? 0} 把 Key`);
			await loadLine(current);
		} catch (e: any) {
			toast.error(e?.message ?? '导出失败');
		} finally {
			busy = '';
		}
	}

	async function download() {
		busy = 'download';
		try {
			const blob = await downloadLineKeys(token(), current, 'keys');
			const url = URL.createObjectURL(blob);
			const a = document.createElement('a');
			a.href = url;
			a.download = `${current}-keys.txt`;
			a.click();
			URL.revokeObjectURL(url);
			toast.success('已下载');
		} catch (e: any) {
			toast.error(e?.message ?? '下载失败');
		} finally {
			busy = '';
		}
	}

	async function manualImport() {
		if (!importEmail) {
			toast.error('要填邮箱');
			return;
		}
		busy = 'import';
		try {
			await importLineAccount(token(), current, { email: importEmail, apiKey: importKey });
			toast.success('已入池');
			importEmail = '';
			importKey = '';
			await loadLine(current);
		} catch (e: any) {
			toast.error(e?.message ?? '入池失败');
		} finally {
			busy = '';
		}
	}

	async function removeAccount(id: string) {
		if (!confirm('从号池移除这个账号？')) return;
		busy = `del-${id}`;
		try {
			await deleteLineAccount(token(), current, id);
			await loadLine(current);
		} catch (e: any) {
			toast.error(e?.message ?? '移除失败');
		} finally {
			busy = '';
		}
	}

	function copy(value: string) {
		navigator.clipboard?.writeText(value).then(
			() => toast.success('已复制'),
			() => toast.error('复制失败')
		);
	}

	const badge = (ok: boolean, text: string) =>
		ok
			? `rounded bg-emerald-100 px-2 py-0.5 text-[11px] text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300`
			: `rounded bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600 dark:bg-gray-800 dark:text-gray-300`;

	function lineBadge(row: any) {
		if (row.running) return `rounded bg-blue-100 px-1.5 py-0.5 text-[10px] text-blue-700 dark:bg-blue-900/40 dark:text-blue-300`;
		if ((row.stats?.total ?? 0) > 0) return `rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300`;
		return `rounded bg-gray-100 px-1.5 py-0.5 text-[10px] text-gray-500 dark:bg-gray-800 dark:text-gray-400`;
	}

	onMount(async () => {
		await loadOverview();
		if (current) await loadLine(current);
		timer = setInterval(async () => {
			await loadOverview();
			if (current) {
				const row = lines.find((l) => l.id === current);
				if (row?.running || status?.running) await loadLine(current);
			}
		}, 5000);
	});

	onDestroy(() => {
		if (timer) clearInterval(timer);
	});

	// `kind` 让侧边栏可以直接打开"某个种类"（如 #/pools/registrar）
	export let kind = '';

	$: kindOf = (row: any) => String(row?.kind || 'openai-relay');
	$: activeKind = kind || '';
	$: visibleLines = activeKind ? lines.filter((row) => kindOf(row) === activeKind) : lines;
	$: groups = KIND_ORDER.map((id) => ({
		id,
		label: KIND_LABEL[id] || id,
		rows: visibleLines.filter((row) => kindOf(row) === id)
	})).filter((group) => group.rows.length);
	$: active = lines.find((l) => l.id === current) ?? null;
	const registrarLabel = (type: string) =>
		({
			protocol: '协议注册',
			browser: '浏览器注册',
			none: '无需注册',
			external: '手工导入',
			unknown: '未登记'
		})[type] ?? type ?? '未登记';

</script>

<!-- shrink-0：父级是 flex 列 + overflow-y-auto，grid 会被压成高度 0，
     结果下面的「各线专属卡片」区块直接盖上来（实测 getBoundingClientRect().height === 0）。
     去掉 min-h-0 并禁止收缩，让它按内容撑开。 -->
<div class="mt-4 grid shrink-0 gap-4 md:grid-cols-[220px_1fr]">
	<!-- 左栏：每条线一个入口（等于"号池侧边栏"） -->
	<div class="rounded-lg border border-gray-200 p-2 dark:border-gray-800">
		<div class="mb-2 flex items-center justify-between px-1">
			<div class="text-sm font-medium">号池</div>
			<button class="text-xs text-blue-600 hover:underline" on:click={refresh}>刷新</button>
		</div>
		{#if loading}
			<div class="px-1 py-2 text-xs text-gray-500">读取中…</div>
		{:else}
			<!-- 分组渲染：每条线归属一个 kind，不再平铺成一坨 -->
			<div class="max-h-[60vh] space-y-2 overflow-y-auto pr-1" data-testid="pool-group-rail">
				{#each groups as group (group.id)}
					<div data-group={group.id}>
						<div class="mb-1 flex items-center justify-between px-1 text-[10px] uppercase tracking-wide text-gray-400">
							<span>{group.label}</span>
							<span>{group.rows.length}</span>
						</div>
						<ul class="space-y-1">
							{#each group.rows as row (row.id)}
								<li>
									<button
										class="flex w-full items-center justify-between gap-2 rounded px-2 py-1.5 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-800 {row.id ===
										current
											? 'bg-gray-100 font-medium dark:bg-gray-800'
											: ''}"
										on:click={() => select(row.id)}
										disabled={busy === 'switch'}
									>
										<span class="truncate">{row.displayName || row.name}</span>
										<span class="flex items-center gap-1">
											<span class="text-[10px] text-gray-500">{row.stats?.total ?? 0}</span>
											<span class={lineBadge(row)}>{row.running ? '跑' : row.stats?.keys ?? 0}</span>
										</span>
									</button>
								</li>
							{/each}
						</ul>
					</div>
				{/each}
				{#if !groups.length}
					<div class="px-1 py-2 text-xs text-gray-500">这个分类下还没有线。</div>
				{/if}
			</div>
		{/if}
	</div>

	<!-- 右栏：选中这条线的独立页面 -->
	<div class="min-h-0 min-w-0 rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		{#if !active}
			<div class="text-sm text-gray-500">选一条线查看号池。</div>
		{:else}
			<div class="mb-3 flex flex-wrap items-center gap-2">
				<div class="text-sm font-medium">{active.displayName || active.name}</div>
				<span class="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] text-gray-600 dark:bg-gray-800 dark:text-gray-300">
					{kindLabel(active.kind)}
				</span>
				<span class={badge(active.running, active.running ? '注册中' : '空闲')}>
					{status?.job?.status ?? '空闲'}
				</span>
				<span class="text-xs text-gray-500">
					{active.stats?.total ?? 0} 号 / {active.stats?.keys ?? 0} Key / 健康 {active.stats?.active ?? 0}
				</span>
				{#if active.anonymous}<span class="text-[11px] text-gray-500">匿名线（不需要 Key）</span>{/if}
				{#if active.freeSuffix}<span class="text-[11px] text-gray-500">免费后缀 {active.freeSuffix}</span>{/if}
			</div>

			<!-- 使用说明：名字 / 怎么用 / 注意什么 / 注册机在哪 -->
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

					<!-- 注册前置：缺什么直接说，不用点一次失败才知道 -->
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

			{#if active.kind && active.kind !== 'openai-relay'}
				<div class="mb-3 rounded border border-dashed border-gray-300 p-3 text-xs text-gray-600 dark:border-gray-700 dark:text-gray-300">
					<div class="mb-1 font-medium">这条线不是 OpenAI 兼容反代线（{kindLabel(active.kind)}）</div>
					<div class="mb-2">
						{active.kind === 'registrar'
							? '它是"注册机"：账号池 + 浏览器/协议注册，产出凭据后由别的线消费。'
							: active.kind === 'gpu-pool'
								? '它是 GPU 资源池：换取实例与算力券，没有 /v1 反代面。'
								: '它是会话池：复用已登录会话转发，不产出 API Key。'}
					</div>
					{#if active.adminPath}
						<div class="text-[11px] text-gray-500">管理面：<code>{active.adminPath}</code></div>
					{/if}
				</div>
			{/if}

			<div class="mb-3 grid grid-cols-2 gap-2 text-xs md:grid-cols-4" class:hidden={active.kind && active.kind !== 'openai-relay'}>
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">数量</span>
					<input type="number" min="1" bind:value={count} class="rounded border px-2 py-1 dark:bg-gray-900" />
				</label>
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">Key 名称</span>
					<input bind:value={keyName} placeholder="dcg" class="rounded border px-2 py-1 dark:bg-gray-900" />
				</label>
				<label class="flex flex-col gap-1 md:col-span-2">
					<span class="text-gray-500">邮箱域名（一次性域名多数会被拒）</span>
					<input bind:value={domains} placeholder="example.com" class="rounded border px-2 py-1 dark:bg-gray-900" />
				</label>
			</div>

			<div class="mb-3 flex flex-wrap gap-2">
				<button
					class="rounded bg-blue-600 px-3 py-1 text-xs text-white hover:bg-blue-700 disabled:opacity-50"
					on:click={startRegister}
					disabled={active.running || busy === 'start'}
				>
					{busy === 'start' ? '启动中…' : '开始注册'}
				</button>
				<button
					class="rounded bg-gray-200 px-3 py-1 text-xs hover:bg-gray-300 disabled:opacity-50 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={stopRegister}
					disabled={!active.running || busy === 'stop'}>停止</button
				>
				<button
					class="rounded bg-gray-200 px-3 py-1 text-xs hover:bg-gray-300 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={exportKeys}
					disabled={busy === 'export'}>导出并接入</button
				>
				<button
					class="rounded bg-gray-200 px-3 py-1 text-xs hover:bg-gray-300 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={download}
					disabled={busy === 'download'}>下载 Key</button
				>
			</div>

			{#if connect}
				<div class="mb-3 rounded border border-dashed border-gray-300 p-2 text-[11px] dark:border-gray-700">
					<div class="text-gray-500">接入（OpenAI 兼容）</div>
					<div class="font-mono">Base: {connect.gatewayBase}</div>
					<div class="font-mono">上游: {connect.upstreamBase}</div>
					<div class="text-gray-500">
						Key 前缀 {connect.keyPrefix || '（匿名）'}；网关 Key {connect.gatewayKeyPrefix || '—'}
					</div>
				</div>
			{/if}

			<div class="mb-3 flex flex-wrap items-end gap-2 text-xs">
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">手工入池 · 邮箱</span>
					<input bind:value={importEmail} class="rounded border px-2 py-1 dark:bg-gray-900" />
				</label>
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">上游 Key</span>
					<input bind:value={importKey} class="rounded border px-2 py-1 font-mono dark:bg-gray-900" />
				</label>
				<button
					class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={manualImport}
					disabled={busy === 'import'}>入池</button
				>
			</div>

			{#if keys.length}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-[11px]">
						<thead class="text-gray-500">
							<tr>
								<th class="py-1 pr-3">邮箱</th>
								<th class="py-1 pr-3">Key</th>
								<th class="py-1 pr-3">已验证</th>
								<th class="py-1 pr-3">来源注册机</th>
					<th class="py-1 pr-3">网关 Key</th>
								<th class="py-1"></th>
							</tr>
						</thead>
						<tbody>
							{#each keys.slice(0, 30) as row}
								<tr class="border-t border-gray-100 dark:border-gray-900">
									<td class="py-1 pr-3">{row.email}</td>
									<td class="py-1 pr-3 font-mono">{row.apiKeyPreview || '—'}</td>
									<td class="py-1 pr-3">{row.emailVerified ? '是' : '否'}</td>
									<td class="py-1 pr-3 text-xs text-gray-500">{active.registrar?.label ?? '—'}</td>
									<td class="py-1 pr-3 font-mono">{row.gatewayKey?.prefix ?? '—'}</td>
									<td class="py-1 text-right">
										<button
											class="text-red-500 hover:underline"
											on:click={() => removeAccount(row.id)}
											disabled={busy === `del-${row.id}`}>移除</button
										>
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{:else}
				<div class="text-xs text-gray-500">
					号池是空的：跑一次注册，或用上面的"手工入池"。
				</div>
			{/if}

			{#if status?.job?.lines?.length}
				<div class="mt-3 max-h-40 overflow-y-auto rounded bg-gray-50 p-2 font-mono text-[10px] leading-4 dark:bg-gray-900">
					{#each status.job.lines.slice(-25) as line}
						<div>{line.at?.slice(11, 19)} {line.text}</div>
					{/each}
				</div>
			{/if}
		{/if}
	</div>
</div>
