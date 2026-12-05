<svelte:options runes={true} />

<script lang="ts">
	import { sidebarWidth } from '$lib/stores';
	import { getContext } from 'svelte';
	import { MIN_WIDTH, MAX_WIDTH, resizeSidebar } from './sidebarResize';
	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex (The focusable separator supports the ARIA window splitter keyboard controls.) -->
<div
	class="relative flex items-center justify-center group border-r border-gray-50 dark:border-gray-850/30 hover:border-gray-200 dark:hover:border-gray-800 transition z-20 bg-transparent p-0 appearance-none"
	id="sidebar-resizer"
	use:resizeSidebar
	role="separator"
	tabindex="0"
	aria-label={$i18n.t('Resize panel')}
	aria-orientation="vertical"
	aria-valuenow={$sidebarWidth}
	aria-valuemin={MIN_WIDTH}
	aria-valuemax={MAX_WIDTH}
>
	<div
		class=" absolute -left-1.5 -right-1.5 -top-0 -bottom-0 z-20 cursor-col-resize bg-transparent"
		style="touch-action: none;"
	></div>
</div>
