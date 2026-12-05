<script lang="ts">
	import { getContext } from 'svelte';
	import A2UINodeRenderer from './A2UINodeRenderer.svelte';
	import { isForbiddenA2UIAction, parseA2UIPayload } from './parser';
	import { createA2UISurfaceRegistry } from './surfaceStore';
	import {
		A2UI_CONTEXT_KEY,
		type A2UIContextValue,
		type A2UISurfaceState,
		type A2UIUserActionEvent
	} from './types';

	interface Props {
		surfaceId: string;
		messages?: unknown[];
		title?: string;
		expanded?: boolean;
		rawSource?: string;
		streaming?: boolean;
		readOnly?: boolean;
		onAction?: (event: A2UIUserActionEvent) => void;
	}

	let {
		surfaceId,
		messages = undefined,
		title = undefined,
		expanded = false,
		rawSource = undefined,
		streaming = false,
		readOnly = false,
		onAction = undefined
	}: Props = $props();

	const a2uiContext = getContext<A2UIContextValue | undefined>(A2UI_CONTEXT_KEY);
	const localRegistry = createA2UISurfaceRegistry();
	const activeRegistry = $derived(a2uiContext?.registry ?? localRegistry);

	let surfacesMap = $state<Record<string, A2UISurfaceState>>({});
	let lastIngestedSignature = '';
	let showRawDetails = $state(false);
	let parseErrors = $state<string[]>([]);
	let isPartialPayload = $state(false);
	let parsedFallbackSurfaceId = $state<string | null>(null);

	// Subscribe to the active registry (chat-scoped or standalone fallback)
	$effect(() => {
		const reg = activeRegistry;
		const unsubscribe = reg.subscribe((val) => {
			surfacesMap = val;
		});
		return () => {
			unsubscribe();
		};
	});

	// Ingest incoming messages / rawSource when they change
	$effect(() => {
		const reg = activeRegistry;
		const sid = surfaceId;
		const incomingMessages = messages;
		const incomingRaw = rawSource;

		let signature = '';
		let parsed: ReturnType<typeof parseA2UIPayload> | null = null;

		if (Array.isArray(incomingMessages) && incomingMessages.length > 0) {
			try {
				signature = `msg:${sid}:${JSON.stringify(incomingMessages)}`;
			} catch {
				signature = `msg:${sid}:${incomingMessages.length}`;
			}
			if (signature !== lastIngestedSignature) {
				parsed = parseA2UIPayload(sid ? { surfaceId: sid, messages: incomingMessages } : incomingMessages);
			}
		} else if (typeof incomingRaw === 'string' && incomingRaw.trim().length > 0) {
			signature = `raw:${sid}:${incomingRaw}`;
			if (signature !== lastIngestedSignature) {
				parsed = parseA2UIPayload(incomingRaw);
			}
		}

		if (parsed && signature) {
			lastIngestedSignature = signature;
			parseErrors = parsed.errors;
			isPartialPayload = parsed.partial;

			if (parsed.messages.length > 0) {
				const firstMsg = parsed.messages[0];
				const detectedSid =
					firstMsg.createSurface?.surfaceId ??
					firstMsg.updateComponents?.surfaceId ??
					firstMsg.updateDataModel?.surfaceId ??
					firstMsg.deleteSurface?.surfaceId ??
					null;
				if (detectedSid) {
					parsedFallbackSurfaceId = detectedSid;
				}
				reg.ingestMessages(parsed.messages);
			}
		}
	});

	const effectiveSurfaceId = $derived(
		surfaceId && surfacesMap[surfaceId]
			? surfaceId
			: parsedFallbackSurfaceId && surfacesMap[parsedFallbackSurfaceId]
				? parsedFallbackSurfaceId
				: surfaceId
	);

	const surface = $derived<A2UISurfaceState | undefined>(
		effectiveSurfaceId ? surfacesMap[effectiveSurfaceId] : undefined
	);

	const rootNodeId = $derived.by(() => {
		if (!surface?.components) return null;
		if (surface.components.root) return 'root';
		const keys = Object.keys(surface.components);
		return keys.length > 0 ? keys[0] : null;
	});

	const resolvedTitle = $derived(
		(title && title.trim()) ||
			(surface?.title && surface.title.trim()) ||
			effectiveSurfaceId ||
			'Interactive View'
	);

	const effectiveReadOnly = $derived(Boolean(readOnly || a2uiContext?.readOnly));
	const effectiveDisabled = $derived(Boolean(a2uiContext?.disabled));
	const canExpand = $derived(!expanded && typeof a2uiContext?.expandSurface === 'function');

	const formattedRawSource = $derived.by(() => {
		if (!showRawDetails) return '';
		if (typeof rawSource === 'string' && rawSource.trim().length > 0) {
			return rawSource;
		}
		if (Array.isArray(messages) && messages.length > 0) {
			try {
				return JSON.stringify(messages, null, 2);
			} catch {
				return '';
			}
		}
		if (surface) {
			try {
				return JSON.stringify(
					{
						surfaceId: surface.surfaceId,
						catalogId: surface.catalogId,
						components: Object.values(surface.components),
						dataModel: surface.dataModel
					},
					null,
					2
				);
			} catch {
				return '';
			}
		}
		return '';
	});

	function handleDataChange(path: string, value: unknown, scope?: string) {
		if (effectiveReadOnly || !effectiveSurfaceId) return;
		activeRegistry.updateLocalData(effectiveSurfaceId, path, value, scope);
	}

	function handleAction(event: A2UIUserActionEvent) {
		if (effectiveReadOnly || effectiveDisabled) return;
		if (isForbiddenA2UIAction(event.name)) return;
		const handler = onAction ?? a2uiContext?.onAction;
		if (handler) {
			handler(event);
		}
	}

	function handleExpand() {
		if (!canExpand || !effectiveSurfaceId) return;
		a2uiContext?.expandSurface?.(effectiveSurfaceId, resolvedTitle);
	}
</script>

<div
	class={`w-full overflow-hidden rounded-2xl border border-gray-200/80 dark:border-white/[0.08] bg-white/70 dark:bg-white/[0.02] ${
		expanded ? 'h-full flex flex-col' : ''
	}`}
	data-a2ui-surface={effectiveSurfaceId}
>
	<!-- Header Bar -->
	<div
		class="flex items-center justify-between gap-2 border-b border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02] px-3.5 py-2"
	>
		<div class="flex min-w-0 items-center gap-2">
			<span
				class="inline-flex size-5 shrink-0 items-center justify-center rounded-md bg-gray-200/80 text-gray-700 dark:bg-white/[0.08] dark:text-gray-200"
				aria-hidden="true"
			>
				<svg class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<path
						stroke-linecap="round"
						stroke-linejoin="round"
						d="M3.75 6A2.25 2.25 0 016 3.75h2.25A2.25 2.25 0 0110.5 6v2.25a2.25 2.25 0 01-2.25 2.25H6a2.25 2.25 0 01-2.25-2.25V6zM3.75 15.75A2.25 2.25 0 016 13.5h2.25a2.25 2.25 0 012.25 2.25V18a2.25 2.25 0 01-2.25 2.25H6A2.25 2.25 0 013.75 18v-2.25zM13.5 6a2.25 2.25 0 012.25-2.25H18A2.25 2.25 0 0120.25 6v2.25A2.25 2.25 0 0118 10.5h-2.25a2.25 2.25 0 01-2.25-2.25V6zM13.5 15.75a2.25 2.25 0 012.25-2.25H18a2.25 2.25 0 012.25 2.25V18A2.25 2.25 0 0118 20.25h-2.25A2.25 2.25 0 0113.5 18v-2.25z"
					/>
				</svg>
			</span>
			<span class="truncate text-xs font-semibold text-gray-800 dark:text-gray-100">
				{resolvedTitle}
			</span>
			{#if streaming || isPartialPayload}
				<span
					class="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-2 py-0.5 text-[10px] font-medium text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300"
				>
					<span class="size-1.5 animate-pulse rounded-full bg-blue-500"></span>
					Updating
				</span>
			{/if}
		</div>

		<div class="flex shrink-0 items-center gap-1.5">
			<button
				type="button"
				onclick={() => (showRawDetails = !showRawDetails)}
				aria-expanded={showRawDetails}
				class="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-300 dark:hover:bg-white/[0.08] transition"
			>
				<svg class="size-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<path
						stroke-linecap="round"
						stroke-linejoin="round"
						d="M17.25 6.75L22.5 12l-5.25 5.25m-10.5 0L1.5 12l5.25-5.25"
					/>
				</svg>
				<span>Source</span>
			</button>

			{#if canExpand}
				<button
					type="button"
					onclick={handleExpand}
					class="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2 py-1 text-[11px] font-medium text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] transition"
				>
					<svg class="size-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							d="M3.75 3.75v4.5m0-4.5h4.5m-4.5 0L9 9M3.75 20.25v-4.5m0 4.5h4.5m-4.5 0L9 15M20.25 3.75h-4.5m4.5 0v4.5m0-4.5L15 9m5.25 11.25h-4.5m4.5 0v-4.5m0 4.5L15 15"
						/>
					</svg>
					<span>Expand</span>
				</button>
			{/if}
		</div>
	</div>

	<!-- Body -->
	<div class={`p-4 ${expanded ? 'flex-1 overflow-y-auto min-h-0' : ''}`}>
		{#if surface && rootNodeId}
			<A2UINodeRenderer
				nodeId={rootNodeId}
				{surface}
				readOnly={effectiveReadOnly}
				disabled={effectiveDisabled}
				onDataChange={handleDataChange}
				onAction={handleAction}
			/>
		{:else if streaming || isPartialPayload}
			<div class="space-y-2.5 py-2">
				<div class="h-4 w-1/3 animate-pulse rounded bg-gray-200/80 dark:bg-white/[0.06]"></div>
				<div class="h-10 w-full animate-pulse rounded-xl bg-gray-100 dark:bg-white/[0.04]"></div>
				<div class="h-10 w-2/3 animate-pulse rounded-xl bg-gray-100 dark:bg-white/[0.04]"></div>
			</div>
		{:else if parseErrors.length > 0}
			<div
				class="rounded-xl border border-amber-200 bg-amber-50/80 px-3 py-2.5 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
			>
				Unable to render this interactive view ({parseErrors[0]}).
			</div>
		{:else}
			<div
				class="rounded-xl border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-4 text-center text-xs text-gray-500 dark:text-gray-400"
			>
				Interactive surface is empty or closed.
			</div>
		{/if}
	</div>

	<!-- Optional Raw JSON Source Disclosure (hidden by default) -->
	{#if showRawDetails}
		<details
			open
			class="border-t border-gray-200/80 dark:border-white/[0.08] bg-gray-50/60 dark:bg-white/[0.015] px-3.5 py-2.5"
		>
			<summary class="cursor-pointer select-none text-[11px] font-medium text-gray-500 dark:text-gray-400">
				A2UI Payload Source
			</summary>
			<pre
				class="mt-2 max-h-64 overflow-auto rounded-lg border border-gray-200/80 dark:border-white/[0.08] bg-white dark:bg-black/30 p-2.5 font-mono text-[11px] text-gray-700 dark:text-gray-300"
			>{formattedRawSource || 'No source payload available.'}</pre>
		</details>
	{/if}
</div>
