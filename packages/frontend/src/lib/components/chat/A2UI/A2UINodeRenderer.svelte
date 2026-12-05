<script lang="ts">
	import LayoutNode from './nodes/LayoutNode.svelte';
	import TextNode from './nodes/TextNode.svelte';
	import TableNode from './nodes/TableNode.svelte';
	import ChartNode from './nodes/ChartNode.svelte';
	import ActionNode from './nodes/ActionNode.svelte';
	import InputNode from './nodes/InputNode.svelte';
	import type { NodeProps } from './renderHelpers';
	const MAX_DEPTH = 12;
	let {
		nodeId,
		surface,
		scope = undefined,
		itemIndex = undefined,
		depth = 0,
		ancestors = new Set<string>(),
		readOnly = false,
		disabled = false,
		onDataChange = undefined,
		onAction = undefined
	}: NodeProps = $props();
	const node = $derived(surface?.components?.[nodeId]);
	const isCycleOrTooDeep = $derived(depth > MAX_DEPTH || ancestors.has(nodeId));
</script>

{#if isCycleOrTooDeep}
	<div
		class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-2.5 py-1.5 text-xs text-gray-500 dark:text-gray-400"
	>
		Nested component depth limit reached ({nodeId})
	</div>
{:else if !node}
	<!-- Streaming placeholder when referenced child has not arrived yet -->
	<div class="h-4 w-24 animate-pulse rounded bg-gray-200/70 dark:bg-white/[0.06]"></div>
{:else if ['Column', 'Row', 'List', 'Card', 'Tabs', 'Modal'].includes(node.component)}
	<LayoutNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else if ['Divider', 'Text', 'Image', 'Icon', 'Video', 'AudioPlayer', 'Badge', 'Metric'].includes(node.component)}
	<TextNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else if node.component === 'Table'}
	<TableNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else if node.component === 'Chart'}
	<ChartNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else if node.component === 'Button'}
	<ActionNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else if ['TextField', 'CheckBox', 'ChoicePicker', 'Slider', 'DateTimeInput'].includes(node.component)}
	<InputNode
		{node}
		{nodeId}
		{surface}
		{scope}
		{itemIndex}
		{depth}
		{ancestors}
		{readOnly}
		{disabled}
		{onDataChange}
		{onAction}
	/>
{:else}
	<div
		class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
	>
		Unsupported component: {node.component}
	</div>
{/if}
