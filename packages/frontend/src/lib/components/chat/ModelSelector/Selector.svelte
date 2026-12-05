<script lang="ts">
	import {
		getProviderPoolKey,
		downloadProviderModelHandler,
		cancelDownload
	} from './ModelDownloadManager';
	import { filterModels, normalizeProvider, MANAGEMENT_PROVIDERS } from './modelFilterUtils';
	import { ITEM_HEIGHT, listWindow, selectedScrollTop, trackListViewport } from './useVirtualList';
	import { usePortal } from './usePortal';
	import ModelDownloadFooter from './ModelDownloadFooter.svelte';

	import Fuse from 'fuse.js';
	import { offset, size } from '@floating-ui/dom';
	import dayjs from '$lib/dayjs';
	import relativeTime from 'dayjs/plugin/relativeTime';
	dayjs.extend(relativeTime);

	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import { flyAndScale } from '$lib/utils/transitions';
	import { onMount, getContext, tick } from 'svelte';
	import { deleteModelById } from '$lib/apis/models';
	import { unloadModel } from '$lib/apis/models';
	import { getOpenAIConfig } from '$lib/apis/openai';
	import {
		user,
		MODEL_DOWNLOAD_POOL,
		mobile,
		models,
		settings,
		config,
		showSettings,
		visibleControls
	} from '$lib/stores';
	import { toast } from 'svelte-sonner';

	import {
		resolveLocalizedModelDescription,
		resolveLocalizedModelName
	} from '$lib/utils/localizedContent';
	import { formatModelNameWithProvider, getProviderTag } from '$lib/utils/providerTag';
	import { isTextGenerationModel } from '$lib/utils/textModels';
	import { getModels } from '$lib/apis/models';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import ModelIcon from '$lib/components/common/ModelIcon.svelte';

	import Download from '$lib/components/icons/Download.svelte';
	import Search from '$lib/components/icons/Search.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';

	import Keyframes from '$lib/components/icons/Keyframes.svelte';
	import TagSelector from '$lib/components/workspace/common/TagSelector.svelte';
	import ModelItem from './ModelItem.svelte';
	const i18n: any = getContext('i18n');
	interface Props {
		id?: string;
		value?: string | null;
		values?: string[] | null;
		onModelSelect?: (models: string[]) => void;
		compareEnabled?: boolean;
		multipleEnabled?: boolean;
		disabled?: boolean;
		placeholder?: string | undefined;
		searchEnabled?: boolean;
		searchPlaceholder?: string | undefined;
		selectionOnly?: boolean;
		includeHidden?: boolean;
		items?: {
			label: string;
			value: string;
			model: any;
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
			[key: string]: any;
		}[];
		className?: string;
		triggerClassName?: string;
		placement?: 'top' | 'bottom' | 'auto';
		align?: 'start' | 'end';
		showSetDefault?: boolean;
		onSetDefault?: () => Promise<void> | void;
		pinModelHandler?: (modelId: string) => void;
		children?: import('svelte').Snippet;
	}
	let {
		id = '',
		value = $bindable(),
		values = $bindable(),
		onModelSelect = () => {},
		compareEnabled = $bindable(),
		multipleEnabled = false,
		disabled = false,
		placeholder = undefined,
		searchEnabled = true,
		searchPlaceholder = undefined,
		selectionOnly = false,
		includeHidden = false,
		items = [],
		className = 'w-[20rem]',
		triggerClassName = 'text-lg',
		placement = 'bottom',
		align = 'start',
		showSetDefault = false,
		onSetDefault = () => {},
		pinModelHandler = () => {},
		children
	}: Props = $props();
	let show = $state(false);
	let triggerElement: HTMLElement | null = $state(null);
	let contentElement: HTMLElement | null = $state(null);
	const focusSearchInput = () => {
		if (!$mobile) {
			document.getElementById('model-search-input')?.focus();
		}
	};
	const focusChatInput = () => {
		if (!$mobile) {
			document.getElementById('chat-input')?.focus();
		}
		if (
			$settings?.highContrastMode &&
			(document.activeElement === document.body || contentElement?.contains(document.activeElement))
		) {
			document.getElementById(`model-selector-${id}-button`)?.focus();
		}
	};
	const toggleOpen = async () => {
		show = !show;
		if (show) {
			searchValue = '';
			listScrollTop = 0;
			if (!selectionOnly) {
				setProviderDownloadConnections();
			}
			resetView();
			await tick();
			for (const delay of [0, 50, 150]) {
				window.setTimeout(focusSearchInput, delay);
			}
		} else {
			document.getElementById(`model-selector-${id}-button`)?.blur();
		}
	};
	export const open = async () => {
		if (!show) {
			await toggleOpen();
		}
	};
	const handleWindowClick = (e: MouseEvent) => {
		if (!show || e.detail === 0) return;
		const target = e.target as Node;
		if (
			(triggerElement && triggerElement.contains(target)) ||
			(contentElement && contentElement.contains(target)) ||
			((target as HTMLElement).closest?.('.model-selector-child-menu') ?? false)
		) {
			return;
		}
		e.preventDefault();
		e.stopPropagation();
		show = false;
		document.getElementById(`model-selector-${id}-button`)?.blur();
	};
	const handleKeydown = (e: KeyboardEvent) => {
		if (show && e.key === 'Escape') {
			if ((e.target as HTMLElement).closest?.('.model-selector-child-menu')) return;
			e.preventDefault();
			e.stopPropagation();
			show = false;
			if ($settings?.highContrastMode) {
				document.getElementById(`model-selector-${id}-button`)?.focus();
			} else {
				document.getElementById(`model-selector-${id}-button`)?.blur();
			}
		}
	};
	let tags = $state([]);
	let searchValue = $state('');
	let selectedTag = $state('');
	let selectedConnectionType = $state('');
	let providerDownloadConnections = $state([]);
	let selectedModelIdx = $state(0);
	const getProviderLabel = (provider = '') => {
		const normalizedProvider = normalizeProvider(provider);
		if (normalizedProvider === 'lmstudio') return $i18n.t('LM Studio');
		if (normalizedProvider === 'llama.cpp') return $i18n.t('llama.cpp');
		return provider;
	};
	const setModelFilter = (filterValue: string) => {
		if (!filterValue) {
			selectedConnectionType = '';
			selectedTag = '';
		} else if (filterValue.startsWith('connection:')) {
			selectedConnectionType = filterValue.replace('connection:', '');
			selectedTag = '';
		} else if (filterValue.startsWith('tag:')) {
			selectedConnectionType = '';
			selectedTag = filterValue.replace('tag:', '');
		}
	};
	const resetView = async () => {
		await tick();
		const selectedInFiltered = filteredItems.findIndex((item) => item.value === primaryValue);
		if (selectedInFiltered >= 0) {
			// The selected model is visible in the current filter
			selectedModelIdx = selectedInFiltered;
		} else {
			// The selected model is not visible, default to first item in filtered list
			selectedModelIdx = 0;
		}
		// Set the virtual scroll position so the selected item is rendered and centered
		const targetScrollTop = selectedScrollTop(selectedModelIdx);
		listScrollTop = targetScrollTop;
		await tick();
		if (listContainer) {
			listContainer.scrollTop = targetScrollTop;
		}
		await tick();
		const item = document.querySelector(`[data-arrow-selected="true"]`);
		item?.scrollIntoView({
			block: 'center',
			inline: 'nearest',
			behavior: 'instant'
		});
	};
	const setCompareEnabled = (enabled: boolean) => {
		compareEnabled = enabled;
		if (!enabled && values) {
			values = [primaryValue || selectedValues[0] || ''];
			value = values[0];
			onModelSelect(values);
		}
	};
	const selectItem = (item, index: number) => {
		selectedModelIdx = index;
		if (values) {
			if (compareEnabled) {
				const nextValues = selectedValues.includes(item.value)
					? selectedValues.length > 1
						? selectedValues.filter((selectedValue) => selectedValue !== item.value)
						: selectedValues
					: [...selectedValues.filter(Boolean), item.value];
				values = nextValues.length ? nextValues : [item.value];
				value = values[0];
				onModelSelect(values);
				return;
			}
			values = [item.value];
			value = item.value;
			onModelSelect(values);
			show = false;
			window.setTimeout(focusChatInput, 0);
			return;
		}
		value = item.value;
		show = false;
		window.setTimeout(focusChatInput, 0);
	};
	const setDefaultHandler = async () => {
		await onSetDefault();
	};
	const downloadModelHandler = (target) =>
		downloadProviderModelHandler(target, sanitizedSearchValue, getProviderLabel, (key, options) =>
			$i18n.t(key, options)
		);
	const setProviderDownloadConnections = async () => {
		if ($user?.role !== 'admin') {
			providerDownloadConnections = [];
			return;
		}
		const openaiConfig = await getOpenAIConfig(localStorage.token).catch(() => null);
		providerDownloadConnections = openaiConfig?.ENABLE_OPENAI_API
			? (openaiConfig.OPENAI_API_BASE_URLS ?? [])
					.map((url: string, idx: number) => {
						const config =
							openaiConfig.OPENAI_API_CONFIGS?.[idx] ??
							openaiConfig.OPENAI_API_CONFIGS?.[String(idx)] ??
							openaiConfig.OPENAI_API_CONFIGS?.[url] ??
							{};
						return {
							idx,
							url,
							provider: normalizeProvider(config?.provider ?? '')
						};
					})
					.filter((connection) => MANAGEMENT_PROVIDERS.has(connection.provider))
			: [];
	};
	onMount(() => {
		if (items) {
			tags = items
				.filter(
					(item) =>
						isTextGenerationModel(item.model ?? item.value) &&
						(includeHidden || !(item.model?.info?.meta?.hidden ?? false))
				)
				.flatMap((item) => item.model?.tags ?? [])
				.map((tag) => tag.name.toLowerCase());
			// Remove duplicates and sort
			tags = Array.from(new Set(tags)).sort((a, b) => a.localeCompare(b));
		}
	});
	const cancelModelPullHandler = (model: string) =>
		cancelDownload(model, (key, options) => $i18n.t(key, options));
	const unloadModelHandler = async (model: string) => {
		const res = await unloadModel(localStorage.token, model).catch((error) => {
			toast.error($i18n.t('Error unloading model: {{error}}', { error }));
		});
		if (res) {
			toast.success($i18n.t('Model unloaded successfully'));
			models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
				)
			);
		}
	};
	let showDeleteConfirm = $state(false);
	let deleteModelTarget: any = $state(null);
	const deleteModelHandler = async (model: any) => {
		show = false;
		deleteModelTarget = model;
		showDeleteConfirm = true;
	};
	const confirmDeleteModel = async () => {
		const model = deleteModelTarget;
		if (!model) return;
		if (!model?.info?.base_model_id) {
			toast.error($i18n.t('Only workspace models can be deleted.'));
			deleteModelTarget = null;
			return;
		}
		const res = await deleteModelById(localStorage.token, model.id).catch((error) => {
			toast.error($i18n.t('Error deleting model: {{error}}', { error }));
			return null;
		});
		const success = !!res;
		if (success) {
			toast.success(
				$i18n.t('Model {{modelName}} deleted successfully', {
					modelName: model.name ?? model.id
				})
			);
			// If the deleted model was selected, clear the selection
			if (value === model.id) {
				value = '';
			}
			models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
				)
			);
		}
		deleteModelTarget = null;
	};
	let listScrollTop = $state(0);
	let listContainer = $state.raw<HTMLElement>();
	let listViewportHeight = $state(288);
	let selectedValues = $derived(values ?? (value ? [value] : []));
	let primaryValue = $derived(selectedValues[0] ?? '');
	const selectedModel = $derived(items.find((item) => item.value === primaryValue) ?? null);
	let selectedCount = $derived(selectedValues.filter(Boolean).length);
	let selectedModelLabel = $derived(
		selectedModel
			? formatModelNameWithProvider(selectedModel.label, selectedModel.model, selectedModel.value)
			: ''
	);
	let triggerLabel = $derived(
		selectedModel
			? compareEnabled && selectedCount > 1
				? `${selectedModelLabel} +${selectedCount - 1}`
				: selectedModelLabel
			: (placeholder ?? $i18n.t('Select a model'))
	);
	let fuse = $derived(
		new Fuse(
			items.map((item) => {
				const _item = {
					...item,
					providerTag: getProviderTag(item.model, item.value),
					modelName: resolveLocalizedModelName(item.model, $i18n.language),
					tags: (item.model?.tags ?? []).map((tag) => tag.name).join(' '),
					desc: resolveLocalizedModelDescription(item.model, $i18n.language)
				};
				return _item;
			}),
			{
				keys: ['value', 'tags', 'modelName', 'providerTag'],
				threshold: 0.4
			}
		)
	);
	let filteredItems = $derived(
		filterModels(
			searchValue ? fuse.search(searchValue).map((hit) => hit.item) : items,
			selectedTag,
			selectedConnectionType,
			includeHidden
		)
	);
	let sanitizedSearchValue = $derived(searchValue.trim());
	let downloadTargets = $derived(
		!selectionOnly && sanitizedSearchValue && $user?.role === 'admin'
			? [
					...providerDownloadConnections.map((connection) => {
						const poolKey = getProviderPoolKey(connection, sanitizedSearchValue);
						return {
							...connection,
							id: `${connection.provider}:${connection.idx}`,
							label: getProviderLabel(connection.provider),
							poolKey,
							download: $MODEL_DOWNLOAD_POOL[poolKey],
							actionLabel: $i18n.t(`Download "{{searchValue}}" from {{provider}}`, {
								searchValue: searchValue,
								provider: getProviderLabel(connection.provider)
							}),
							type: 'provider'
						};
					})
				]
			: []
	);
	let activeDownloadKeys = $derived(
		new Set(downloadTargets.filter((target) => target.download).map((target) => target.poolKey))
	);
	$effect(() => {
		void [selectedTag, selectedConnectionType, searchValue];
		void resetView();
	});
	const modelFilterItems = $derived([
		...(items.find((item) => item.model?.connection_type === 'local')
			? [{ value: 'connection:local', label: $i18n.t('Local') }]
			: []),
		...(items.find((item) => item.model?.connection_type === 'external')
			? [{ value: 'connection:external', label: $i18n.t('External') }]
			: []),
		...(items.find((item) => item.model?.direct)
			? [{ value: 'connection:direct', label: $i18n.t('Direct') }]
			: []),
		...tags.map((tag) => ({ value: `tag:${tag}`, label: tag }))
	]);
	let selectedFilter = $derived(
		selectedConnectionType
			? `connection:${selectedConnectionType}`
			: selectedTag
				? `tag:${selectedTag}`
				: ''
	);
	let { visibleStart, visibleEnd } = $derived(
		listWindow(filteredItems.length, listScrollTop, listViewportHeight)
	);
</script>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete Model')}
	message={$i18n.t('Are you sure you want to delete **{{modelName}}**?', {
		modelName: deleteModelTarget?.name ?? deleteModelTarget?.id ?? ''
	})}
	onConfirm={() => {
		confirmDeleteModel();
	}}
/>
<svelte:window onclickcapture={handleWindowClick} onkeydowncapture={handleKeydown} />
<div class="relative flex w-full">
	<button
		bind:this={triggerElement}
		class="focus-ring relative w-full {($settings?.highContrastMode ?? false)
			? ''
			: 'outline-hidden focus:outline-hidden'}"
		aria-label={selectedModel
			? $i18n.t('Selected model: {{modelName}}', { modelName: triggerLabel })
			: (placeholder ?? $i18n.t('Select a model'))}
		aria-haspopup="listbox"
		aria-expanded={show}
		id="model-selector-{id}-button"
		type="button"
		{disabled}
		onclick={toggleOpen}
		onmouseenter={async () => {
			models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
				)
			);
		}}
	>
		<div
			class="flex w-full min-w-0 items-center text-left px-0.5 bg-transparent {triggerClassName} justify-between {($settings?.highContrastMode ??
			false)
				? 'dark:placeholder-gray-100 placeholder-gray-800'
				: 'placeholder-gray-400'}"
		>
			{#if primaryValue || value}
				<ModelIcon
					modelId={primaryValue || value}
					className="mr-1.5 size-4 rounded-full self-center"
				/>
			{/if}
			<span class="min-w-0 flex-1 truncate">{triggerLabel}</span>
			<ChevronDown className="ml-1 size-2.5 shrink-0 self-center" strokeWidth="2.5" />
		</div>
	</button>
	{#if show}
		<div
			use:usePortal={() => ({ trigger: triggerElement, placement, align })}
			bind:this={contentElement}
			style="position: fixed; z-index: 9999; top: 0; left: 0; width: max-content;"
			transition:flyAndScale={{ y: placement === 'top' ? 6 : -6, start: 0.97, duration: 160 }}
		>
			<div
				class="z-40 {className ??
					'w-[20rem]'} max-w-[calc(100vw-1rem)] justify-start rounded-xl border border-gray-100 bg-white p-0.5 shadow-lg outline-hidden dark:border-gray-800 dark:bg-gray-850 dark:text-white flex flex-col overflow-hidden"
			>
				{#if children}{@render children()}{:else}
					{#if searchEnabled}
						<div class="my-0.5 flex ml-2 mr-0.5 h-[1.6875rem] shrink-0 items-center gap-2">
							<Search className=" size-3.5 shrink-0" strokeWidth="2" />
							<input
								id="model-search-input"
								bind:value={searchValue}
								class="w-full bg-transparent text-[0.8125rem] font-normal outline-hidden placeholder:text-gray-400 dark:placeholder:text-gray-500"
								placeholder={searchPlaceholder ?? $i18n.t('Search a model')}
								autocomplete="off"
								aria-label={$i18n.t('Search In Models')}
								role="combobox"
								aria-autocomplete="list"
								aria-expanded={filteredItems.length + downloadTargets.length > 0}
								aria-controls="model-selector-list"
								aria-activedescendant={filteredItems.length + downloadTargets.length > 0 &&
								(selectedModelIdx >= filteredItems.length ||
									(selectedModelIdx >= visibleStart && selectedModelIdx < visibleEnd))
									? `model-option-${selectedModelIdx}`
									: undefined}
								onkeydown={(e) => {
									if (e.code === 'Enter') {
										if (selectedModelIdx >= filteredItems.length) {
											const target = downloadTargets[selectedModelIdx - filteredItems.length];
											if (target && !target.download) {
												downloadModelHandler(target);
											}
										} else if (filteredItems[selectedModelIdx]) {
											selectItem(filteredItems[selectedModelIdx], selectedModelIdx);
										}
										return; // dont need to scroll on selection
									} else if (e.code === 'ArrowDown') {
										e.stopPropagation();
										selectedModelIdx = Math.min(
											selectedModelIdx + 1,
											Math.max(filteredItems.length - 1 + downloadTargets.length, 0)
										);
									} else if (e.code === 'ArrowUp') {
										e.stopPropagation();
										selectedModelIdx = Math.max(selectedModelIdx - 1, 0);
									} else {
										// if the user types something, reset to the top selection.
										selectedModelIdx = 0;
									}
									if (
										listContainer &&
										selectedModelIdx < filteredItems.length &&
										(selectedModelIdx < visibleStart || selectedModelIdx >= visibleEnd)
									) {
										listScrollTop = selectedScrollTop(selectedModelIdx);
										listContainer.scrollTop = listScrollTop;
									}
									const item = document.querySelector(`[data-arrow-selected="true"]`);
									item?.scrollIntoView({
										block: 'center',
										inline: 'nearest',
										behavior: 'instant'
									});
								}}
							/>
							{#if modelFilterItems.length > 0 || (multipleEnabled && items.length > 0)}
								<div class="flex min-w-0 shrink-0 items-center gap-0.5">
									{#if multipleEnabled && items.length > 0}
										<Tooltip content={$i18n.t('Compare')}>
											<button
												type="button"
												class="focus-ring flex size-[1.375rem] shrink-0 items-center justify-center rounded-lg transition-colors duration-100 {compareEnabled
													? ($settings?.highContrastMode ?? false)
														? 'bg-gray-200 text-gray-900 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-100 dark:hover:bg-gray-800'
														: 'bg-gray-50 text-gray-700 hover:bg-gray-50 dark:bg-gray-800/60 dark:text-gray-200 dark:hover:bg-gray-800/60'
													: ($settings?.highContrastMode ?? false)
														? 'text-gray-700 hover:bg-gray-200 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-gray-100'
														: 'text-gray-500 hover:bg-gray-50/40 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800/40 dark:hover:text-gray-100'}"
												aria-label={$i18n.t('Compare')}
												aria-pressed={compareEnabled}
												onclick={() => {
													setCompareEnabled(!compareEnabled);
												}}
											>
												<Keyframes className="size-3" strokeWidth="2" />
											</button>
										</Tooltip>
									{/if}
									{#if modelFilterItems.length > 0}
										<TagSelector
											bind:value={selectedFilter}
											placeholder={$i18n.t('All')}
											align="end"
											items={modelFilterItems}
											triggerClass="relative flex h-[1.375rem] max-w-32 items-center gap-0.5 rounded-xl bg-transparent px-1.5 text-[0.6875rem] font-normal transition-colors duration-100 {($settings?.highContrastMode ??
											false)
												? 'text-gray-700 hover:bg-gray-200 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-gray-100'
												: 'text-gray-500 hover:bg-gray-50/40 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800/40 dark:hover:text-gray-100'}"
											itemClass="flex h-[1.6875rem] w-full cursor-pointer items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] capitalize {($settings?.highContrastMode ??
											false)
												? 'hover:bg-gray-200 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-gray-100'
												: 'hover:bg-gray-50/40 hover:text-gray-900 dark:hover:bg-gray-800/40 dark:hover:text-gray-100'}"
											contentClass="min-w-36 model-selector-child-menu"
											onChange={setModelFilter}
										/>
									{/if}
								</div>
							{/if}
						</div>
					{/if}
					<div class="sr-only" aria-live="polite" aria-atomic="true">
						{#if sanitizedSearchValue}
							{filteredItems.length === 0
								? $i18n.t('No results found')
								: filteredItems.length === 1
									? $i18n.t('1 item')
									: $i18n.t('{{count}} items', { count: filteredItems.length })}
						{/if}
					</div>
					<div class="group relative flex min-h-0 flex-1 flex-col">
						{#if filteredItems.length === 0}
							{#if items.length === 0 && $user?.role === 'admin'}
								<div
									class="my-2 flex w-full flex-col items-start justify-center px-4 py-3 text-start"
								>
									<div
										class="mb-0.5 text-xs font-normal leading-4 text-gray-800 dark:text-gray-100"
									>
										{$i18n.t('No models available')}
									</div>
									<div class="w-full text-[0.6875rem] leading-3.5 text-gray-500 dark:text-gray-400">
										{$i18n.t('Connect to an AI provider to start chatting')}
									</div>
									<button
										type="button"
										class="focus-ring mt-3 rounded-lg px-0 py-1 text-[0.6875rem] font-normal leading-none text-gray-600 underline-offset-2 transition-colors duration-100 hover:text-gray-800 hover:underline focus:outline-hidden focus:underline dark:text-gray-300 dark:hover:text-gray-100"
										onclick={() => {
											show = false;
											showSettings.set('admin:connections');
										}}
									>
										{$i18n.t('Manage Connections')}
									</button>
								</div>
							{:else}
								<div class="">
									<div
										class="flex min-h-8 items-center rounded-xl px-2 text-[0.8125rem] text-gray-700 dark:text-gray-100"
									>
										{$i18n.t('No results found')}
									</div>
								</div>
							{/if}
						{:else}
							<!-- svelte-ignore a11y_no_static_element_interactions -->
							<div
								class="min-h-0 flex-1 overflow-y-auto"
								style="max-height: 18rem;"
								id="model-selector-list"
								role="listbox"
								aria-label={$i18n.t('Available models')}
								bind:this={listContainer}
								use:trackListViewport={(height) => (listViewportHeight = height)}
								onscroll={() => {
									listScrollTop = listContainer.scrollTop;
								}}
							>
								<div style="height: {visibleStart * ITEM_HEIGHT}px;"></div>
								{#each filteredItems.slice(visibleStart, visibleEnd) as item, i (item.value)}
									{@const index = visibleStart + i}
									<ModelItem
										bind:selectedModelIdx
										{item}
										{index}
										value={primaryValue}
										{pinModelHandler}
										{unloadModelHandler}
										{deleteModelHandler}
										{selectionOnly}
										{compareEnabled}
										{selectedValues}
										onClick={() => {
											selectItem(item, index);
										}}
										onEdit={() => {
											show = false;
										}}
									/>
								{/each}
								<div style="height: {(filteredItems.length - visibleEnd) * ITEM_HEIGHT}px;"></div>
							</div>
						{/if}
						<ModelDownloadFooter
							{selectionOnly}
							{searchValue}
							{selectedModelIdx}
							{downloadModelHandler}
							{cancelModelPullHandler}
							{filteredItems}
							{downloadTargets}
							{activeDownloadKeys}
						/>
					</div>
					{#if showSetDefault && $visibleControls['models.set_default']}
						<div
							class="flex shrink-0 items-center justify-end px-2 leading-none {($settings?.highContrastMode ??
							false)
								? ''
								: 'py-1'}"
						>
							<button
								type="button"
								class="focus-ring {($settings?.highContrastMode ?? false)
									? 'inline-flex min-h-6 items-center'
									: ''} text-[0.65rem] font-normal leading-none text-gray-500 underline-offset-2 transition-colors duration-100 hover:text-gray-700 hover:underline dark:text-gray-500 dark:hover:text-gray-300"
								onclick={(event) => {
									event.stopPropagation();
									setDefaultHandler();
								}}
							>
								{$i18n.t('Set as default')}
							</button>
						</div>
					{:else}
						<div class="shrink-0 pb-1"></div>
					{/if}
					<div class="hidden w-[42rem]"></div>
					<div class="hidden w-[28rem]"></div>
					<div class="hidden w-[24rem]"></div>
					<div class="hidden w-[22rem]"></div>
					<div class="hidden w-[20rem]"></div>
				{/if}
			</div>
		</div>
	{/if}
</div>
