<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { settings } from '$lib/stores';
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import ChevronDown from '../icons/ChevronDown.svelte';
	import ChevronUp from '../icons/ChevronUp.svelte';
	import WrenchSolid from '../icons/WrenchSolid.svelte';
	import InfoCircle from '../icons/InfoCircle.svelte';
	import {
		formatHitlToolName,
		formatRawToolArguments,
		resolveDockKeyAction,
		type HITLConfirmationItem
	} from './hitlDock';

	const i18n = getContext<Writable<i18nType> | undefined>('i18n');

	export let item: HITLConfirmationItem | null = null;
	export let modalOpen = false;
	export let className = '';

	let dockEl: HTMLElement | null = null;
	let selectedIndex = 0;
	let denyReason = '';
	let inputValue = '';
	let showRawDetails = false;
	let busy = false;
	let lastItemId = '';

	const t = (key: string, params?: Record<string, string | number>): string => {
		if ($i18n?.t) {
			return $i18n.t(key, params);
		}
		if (!params) return key;
		return Object.entries(params).reduce(
			(acc, [k, v]) => acc.replaceAll(`{{${k}}}`, String(v)),
			key
		);
	};

	$: if ((item?.id ?? '') !== lastItemId) {
		lastItemId = item?.id ?? '';
		selectedIndex = 0;
		denyReason = '';
		showRawDetails = false;
		busy = false;
		inputValue = item?.kind === 'input' ? (item.value ?? '') : '';
	}

	const normalizeChatDir = (value: unknown): 'auto' | 'ltr' | 'rtl' => {
		const normalized = typeof value === 'string' ? value.toLowerCase() : '';
		return normalized === 'ltr' || normalized === 'rtl' ? normalized : 'auto';
	};

	$: chatDir = normalizeChatDir($settings?.chatDirection);

	$: isBusy = busy || Boolean(item?.resolving);

	$: toolDisplayName =
		item?.kind === 'tool_approval'
			? item.displayName || formatHitlToolName(item.toolName)
			: '';

	$: headerTitle =
		item?.kind === 'tool_approval'
			? t('Allow {{NAME}}?', { NAME: toolDisplayName })
			: item?.title ?? '';

	$: showQueueBadge = Boolean(item && item.queueTotal > 1);
	$: displayQueueIndex = item
		? Math.min(item.queueTotal, Math.max(1, item.queueIndex + 1))
		: 1;

	$: rawArgsFormatted =
		item?.kind === 'tool_approval' ? formatRawToolArguments(item.rawArguments) : '';

	$: batchPreview =
		item?.kind === 'tool_approval' ? (item.workspaceBatchPreview ?? null) : null;

	$: isHighRiskPreview = Boolean(
		batchPreview &&
			(batchPreview.destructive === true ||
				String(batchPreview.risk_level ?? '').toLowerCase() === 'high')
	);

	$: previewRanges = Array.isArray(batchPreview?.ranges)
		? batchPreview.ranges.filter((r): r is string => typeof r === 'string' && r.trim().length > 0)
		: [];

	$: showAlwaysAllowOption = Boolean(
		item?.kind === 'tool_approval' &&
			item.allowChatWideApproval &&
			typeof item.onAllowAlwaysInChat === 'function'
	);

	$: denyOptionIndex = showAlwaysAllowOption ? 2 : 1;

	$: inputOptions =
		item?.kind === 'input' && Array.isArray(item.options) ? item.options : [];

	$: optionCount = !item
		? 0
		: item.kind === 'tool_approval'
			? showAlwaysAllowOption
				? 3
				: 2
			: item.kind === 'confirmation'
				? 2
				: inputOptions.length > 0
					? inputOptions.length
					: 0;

	$: if (optionCount > 0 && selectedIndex >= optionCount) {
		selectedIndex = 0;
	}

	const runAction = async (fn?: () => void | Promise<void>) => {
		if (!fn || isBusy) return;
		busy = true;
		try {
			await fn();
		} finally {
			busy = false;
		}
	};

	const handleAllowOnce = () => {
		if (item?.kind !== 'tool_approval') return;
		void runAction(item.onAllowOnce);
	};

	const handleAllowAlwaysInChat = () => {
		if (item?.kind !== 'tool_approval' || !showAlwaysAllowOption) return;
		void runAction(item.onAllowAlwaysInChat);
	};

	const handleDeny = () => {
		if (item?.kind !== 'tool_approval') return;
		const trimmed = denyReason.trim();
		const target = item;
		void runAction(() => target.onDeny(trimmed.length > 0 ? trimmed : undefined));
	};

	const handleConfirmPrompt = () => {
		if (item?.kind !== 'confirmation') return;
		void runAction(item.onConfirm);
	};

	const handleCancelPrompt = () => {
		if (!item) return;
		if (item.kind === 'tool_approval') {
			handleDeny();
			return;
		}
		void runAction(item.onCancel);
	};

	const handleInputConfirm = (value = inputValue) => {
		if (item?.kind !== 'input') return;
		const target = item;
		void runAction(() => target.onConfirm(value));
	};

	const triggerOptionByIndex = (idx: number) => {
		if (!item || isBusy) return;
		if (item.kind === 'tool_approval') {
			if (idx === 0) {
				handleAllowOnce();
			} else if (showAlwaysAllowOption && idx === 1) {
				handleAllowAlwaysInChat();
			} else if (idx === denyOptionIndex) {
				handleDeny();
			}
		} else if (item.kind === 'confirmation') {
			if (idx === 0) {
				handleConfirmPrompt();
			} else if (idx === 1) {
				handleCancelPrompt();
			}
		} else if (item.kind === 'input' && inputOptions[idx]) {
			handleInputConfirm(inputOptions[idx].value);
		}
	};

	const isModalOpenInDom = (): boolean => {
		if (typeof document === 'undefined') return false;
		return (
			document.getElementsByClassName('modal').length > 0 ||
			document.querySelector('[role="dialog"][aria-modal="true"], dialog[open]') !== null
		);
	};

	const isTextInputElement = (el: Element | null): boolean => {
		if (!(el instanceof HTMLElement)) return false;
		if (el.isContentEditable) return true;
		const tag = el.tagName.toLowerCase();
		if (tag === 'textarea' || tag === 'select') return true;
		if (tag === 'input') {
			const type = (el.getAttribute('type') ?? 'text').toLowerCase();
			return !['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image'].includes(type);
		}
		return Boolean(el.closest('[contenteditable="true"], .ProseMirror, #chat-input'));
	};

	const handleWindowKeyDown = (event: KeyboardEvent) => {
		if (!item || isBusy) return;

		const targetEl = event.target instanceof Element ? event.target : document.activeElement;
		const activeEl = document.activeElement;

		// Let native disclosure toggle controls handle Enter when explicitly focused.
		if (
			event.key === 'Enter' &&
			targetEl instanceof Element &&
			targetEl.closest('summary, [data-hitl-details-toggle]')
		) {
			return;
		}

		const inDock = Boolean(
			dockEl &&
				((targetEl && dockEl.contains(targetEl)) || (activeEl && dockEl.contains(activeEl)))
		);
		const inTextInput = isTextInputElement(targetEl) || isTextInputElement(activeEl);

		const action = resolveDockKeyAction(event.key, {
			optionCount,
			selectedIndex,
			modalOpen: modalOpen || isModalOpenInDom(),
			isComposing: event.isComposing || event.keyCode === 229,
			hasModifier: event.metaKey || event.ctrlKey || event.altKey,
			inTextInput,
			inDock
		});

		if (!action) return;

		event.preventDefault();
		event.stopPropagation();

		if (action.type === 'move') {
			selectedIndex = action.index;
		} else if (action.type === 'select') {
			selectedIndex = action.index;
			triggerOptionByIndex(action.index);
		} else if (action.type === 'cancel') {
			handleCancelPrompt();
		}
	};

	onMount(() => {
		window.addEventListener('keydown', handleWindowKeyDown, true);
	});

	onDestroy(() => {
		if (typeof window !== 'undefined') {
			window.removeEventListener('keydown', handleWindowKeyDown, true);
		}
	});
</script>

{#if item}
	<section
		bind:this={dockEl}
		dir={chatDir}
		aria-label={headerTitle}
		class="rounded-2xl border border-gray-200/80 dark:border-white/[0.08] bg-gray-50/85 dark:bg-white/[0.04] px-3.5 py-3 shadow-xs max-h-[42dvh] flex flex-col gap-2 {className}"
	>
		<!-- Header -->
		<div class="flex items-center justify-between gap-2 shrink-0">
			<div class="flex min-w-0 items-center gap-2">
				<span
					class="flex size-6 shrink-0 items-center justify-center rounded-lg border border-gray-200/80 bg-white text-gray-600 dark:border-white/[0.08] dark:bg-white/[0.06] dark:text-gray-300"
				>
					{#if item.kind === 'tool_approval'}
						<WrenchSolid className="size-3.5" />
					{:else}
						<InfoCircle className="size-3.5" />
					{/if}
				</span>

				<h3 class="truncate text-sm font-medium text-gray-900 dark:text-gray-100">
					{headerTitle}
				</h3>

				{#if showQueueBadge}
					<span
						class="shrink-0 rounded-full border border-gray-200/80 bg-white/80 px-2 py-0.5 text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.08] dark:bg-white/[0.06] dark:text-gray-300"
					>
						{t('{{INDEX}} of {{TOTAL}}', {
							INDEX: displayQueueIndex,
							TOTAL: item.queueTotal
						})}
					</span>
				{/if}
			</div>

			{#if item.kind === 'tool_approval' && rawArgsFormatted}
				<button
					type="button"
					data-hitl-details-toggle="true"
					aria-expanded={showRawDetails}
					aria-controls="hitl-raw-args-details"
					class="inline-flex shrink-0 items-center gap-1 rounded-lg border border-gray-200/80 bg-white/80 px-2 py-1 text-[0.6875rem] font-medium text-gray-600 transition hover:bg-white hover:text-gray-900 dark:border-white/[0.08] dark:bg-white/[0.04] dark:text-gray-300 dark:hover:bg-white/[0.08] dark:hover:text-white"
					on:click={() => {
						showRawDetails = !showRawDetails;
					}}
				>
					<span>{t('Details')}</span>
					{#if showRawDetails}
						<ChevronUp className="size-3" strokeWidth="2.5" />
					{:else}
						<ChevronDown className="size-3" strokeWidth="2.5" />
					{/if}
				</button>
			{/if}
		</div>

		<!-- Scrollable Body -->
		<div class="overflow-y-auto min-h-0 space-y-2">
			{#if item.kind === 'tool_approval'}
				{#if batchPreview}
					<div
						class="rounded-xl border px-3 py-2 text-xs space-y-1.5 {isHighRiskPreview
							? 'border-rose-200 bg-rose-50/80 text-rose-900 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200'
							: 'border-amber-200 bg-amber-50/80 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200'}"
					>
						<div class="flex items-start justify-between gap-2">
							<p class="font-medium leading-snug">
								{batchPreview.warning ||
									(isHighRiskPreview
										? t('High-risk Workspace mutation requires confirmation')
										: t('Workspace mutation requires confirmation'))}
							</p>
							{#if typeof batchPreview.operation_count === 'number'}
								<span
									class="shrink-0 rounded-full border px-2 py-0.5 text-[0.6875rem] font-medium {isHighRiskPreview
										? 'border-rose-300/80 bg-rose-100/80 text-rose-800 dark:border-rose-400/30 dark:bg-rose-500/20 dark:text-rose-100'
										: 'border-amber-300/80 bg-amber-100/80 text-amber-800 dark:border-amber-400/30 dark:bg-amber-500/20 dark:text-amber-100'}"
								>
									{batchPreview.operation_count}
									{batchPreview.operation_count === 1 ? t('operation') : t('operations')}
								</span>
							{/if}
						</div>

						{#if batchPreview.file}
							<div class="flex items-center gap-1.5 text-[0.75rem]">
								<MaterialFileIcon filename={batchPreview.file} className="size-4 shrink-0" />
								<span class="truncate font-mono">{batchPreview.file}</span>
							</div>
						{/if}

						{#if previewRanges.length > 0}
							<div class="flex flex-wrap items-center gap-1">
								{#each previewRanges.slice(0, 8) as range}
									<span
										class="rounded-md border px-1.5 py-0.5 font-mono text-[0.6875rem] {isHighRiskPreview
											? 'border-rose-200/90 bg-white/70 text-rose-800 dark:border-rose-500/25 dark:bg-black/20 dark:text-rose-200'
											: 'border-amber-200/90 bg-white/70 text-amber-800 dark:border-amber-500/25 dark:bg-black/20 dark:text-amber-200'}"
									>
										{range}
									</span>
								{/each}
								{#if previewRanges.length > 8}
									<span class="text-[0.6875rem] opacity-80">
										+{previewRanges.length - 8} {t('more')}
									</span>
								{/if}
							</div>
						{/if}

						{#if batchPreview.read_error}
							<div class="text-[0.6875rem] opacity-80">{batchPreview.read_error}</div>
						{/if}
					</div>
				{/if}

				{#if item.argSummaryRows.length > 0}
					<div
						class="rounded-xl border border-gray-200/80 bg-white/75 px-3 py-2 space-y-1.5 dark:border-white/[0.08] dark:bg-white/[0.02]"
					>
						{#each item.argSummaryRows as row}
							{#if row.code}
								<div class="space-y-1">
									<div class="text-[0.6875rem] font-medium text-gray-500 dark:text-gray-400">
										{row.label}
									</div>
									<pre
										class="rounded-lg border border-gray-200/80 bg-gray-50/90 px-2.5 py-1.5 font-mono text-[0.75rem] leading-relaxed text-gray-800 whitespace-pre-wrap break-words overflow-x-auto dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-200">{row.value}</pre>
								</div>
							{:else}
								<div class="flex items-start gap-2 text-xs">
									<span class="w-24 shrink-0 text-gray-500 dark:text-gray-400">
										{row.label}
									</span>
									<div class="flex min-w-0 flex-1 items-center gap-1.5 text-gray-800 dark:text-gray-100">
										{#if row.filename}
											<MaterialFileIcon filename={row.filename} className="size-4 shrink-0" />
										{/if}
										<span class="min-w-0 break-words {row.filename ? 'font-mono text-[0.75rem]' : ''}">
											{row.value}
										</span>
									</div>
								</div>
							{/if}
						{/each}
					</div>
				{/if}

				{#if rawArgsFormatted}
					<details
						id="hitl-raw-args-details"
						bind:open={showRawDetails}
						class="rounded-xl border border-gray-200/80 bg-white/70 dark:border-white/[0.08] dark:bg-white/[0.02] {showRawDetails
							? ''
							: 'hidden'}"
					>
						<summary class="sr-only">{t('Raw arguments')}</summary>
						<div class="p-2.5">
							<div
								class="mb-1 text-[0.625rem] font-medium uppercase tracking-wider text-gray-500 dark:text-gray-400"
							>
								{t('Raw arguments')}
							</div>
							<pre
								class="max-h-40 overflow-auto rounded-lg border border-gray-200/80 bg-gray-50/90 p-2 font-mono text-[0.75rem] text-gray-700 whitespace-pre-wrap break-words dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-200">{rawArgsFormatted}</pre>
						</div>
					</details>
				{/if}
			{:else if item.kind === 'confirmation'}
				{#if item.message}
					<p class="text-xs leading-relaxed text-gray-700 whitespace-pre-wrap dark:text-gray-300">
						{item.message}
					</p>
				{/if}
			{:else if item.kind === 'input'}
				{#if item.message}
					<p class="text-xs leading-relaxed text-gray-700 whitespace-pre-wrap dark:text-gray-300">
						{item.message}
					</p>
				{/if}

				{#if inputOptions.length === 0}
					<input
						type={item.inputType === 'password' ? 'password' : 'text'}
						aria-label={item.title}
						dir={chatDir}
						disabled={isBusy}
						placeholder={item.placeholder ?? ''}
						value={inputValue}
						class="w-full rounded-xl border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 placeholder:text-gray-400 focus:border-blue-500 focus:outline-hidden disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:placeholder:text-gray-500 dark:focus:border-blue-400"
						on:input={(event) => {
							inputValue = (event.currentTarget as HTMLInputElement).value;
						}}
						on:keydown={(event) => {
							if (event.key === 'Enter' && !event.isComposing) {
								event.preventDefault();
								event.stopPropagation();
								handleInputConfirm();
							}
						}}
					/>
				{/if}
			{/if}
		</div>

		<!-- Action Options -->
		{#if item.kind === 'tool_approval'}
			<div class="space-y-1 shrink-0" role="group" aria-label={t('Approval actions')}>
				<!-- 1. Allow once -->
				<button
					type="button"
					disabled={isBusy}
					class="tool-call-allow-button flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === 0
						? 'border-gray-300 bg-white text-gray-950 shadow-2xs dark:border-white/[0.16] dark:bg-white/[0.08] dark:text-white'
						: 'border-transparent bg-transparent text-gray-700 hover:border-gray-200/80 hover:bg-white/70 hover:text-gray-950 dark:text-gray-300 dark:hover:border-white/[0.08] dark:hover:bg-white/[0.05] dark:hover:text-white'}"
					on:mouseenter={() => {
						selectedIndex = 0;
					}}
					on:click={handleAllowOnce}
				>
					<span class="flex min-w-0 items-center gap-2">
						<kbd
							class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
						>
							1
						</kbd>
						<span class="truncate font-medium">{t('Allow once')}</span>
					</span>
					<span
						class="shrink-0 rounded-full bg-gray-200/70 px-1.5 py-0.5 text-[0.625rem] font-medium text-gray-600 dark:bg-white/[0.08] dark:text-gray-300"
					>
						{t('Recommended')}
					</span>
				</button>

				<!-- 2. Always allow in this chat (only for non-mandatory-confirm tools) -->
				{#if showAlwaysAllowOption}
					<button
						type="button"
						disabled={isBusy}
						class="flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === 1
							? 'border-gray-300 bg-white text-gray-950 shadow-2xs dark:border-white/[0.16] dark:bg-white/[0.08] dark:text-white'
							: 'border-transparent bg-transparent text-gray-700 hover:border-gray-200/80 hover:bg-white/70 hover:text-gray-950 dark:text-gray-300 dark:hover:border-white/[0.08] dark:hover:bg-white/[0.05] dark:hover:text-white'}"
						on:mouseenter={() => {
							selectedIndex = 1;
						}}
						on:click={handleAllowAlwaysInChat}
					>
						<span class="flex min-w-0 items-center gap-2">
							<kbd
								class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
							>
								2
							</kbd>
							<span class="truncate font-medium">{t('Always allow in this chat')}</span>
						</span>
					</button>
				{/if}

				<!-- 2/3. Deny + inline instruction input -->
				<div class="space-y-1">
					<button
						type="button"
						disabled={isBusy}
						class="tool-call-deny-button flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === denyOptionIndex
							? 'border-rose-200 bg-rose-50/80 text-rose-700 shadow-2xs dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300'
							: 'border-transparent bg-transparent text-gray-700 hover:border-rose-200/80 hover:bg-rose-50/60 hover:text-rose-700 dark:text-gray-300 dark:hover:border-rose-500/30 dark:hover:bg-rose-500/10 dark:hover:text-rose-300'}"
						on:mouseenter={() => {
							selectedIndex = denyOptionIndex;
						}}
						on:click={handleDeny}
					>
						<span class="flex min-w-0 items-center gap-2">
							<kbd
								class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
							>
								{denyOptionIndex + 1}
							</kbd>
							<span class="truncate font-medium">{t('Deny')}</span>
						</span>
						<span class="shrink-0 text-[0.6875rem] text-gray-500 dark:text-gray-400">
							Esc
						</span>
					</button>

					<div class="pl-7 pr-0.5">
						<input
							type="text"
							aria-label={t('Tell agent what to do instead…')}
							dir={chatDir}
							disabled={isBusy}
							value={denyReason}
							placeholder={t('Tell agent what to do instead…')}
							class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs text-gray-800 placeholder:text-gray-400 focus:border-blue-500 focus:outline-hidden disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:placeholder:text-gray-500 dark:focus:border-blue-400"
							on:focus={() => {
								selectedIndex = denyOptionIndex;
							}}
							on:input={(event) => {
								denyReason = (event.currentTarget as HTMLInputElement).value;
							}}
							on:keydown={(event) => {
								if (event.key === 'Enter' && !event.isComposing) {
									event.preventDefault();
									event.stopPropagation();
									handleDeny();
								}
							}}
						/>
					</div>
				</div>
			</div>
		{:else if item.kind === 'confirmation'}
			<div class="space-y-1 shrink-0" role="group" aria-label={t('Confirmation actions')}>
				<button
					type="button"
					disabled={isBusy}
					class="flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === 0
						? 'border-gray-300 bg-white text-gray-950 shadow-2xs dark:border-white/[0.16] dark:bg-white/[0.08] dark:text-white'
						: 'border-transparent bg-transparent text-gray-700 hover:border-gray-200/80 hover:bg-white/70 hover:text-gray-950 dark:text-gray-300 dark:hover:border-white/[0.08] dark:hover:bg-white/[0.05] dark:hover:text-white'}"
					on:mouseenter={() => {
						selectedIndex = 0;
					}}
					on:click={handleConfirmPrompt}
				>
					<span class="flex min-w-0 items-center gap-2">
						<kbd
							class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
						>
							1
						</kbd>
						<span class="truncate font-medium">
							{item.confirmLabel || t('Confirm')}
						</span>
					</span>
					<span
						class="shrink-0 rounded-full bg-gray-200/70 px-1.5 py-0.5 text-[0.625rem] font-medium text-gray-600 dark:bg-white/[0.08] dark:text-gray-300"
					>
						{t('Recommended')}
					</span>
				</button>

				<button
					type="button"
					disabled={isBusy}
					class="flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === 1
						? 'border-gray-300 bg-white text-gray-950 shadow-2xs dark:border-white/[0.16] dark:bg-white/[0.08] dark:text-white'
						: 'border-transparent bg-transparent text-gray-700 hover:border-gray-200/80 hover:bg-white/70 hover:text-gray-950 dark:text-gray-300 dark:hover:border-white/[0.08] dark:hover:bg-white/[0.05] dark:hover:text-white'}"
					on:mouseenter={() => {
						selectedIndex = 1;
					}}
					on:click={handleCancelPrompt}
				>
					<span class="flex min-w-0 items-center gap-2">
						<kbd
							class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
						>
							2
						</kbd>
						<span class="truncate font-medium">
							{item.cancelLabel || t('Cancel')}
						</span>
					</span>
					<span class="shrink-0 text-[0.6875rem] text-gray-500 dark:text-gray-400">
						Esc
					</span>
				</button>
			</div>
		{:else if item.kind === 'input'}
			{#if inputOptions.length > 0}
				<div class="space-y-1 shrink-0" role="group" aria-label={t('Input options')}>
					{#each inputOptions as opt, idx}
						<button
							type="button"
							disabled={isBusy}
							class="flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-start text-xs transition disabled:opacity-50 {selectedIndex === idx
								? 'border-gray-300 bg-white text-gray-950 shadow-2xs dark:border-white/[0.16] dark:bg-white/[0.08] dark:text-white'
								: 'border-transparent bg-transparent text-gray-700 hover:border-gray-200/80 hover:bg-white/70 hover:text-gray-950 dark:text-gray-300 dark:hover:border-white/[0.08] dark:hover:bg-white/[0.05] dark:hover:text-white'}"
							on:mouseenter={() => {
								selectedIndex = idx;
							}}
							on:click={() => handleInputConfirm(opt.value)}
						>
							<span class="flex min-w-0 items-center gap-2">
								<kbd
									class="inline-flex size-5 shrink-0 items-center justify-center rounded-md border border-gray-200/80 bg-white text-[0.6875rem] font-medium text-gray-600 dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-gray-300"
								>
									{idx + 1}
								</kbd>
								<span class="truncate font-medium">{opt.label}</span>
							</span>
						</button>
					{/each}

					<div class="flex justify-end pt-1">
						<button
							type="button"
							disabled={isBusy}
							class="inline-flex h-7 items-center justify-center rounded-lg border border-gray-200 bg-white px-2.5 text-xs text-gray-700 transition hover:bg-gray-50 disabled:opacity-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
							on:click={handleCancelPrompt}
						>
							{item.cancelLabel || t('Cancel')}
						</button>
					</div>
				</div>
			{:else}
				<div class="flex items-center justify-end gap-2 shrink-0">
					<button
						type="button"
						disabled={isBusy}
						class="inline-flex h-7 items-center justify-center rounded-lg border border-gray-200 bg-white px-2.5 text-xs text-gray-700 transition hover:bg-gray-50 disabled:opacity-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
						on:click={handleCancelPrompt}
					>
						{item.cancelLabel || t('Cancel')}
					</button>
					<button
						type="button"
						disabled={isBusy}
						class="inline-flex h-7 items-center justify-center rounded-lg bg-gray-900 px-3 text-xs font-medium text-white transition hover:bg-black disabled:opacity-50 dark:bg-white dark:text-gray-950 dark:hover:bg-gray-200"
						on:click={() => handleInputConfirm()}
					>
						{item.confirmLabel || t('Confirm')}
					</button>
				</div>
			{/if}
		{/if}
	</section>
{/if}
