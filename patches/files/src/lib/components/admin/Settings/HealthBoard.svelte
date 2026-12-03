<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { getHealthBoard, runWarmup, runRecovery } from '$lib/apis/deepai';
	const token = () => localStorage.token ?? '';

	// 号池健康面板：只看「号还在不在、稳不稳」。
	//
	// 为什么单独一块：号池页关心「有多少号、能出多少 key」，
	// 这里关心「哪些号要挂了、哪些能捞回来」—— 是两个问题，混在一起谁都看不清。

	type AccountRow = {
		id: string;
		label: string;
		line: string;
		state: string;
		strikes: number;
		healthy: boolean;
		lastError: string | null;
		lastUsedAt: string | null;
		cooldownUntil: number;
		probation: { successes: number; failures: number; budget: number } | null;
	};

	let board: any = null;
	let loading = true;
	let busy = '';
	let error = '';
	let timer: any = null;

	const STATE_STYLE: Record<string, string> = {
		healthy: 'bg-green-50 text-green-700 dark:bg-green-900/30 dark:text-green-300',
		degraded: 'bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300',
		probation: 'bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300',
		quarantined: 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300',
		retired: 'bg-gray-200 text-gray-700 dark:bg-gray-700 dark:text-gray-300'
	};

	const STATE_LABEL: Record<string, string> = {
		healthy: '正常',
		degraded: '降级',
		probation: '观察期',
		quarantined: '隔离',
		retired: '下线'
	};

	const label = (state: string) => STATE_LABEL[state] ?? state;
	const style = (state: string) => STATE_STYLE[state] ?? STATE_STYLE.healthy;

	const load = async () => {
		error = '';
		const res = await getHealthBoard(token());
		if (!res) {
			error = '拿不到号池健康数据（网关可能没起）';
			loading = false;
			return;
		}
		board = res;
		loading = false;
	};

	const run = async (kind: 'warmup' | 'recovery') => {
		busy = kind;
		try {
			const fn = kind === 'warmup' ? runWarmup : runRecovery;
			const res = await fn(token(), {});
			if (!res) throw new Error('请求失败');
			if (kind === 'warmup') {
				toast.success(`养号：成功 ${res.ran ?? 0} 个，失败 ${res.failed ?? 0} 个`);
			} else {
				toast.success(`恢复：捞回 ${res.recovered ?? 0} 个，仍离线 ${res.stillOut ?? 0} 个`);
			}
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '执行失败');
		} finally {
			busy = '';
		}
	};

	const ago = (iso: string | null) => {
		if (!iso) return '从未';
		const ms = Date.now() - Date.parse(iso);
		if (!Number.isFinite(ms) || ms < 0) return '刚刚';
		const min = Math.floor(ms / 60000);
		if (min < 1) return '刚刚';
		if (min < 60) return `${min} 分钟前`;
		const hr = Math.floor(min / 60);
		if (hr < 24) return `${hr} 小时前`;
		return `${Math.floor(hr / 24)} 天前`;
	};

	onMount(() => {
		load();
		timer = setInterval(load, 15000);
	});
	onDestroy(() => timer && clearInterval(timer));

	$: summary = board?.summary ?? { total: 0, healthy: 0, degraded: 0, probation: 0, quarantined: 0, retired: 0 };
	$: rows = (board?.accounts ?? []) as AccountRow[];
	// 只把「不是完全正常」的排前面，正常的折叠在后面
	$: attention = rows.filter((row) => row.state !== 'healthy');
	$: rest = rows.filter((row) => row.state === 'healthy');
</script>

<div class="rounded-xl border border-gray-100 bg-white p-3 dark:border-gray-800 dark:bg-gray-900">
	<div class="mb-3 flex flex-wrap items-center justify-between gap-2">
		<div>
			<div class="text-sm font-medium">号池健康</div>
			<div class="text-[11px] text-gray-500 dark:text-gray-400">
				哪些号在降级、哪些能捞回来。每 15 秒自动刷新。
			</div>
		</div>
		<div class="flex gap-2">
			<button
				class="rounded-lg border border-gray-200 px-2.5 py-1 text-[11px] hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
				disabled={busy !== ''}
				on:click={() => run('warmup')}
			>
				{busy === 'warmup' ? '养号中…' : '跑一轮养号'}
			</button>
			<button
				class="rounded-lg border border-gray-200 px-2.5 py-1 text-[11px] hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
				disabled={busy !== ''}
				on:click={() => run('recovery')}
			>
				{busy === 'recovery' ? '恢复中…' : '跑一轮恢复'}
			</button>
			<button
				class="rounded-lg border border-gray-200 px-2.5 py-1 text-[11px] hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
				on:click={load}
			>
				刷新
			</button>
		</div>
	</div>

	{#if loading}
		<div class="py-4 text-center text-xs text-gray-500">加载中…</div>
	{:else if error}
		<div class="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-900/30 dark:text-red-300">
			{error}
		</div>
	{:else}
		<!-- 计数条 -->
		<div class="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
			{#each [
				{ key: 'healthy', label: '正常', value: summary.healthy },
				{ key: 'degraded', label: '降级', value: summary.degraded },
				{ key: 'probation', label: '观察期', value: summary.probation },
				{ key: 'quarantined', label: '隔离', value: summary.quarantined },
				{ key: 'retired', label: '下线', value: summary.retired }
			] as cell (cell.key)}
				<div class="rounded-lg border border-gray-100 px-2.5 py-2 dark:border-gray-800">
					<div class="text-[10px] text-gray-500 dark:text-gray-400">{cell.label}</div>
					<div class={`text-base font-semibold ${cell.value > 0 && cell.key !== 'healthy' ? 'text-amber-600 dark:text-amber-400' : ''}`}>
						{cell.value}
					</div>
				</div>
			{/each}
		</div>

		{#if attention.length === 0}
			<div class="rounded-lg bg-green-50 px-3 py-2 text-xs text-green-700 dark:bg-green-900/30 dark:text-green-300">
				所有 {summary.total} 个号都在正常服务。
			</div>
		{:else}
			<div class="mb-1 text-[11px] text-gray-500 dark:text-gray-400">
				{attention.length} 个号需要注意
			</div>
			<div class="overflow-x-auto">
				<table class="w-full text-left text-[11px]">
					<thead class="text-gray-500 dark:text-gray-400">
						<tr>
							<th class="py-1 pr-2 font-normal">账号</th>
							<th class="py-1 pr-2 font-normal">线路</th>
							<th class="py-1 pr-2 font-normal">状态</th>
							<th class="py-1 pr-2 font-normal">连续失败</th>
							<th class="py-1 pr-2 font-normal">观察期</th>
							<th class="py-1 pr-2 font-normal">最后错误</th>
						</tr>
					</thead>
					<tbody>
						{#each attention as row (row.id)}
							<tr class="border-t border-gray-100 dark:border-gray-800">
								<td class="py-1 pr-2">{row.label}</td>
								<td class="py-1 pr-2 text-gray-500">{row.line}</td>
								<td class="py-1 pr-2">
									<span class={`rounded px-1.5 py-0.5 ${style(row.state)}`}>{label(row.state)}</span>
								</td>
								<td class="py-1 pr-2">{row.strikes}</td>
								<td class="py-1 pr-2">
									{#if row.probation}
										{row.probation.successes}/{row.probation.budget}
										{#if row.probation.failures > 0}
											<span class="text-red-600">（{row.probation.failures} 失败）</span>
										{/if}
									{:else}
										—
									{/if}
								</td>
								<td class="max-w-[220px] truncate py-1 pr-2 text-gray-500" title={row.lastError ?? ''}>
									{row.lastError ?? '—'}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}

		{#if rest.length > 0}
			<details class="mt-2">
				<summary class="cursor-pointer text-[11px] text-gray-500 dark:text-gray-400">
					正常的 {rest.length} 个号
				</summary>
				<div class="mt-1 flex flex-wrap gap-1">
					{#each rest as row (row.id)}
						<span class="rounded bg-gray-50 px-1.5 py-0.5 text-[10px] text-gray-600 dark:bg-gray-800 dark:text-gray-300">
							{row.label} · {ago(row.lastUsedAt)}
						</span>
					{/each}
				</div>
			</details>
		{/if}
	{/if}
</div>
