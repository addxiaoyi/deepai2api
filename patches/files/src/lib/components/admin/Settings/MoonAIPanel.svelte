<script lang="ts">
	// MoonAI 是独立的一条线（tools/moonai-reg + /p/moonai/v1）。
	// 它原本挂在 DeepAI Code 页底部，现在单独一个设置页签，语义上不再混在一起。
	import MoonAI from '$lib/components/admin/Settings/MoonAI.svelte';
</script>

<div class="flex flex-1 min-h-0 flex-col overflow-y-auto pr-1">
	<MoonAI />
</div>
