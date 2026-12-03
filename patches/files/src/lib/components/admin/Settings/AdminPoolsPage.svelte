<script lang="ts">
	import LinePools from '$lib/components/admin/Settings/LinePools.svelte';
	import Pools from '$lib/components/admin/Settings/Pools.svelte';
	import RegisterSetup from '$lib/components/admin/Settings/RegisterSetup.svelte';
	import HealthBoard from '$lib/components/admin/Settings/HealthBoard.svelte';

	// 号池中心。两种用法：
	//
	//   1) 独立页面  /admin/pools、/admin/pools/<line|kind>
	//      完整形态：标题 + 种类页签 + 分组左栏 + 各线专属卡片
	//   2) 嵌进 Settings 侧边栏（registrar / openai-relay / gpu-pool / session-pool 四个页签）
	//      精简形态：只给该 kind 的线列表，标题与页签都省掉（侧边栏已经表达了这些信息）
	export let line = '';
	export let kind = '';
	// 嵌在 Settings 侧边栏里时，别重复大标题与页签
	export let embedded = false;

	const KIND_TABS: Array<{ id: string; label: string }> = [
		{ id: '', label: '全部' },
		{ id: 'registrar', label: '注册机' },
		{ id: 'openai-relay', label: '反代线' },
		{ id: 'gpu-pool', label: 'GPU 池' },
		{ id: 'session-pool', label: '会话池' }
	];
</script>

<div class="flex h-full min-h-0 flex-col gap-4 overflow-y-auto pr-1">
	{#if !embedded}
		<div class="flex flex-wrap items-end justify-between gap-2">
			<div>
				<div class="text-lg font-medium">号池中心</div>
				<div class="text-xs text-gray-500 dark:text-gray-400">
					每条线一个独立页面：注册机、号池、Key、反代探针。地址形如 <code>#/pools/kilo</code>。
				</div>
			</div>
			<a
				class="text-xs text-blue-600 hover:underline"
				href="#/pools"
				on:click|preventDefault={() => (window.location.hash = '#/pools')}
			>
				回到总览
			</a>
		</div>

		<!-- 按种类切换：地址形如 #/pools/registrar，可直接从侧边栏跳进来 -->
		<div class="flex flex-wrap gap-1" data-testid="pool-kind-tabs">
			{#each KIND_TABS as tab (tab.id)}
				<button
					class="rounded-full border px-2.5 py-1 text-[11px] transition {kind === tab.id
						? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300'
						: 'border-gray-200 text-gray-600 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800'}"
					on:click={() => (window.location.hash = tab.id ? `#/pools/${tab.id}` : '#/pools')}
				>
					{tab.label}
				</button>
			{/each}
		</div>
	{/if}

	<!-- 号池健康：每个页签都该先看到「号还活着吗」 -->
	<HealthBoard />

	<!-- 注册机页签顶部：先说清楚能不能注册，再给邮箱配置 -->
	{#if kind === 'registrar'}
		<RegisterSetup />
	{/if}

	<LinePools initial={line} {kind} />

	{#if !embedded}
		<div class="border-t border-gray-100 pt-4 dark:border-gray-800">
			<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
				各线专属卡片（社交登录 / 算力券 / 会话中继 / 注册机）
			</div>
			<Pools />
		</div>
	{/if}
</div>