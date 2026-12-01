<script lang="ts">
	import AdminPoolsPage from '$lib/components/admin/Settings/AdminPoolsPage.svelte';

	// `/admin/pools/<line>`：每条线一个真实路由（刷新、收藏、直接分享都能打开对应线）。
	// 这里不用 $app/stores，直接读 pathname，避免组件在非 SvelteKit 环境（预览/测试）里炸。
	const KINDS = ['registrar', 'openai-relay', 'gpu-pool', 'session-pool', 'router'];

	/** 路径段可能是线 id（kilo），也可能是种类（registrar）。 */
	function segment(): string {
		if (typeof window === 'undefined') return '';
		const match = /\/admin\/pools\/([a-z0-9_-]+)/i.exec(window.location.pathname || '');
		if (match) return match[1];
		const hash = /#\/pools\/([a-z0-9_-]+)/i.exec(window.location.hash || '');
		return hash ? hash[1] : '';
	}

	const seg = segment();
	const isKind = KINDS.includes(seg);
	let line = isKind ? '' : seg;
	let kind = isKind ? seg : '';
</script>

<AdminPoolsPage {line} {kind} />
