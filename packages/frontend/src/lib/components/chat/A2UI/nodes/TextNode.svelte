<script lang="ts">
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import { sanitizeA2UIUrl } from '../parser';
	import {
		type NodeProps,
		createValueResolver,
		renderSafeMarkdown,
		resolveIconPath
	} from '../renderHelpers';
	import type { A2UIComponentNode } from '../types';
	let { node, surface, scope, itemIndex }: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString } = createValueResolver(() => ({ surface, scope, itemIndex }));
</script>

{#if node.component === 'Divider'}
	{@const orientation = resolveString(node.orientation, 'horizontal').toLowerCase()}
	{#if orientation === 'vertical'}
		<div class="mx-1 self-stretch border-l border-gray-200/80 dark:border-white/[0.08]"></div>
	{:else}
		<hr class="my-1 border-0 border-t border-gray-200/80 dark:border-white/[0.08]" />
	{/if}
{:else if node.component === 'Text'}
	{@const textStr = resolveString(node.text, '')}
	{@const variant = resolveString(node.variant, 'body').toLowerCase()}
	{@const html = renderSafeMarkdown(textStr)}
	{#if variant === 'h1'}
		<h1 class="text-xl font-semibold tracking-tight text-gray-900 dark:text-gray-50">
			{@html html}
		</h1>
	{:else if variant === 'h2'}
		<h2 class="text-lg font-semibold tracking-tight text-gray-900 dark:text-gray-100">
			{@html html}
		</h2>
	{:else if variant === 'h3'}
		<h3 class="text-base font-semibold text-gray-900 dark:text-gray-100">
			{@html html}
		</h3>
	{:else if variant === 'h4'}
		<h4 class="text-sm font-semibold text-gray-800 dark:text-gray-100">
			{@html html}
		</h4>
	{:else if variant === 'h5'}
		<h5 class="text-xs font-semibold uppercase tracking-wide text-gray-700 dark:text-gray-300">
			{@html html}
		</h5>
	{:else if variant === 'caption'}
		<p class="text-xs text-gray-500 dark:text-gray-400">
			{@html html}
		</p>
	{:else}
		<div class="text-sm leading-relaxed text-gray-800 dark:text-gray-200">
			{@html html}
		</div>
	{/if}
{:else if node.component === 'Image'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const alt = resolveString(node.alt, '')}
	{@const variant = resolveString(node.variant, 'mediumFeature').toLowerCase()}
	{@const fit = resolveString(node.fit, 'cover').toLowerCase()}
	{@const sizeClass =
		variant === 'icon'
			? 'size-6 rounded'
			: variant === 'avatar'
				? 'size-10 rounded-full'
				: variant === 'smallfeature'
					? 'max-h-36 rounded-lg'
					: variant === 'largefeature' || variant === 'header'
						? 'w-full max-h-80 rounded-xl'
						: 'max-h-56 rounded-xl'}
	{@const fitClass =
		fit === 'contain' ? 'object-contain' : fit === 'fill' ? 'object-fill' : 'object-cover'}
	{#if safeUrl}
		<img
			src={safeUrl}
			{alt}
			loading="lazy"
			class={`border border-gray-200/80 dark:border-white/[0.08] ${sizeClass} ${fitClass}`}
		/>
	{:else}
		<div
			class="inline-flex items-center gap-1.5 rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Image unavailable
		</div>
	{/if}
{:else if node.component === 'Icon'}
	{@const iconName = resolveString(node.name, 'sparkles')}
	{@const filename = resolveString(node.filename, '')}
	{@const mimeType = resolveString(node.mimeType, '')}
	{@const size = resolveString(node.size, 'md').toLowerCase()}
	{@const sizeClass = size === 'sm' ? 'size-4' : size === 'lg' ? 'size-6' : 'size-5'}
	{#if filename || mimeType}
		<MaterialFileIcon
			filename={filename || undefined}
			mimeType={mimeType || undefined}
			className={sizeClass}
		/>
	{:else}
		<svg
			class={`${sizeClass} shrink-0 text-gray-600 dark:text-gray-300`}
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			stroke-width="1.75"
			aria-hidden="true"
		>
			<path stroke-linecap="round" stroke-linejoin="round" d={resolveIconPath(iconName)} />
		</svg>
	{/if}
{:else if node.component === 'Video'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const safePoster = sanitizeA2UIUrl(resolveProp(node.poster))}
	{#if safeUrl}
		<!-- svelte-ignore a11y_media_has_caption -->
		<video
			src={safeUrl}
			poster={safePoster ?? undefined}
			controls
			preload="metadata"
			class="w-full max-h-96 rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-black"
		></video>
	{:else}
		<div
			class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Video source unavailable
		</div>
	{/if}
{:else if node.component === 'AudioPlayer'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const description = resolveString(node.description ?? node.title, '')}
	{#if safeUrl}
		<div
			class="flex flex-col gap-1.5 rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02] p-3"
		>
			{#if description}
				<div class="text-xs font-medium text-gray-700 dark:text-gray-200">{description}</div>
			{/if}
			<audio src={safeUrl} controls preload="metadata" class="w-full h-9"></audio>
		</div>
	{:else}
		<div
			class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Audio source unavailable
		</div>
	{/if}
{:else if node.component === 'Badge'}
	{@const label = resolveString(node.label ?? node.text ?? node.value, '')}
	{@const variant = resolveString(node.variant ?? node.tone, 'default').toLowerCase()}
	{@const badgeClass =
		variant === 'success' || variant === 'emerald' || variant === 'green'
			? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
			: variant === 'warning' || variant === 'amber' || variant === 'yellow'
				? 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'
				: variant === 'error' || variant === 'danger' || variant === 'rose' || variant === 'red'
					? 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300'
					: variant === 'info' || variant === 'blue'
						? 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
						: 'border-gray-200/80 bg-gray-100/80 text-gray-700 dark:border-white/[0.1] dark:bg-white/[0.06] dark:text-gray-200'}
	<span
		class={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${badgeClass}`}
	>
		{label}
	</span>
{:else if node.component === 'Metric'}
	{@const label = resolveString(node.label ?? node.title, '')}
	{@const value = resolveString(node.value, '—')}
	{@const prefix = resolveString(node.prefix, '')}
	{@const suffix = resolveString(node.suffix ?? node.unit, '')}
	{@const delta = resolveString(node.delta ?? node.change, '')}
	{@const trend = resolveString(node.trend, '').toLowerCase()}
	{@const description = resolveString(node.description ?? node.caption, '')}
	{@const trendClass =
		trend === 'up' || trend === 'positive'
			? 'text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-500/10 border-emerald-200 dark:border-emerald-500/30'
			: trend === 'down' || trend === 'negative'
				? 'text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-500/10 border-rose-200 dark:border-rose-500/30'
				: 'text-gray-600 dark:text-gray-300 bg-gray-100 dark:bg-white/[0.06] border-gray-200/80 dark:border-white/[0.1]'}
	<div
		class="rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/80 dark:bg-white/[0.03] p-3.5"
	>
		{#if label}
			<div class="text-xs font-medium text-gray-500 dark:text-gray-400">{label}</div>
		{/if}
		<div class="mt-1 flex flex-wrap items-baseline gap-2">
			<div
				class="text-2xl font-semibold tracking-tight tabular-nums text-gray-900 dark:text-gray-50"
			>
				{prefix}{value}{#if suffix}<span
						class="ml-0.5 text-sm font-normal text-gray-500 dark:text-gray-400">{suffix}</span
					>{/if}
			</div>
			{#if delta}
				<span
					class={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium ${trendClass}`}
				>
					{#if trend === 'up' || trend === 'positive'}↑
					{:else if trend === 'down' || trend === 'negative'}↓
					{/if}{delta}
				</span>
			{/if}
		</div>
		{#if description}
			<div class="mt-1 text-xs text-gray-500 dark:text-gray-400">{description}</div>
		{/if}
	</div>
{/if}
