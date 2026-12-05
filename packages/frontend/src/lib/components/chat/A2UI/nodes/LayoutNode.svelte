<script lang="ts">
	import A2UINodeRenderer from '../A2UINodeRenderer.svelte';
	import { resolveScopedPath } from '../pointer';
	import type { A2UITabItem } from '../types';
	import {
		type NodeProps,
		createValueResolver,
		mapAlignClass,
		mapJustifyClass,
		isListTemplate
	} from '../renderHelpers';
	import type { A2UIComponentNode } from '../types';
	let {
		node,
		nodeId,
		surface,
		scope,
		itemIndex,
		depth,
		ancestors,
		readOnly,
		disabled,
		onDataChange,
		onAction
	}: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString, resolveNumber } = createValueResolver(() => ({
		surface,
		scope,
		itemIndex
	}));
	const MAX_LIST_ITEMS = 500;
	let activeTabIndex = $state(0);
	let modalOpen = $state(false);
	const nextAncestors = $derived.by(() => {
		const set = new Set(ancestors);
		set.add(nodeId);
		return set;
	});
	function getChildFlexStyle(childId: string): string {
		const childNode = surface?.components?.[childId];
		const w = childNode?.weight;
		if (typeof w === 'number' && Number.isFinite(w) && w > 0) {
			return `flex: ${w} 1 0%; min-width: 0;`;
		}
		return '';
	}
</script>

{#if node.component === 'Column'}
	{@const gap = resolveNumber(node.gap, 12)}
	<div
		class={`flex flex-col ${mapAlignClass(node.align ?? node.alignment, 'col')} ${mapJustifyClass(node.justify ?? node.distribution)}`}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class="w-full min-w-0" style={getChildFlexStyle(childId)}>
					<A2UINodeRenderer
						nodeId={childId}
						{surface}
						{scope}
						{itemIndex}
						depth={depth + 1}
						ancestors={nextAncestors}
						{readOnly}
						{disabled}
						{onDataChange}
						{onAction}
					/>
				</div>
			{/each}
		{:else if isListTemplate(node.children)}
			{@const tpl = node.children}
			{@const listPath = resolveScopedPath(tpl.path, scope)}
			{@const items = resolveProp({ '@path': tpl.path })}
			{#if Array.isArray(items)}
				{#each items.slice(0, MAX_LIST_ITEMS) as _item, idx (idx)}
					<div class="w-full min-w-0">
						<A2UINodeRenderer
							nodeId={tpl.componentId}
							{surface}
							scope={`${listPath}/${idx}`}
							itemIndex={idx}
							depth={depth + 1}
							ancestors={nextAncestors}
							{readOnly}
							{disabled}
							{onDataChange}
							{onAction}
						/>
					</div>
				{/each}
			{/if}
		{/if}
	</div>
{:else if node.component === 'Row'}
	{@const gap = resolveNumber(node.gap, 12)}
	{@const shouldWrap = node.wrap !== false}
	<div
		class={`flex flex-row ${shouldWrap ? 'flex-wrap' : 'flex-nowrap overflow-x-auto'} ${mapAlignClass(node.align ?? node.alignment, 'row')} ${mapJustifyClass(node.justify ?? node.distribution)}`}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class="min-w-0" style={getChildFlexStyle(childId)}>
					<A2UINodeRenderer
						nodeId={childId}
						{surface}
						{scope}
						{itemIndex}
						depth={depth + 1}
						ancestors={nextAncestors}
						{readOnly}
						{disabled}
						{onDataChange}
						{onAction}
					/>
				</div>
			{/each}
		{/if}
	</div>
{:else if node.component === 'List'}
	{@const orientation = resolveString(node.orientation ?? node.direction, 'vertical').toLowerCase()}
	{@const isHorizontal = orientation === 'horizontal'}
	{@const gap = resolveNumber(node.gap, 10)}
	<div
		class={isHorizontal ? 'flex flex-row overflow-x-auto pb-1' : 'flex flex-col'}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class={isHorizontal ? 'shrink-0' : 'w-full min-w-0'}>
					<A2UINodeRenderer
						nodeId={childId}
						{surface}
						{scope}
						{itemIndex}
						depth={depth + 1}
						ancestors={nextAncestors}
						{readOnly}
						{disabled}
						{onDataChange}
						{onAction}
					/>
				</div>
			{/each}
		{:else if isListTemplate(node.children)}
			{@const tpl = node.children}
			{@const listPath = resolveScopedPath(tpl.path, scope)}
			{@const items = resolveProp({ '@path': tpl.path })}
			{#if Array.isArray(items) && items.length > 0}
				{#each items.slice(0, MAX_LIST_ITEMS) as _item, idx (idx)}
					<div class={isHorizontal ? 'shrink-0' : 'w-full min-w-0'}>
						<A2UINodeRenderer
							nodeId={tpl.componentId}
							{surface}
							scope={`${listPath}/${idx}`}
							itemIndex={idx}
							depth={depth + 1}
							ancestors={nextAncestors}
							{readOnly}
							{disabled}
							{onDataChange}
							{onAction}
						/>
					</div>
				{/each}
				{#if items.length > MAX_LIST_ITEMS}
					<div class="text-xs text-gray-500 dark:text-gray-400">
						Showing first {MAX_LIST_ITEMS} of {items.length} items
					</div>
				{/if}
			{:else}
				<div
					class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-4 text-center text-xs text-gray-500 dark:text-gray-400"
				>
					No items
				</div>
			{/if}
		{/if}
	</div>
{:else if node.component === 'Card'}
	{@const cardTitle = resolveString(node.title, '')}
	{@const cardSubtitle = resolveString(node.subtitle ?? node.description, '')}
	<div
		class="rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/80 dark:bg-white/[0.03] p-4"
	>
		{#if cardTitle || cardSubtitle}
			<div class="mb-3 space-y-0.5">
				{#if cardTitle}
					<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">{cardTitle}</div>
				{/if}
				{#if cardSubtitle}
					<div class="text-xs text-gray-500 dark:text-gray-400">{cardSubtitle}</div>
				{/if}
			</div>
		{/if}
		{#if typeof node.child === 'string'}
			<A2UINodeRenderer
				nodeId={node.child}
				{surface}
				{scope}
				{itemIndex}
				depth={depth + 1}
				ancestors={nextAncestors}
				{readOnly}
				{disabled}
				{onDataChange}
				{onAction}
			/>
		{:else if Array.isArray(node.children)}
			<div class="flex flex-col gap-3">
				{#each node.children as childId (childId)}
					<A2UINodeRenderer
						nodeId={childId}
						{surface}
						{scope}
						{itemIndex}
						depth={depth + 1}
						ancestors={nextAncestors}
						{readOnly}
						{disabled}
						{onDataChange}
						{onAction}
					/>
				{/each}
			</div>
		{/if}
	</div>
{:else if node.component === 'Tabs'}
	{@const tabs = Array.isArray(node.tabs) ? (node.tabs as A2UITabItem[]) : []}
	{@const safeIndex = tabs.length > 0 ? Math.min(activeTabIndex, tabs.length - 1) : 0}
	<div class="w-full space-y-3">
		<div
			role="tablist"
			class="flex flex-wrap gap-1 border-b border-gray-200/80 dark:border-white/[0.08] pb-2"
		>
			{#each tabs as tab, idx (idx)}
				{@const tabLabel = resolveString(tab.title, `Tab ${idx + 1}`)}
				{@const selected = idx === safeIndex}
				<button
					type="button"
					role="tab"
					aria-selected={selected}
					onclick={() => (activeTabIndex = idx)}
					class={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
						selected
							? 'bg-gray-900 text-white dark:bg-white dark:text-gray-950'
							: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-white/[0.06]'
					}`}
				>
					{tabLabel}
				</button>
			{/each}
		</div>
		{#if tabs[safeIndex]?.child}
			<A2UINodeRenderer
				nodeId={tabs[safeIndex].child}
				{surface}
				{scope}
				{itemIndex}
				depth={depth + 1}
				ancestors={nextAncestors}
				{readOnly}
				{disabled}
				{onDataChange}
				{onAction}
			/>
		{/if}
	</div>
{:else if node.component === 'Modal'}
	{@const modalTitle = resolveString(node.title, '')}
	{@const contentChildId =
		typeof node.child === 'string'
			? node.child
			: typeof node.contentChild === 'string'
				? node.contentChild
				: undefined}
	<div>
		{#if typeof node.trigger === 'string'}
			<!-- svelte-ignore a11y_click_events_have_key_events -->
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div class="inline-block" onclick={() => (modalOpen = true)}>
				<A2UINodeRenderer
					nodeId={node.trigger}
					{surface}
					{scope}
					{itemIndex}
					depth={depth + 1}
					ancestors={nextAncestors}
					{readOnly}
					{disabled}
					{onDataChange}
					{onAction}
				/>
			</div>
		{:else}
			<button
				type="button"
				onclick={() => (modalOpen = true)}
				class="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] transition"
			>
				{modalTitle || 'Open Details'}
			</button>
		{/if}
		{#if modalOpen}
			<div
				role="dialog"
				aria-modal="true"
				tabindex="-1"
				onkeydown={(e) => {
					if (e.key === 'Escape') modalOpen = false;
				}}
				class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
			>
				<div
					class="w-full max-w-xl max-h-[85dvh] flex flex-col rounded-2xl border border-gray-200/80 dark:border-white/[0.08] bg-white dark:bg-gray-900 shadow-xl"
				>
					<div
						class="flex items-center justify-between border-b border-gray-200/80 dark:border-white/[0.08] px-4 py-3"
					>
						<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">
							{modalTitle || 'Details'}
						</div>
						<button
							type="button"
							aria-label="Close"
							onclick={() => (modalOpen = false)}
							class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-white/[0.08] transition"
						>
							<svg
								class="size-4"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
							>
								<path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
							</svg>
						</button>
					</div>
					<div class="overflow-y-auto p-4">
						{#if contentChildId}
							<A2UINodeRenderer
								nodeId={contentChildId}
								{surface}
								{scope}
								{itemIndex}
								depth={depth + 1}
								ancestors={nextAncestors}
								{readOnly}
								{disabled}
								{onDataChange}
								{onAction}
							/>
						{/if}
					</div>
				</div>
			</div>
		{/if}
	</div>
{/if}
