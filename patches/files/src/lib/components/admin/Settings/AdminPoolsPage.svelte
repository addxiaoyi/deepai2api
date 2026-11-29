<script lang="ts">
	import LinePools from '$lib/components/admin/Settings/LinePools.svelte';
	import Pools from '$lib/components/admin/Settings/Pools.svelte';

	// 独立的"号池中心"页面。
	//
	// 为什么独立：以前所有线的号池/注册机都塞在 DeepAI 设置页底部，一屏挤十几张卡片，
	// 既找不到也点不准。现在：
	//   * 左栏 = 所有线（按 kind 分类：反代线 / 注册机 / GPU 池 / 会话池）
	//   * 右栏 = 该线自己的页面，地址是 #/pools/<line>，可收藏/分享
	//   * 下面是各线专属卡片（DeepAI 社交登录、AMD 算力券、Quickwork 会话等）
	export let line = '';
</script>

<div class="flex flex-col gap-4">
	<div class="flex flex-wrap items-end justify-between gap-2">
		<div>
			<div class="text-lg font-medium">号池中心</div>
			<div class="text-xs text-gray-500 dark:text-gray-400">
				每条线一个独立页面：注册机、号池、Key、反代探针。地址形如 <code>#/pools/kilo</code>。
			</div>
		</div>
		<a class="text-xs text-blue-600 hover:underline" href="#/pools" on:click|preventDefault={() => (window.location.hash = '#/pools')}>
			回到总览
		</a>
	</div>

	<LinePools initial={line} />

	<div class="border-t border-gray-100 pt-4 dark:border-gray-800">
		<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">各线专属卡片（社交登录 / 算力券 / 会话中继 / 注册机）</div>
		<Pools />
	</div>
</div>
