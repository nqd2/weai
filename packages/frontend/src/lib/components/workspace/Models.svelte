<script lang="ts">
	import { untrack } from 'svelte';
	import { listenForShift } from '$lib/components/workspace/Models/modelListActions';
	import ModelWorkspaceRow from './Models/ModelWorkspaceRow.svelte';
	import WorkspaceAccessModal from './common/WorkspaceAccessModal.svelte';

	let accessModal: WorkspaceAccessModal = $state();
	import dayjs from 'dayjs';
	import relativeTime from 'dayjs/plugin/relativeTime';
	import { toast } from 'svelte-sonner';

	import fileSaver from 'file-saver';
	const { saveAs } = fileSaver;
	import { onMount, getContext, tick, onDestroy } from 'svelte';
	import { goto } from '$app/navigation';
	const i18n = getContext<any>('i18n');
	dayjs.extend(relativeTime);
	import {
		WEAI_NAME,
		config,
		models as _models,
		pinnedModels,
		settings,
		user,
		workspaceActions,
		workspaceCounts
	} from '$lib/stores';

	import {
		exportModels,
		importModels,
		deleteModelById,
		getModelById,
		getModelItems as getWorkspaceModels,
		getModelTags,
		toggleModelById,
		updateModelById
	} from '$lib/apis/models';
	import { getModels } from '$lib/apis/models';
	import { getGroups } from '$lib/apis/groups';
	import { updateUserSettings } from '$lib/apis/users';

	import { copyToClipboard } from '$lib/utils/clipboard';
	import { resolveLocalizedModelName } from '$lib/utils/localizedContent';

	import CheckCircle from '../icons/CheckCircle.svelte';
	import Minus from '../icons/Minus.svelte';

	import ModelDeleteConfirmDialog from '../common/ConfirmDialog.svelte';
	import Tooltip from '../common/Tooltip.svelte';

	import Search from '../icons/Search.svelte';

	import Spinner from '../common/Spinner.svelte';
	import XMark from '../icons/XMark.svelte';
	import EyeSlash from '../icons/EyeSlash.svelte';
	import Eye from '../icons/Eye.svelte';
	import ChevronDown from '../icons/ChevronDown.svelte';
	import ChevronUp from '../icons/ChevronUp.svelte';
	import DropdownWithSlots from '$lib/components/common/Dropdown.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import ViewSelector from './common/ViewSelector.svelte';
	import TagSelector from './common/TagSelector.svelte';
	import Pagination from '../common/Pagination.svelte';

	let shiftKey = $state(false);
	let importFiles = $state.raw<FileList>();
	let modelsImportInputElement: HTMLInputElement = $state();
	let tagsContainerElement: HTMLDivElement = $state();
	let loaded = $state(false);
	let showModelDeleteConfirm = $state(false);
	let selectedModel = $state(null);
	let updatingModels: Record<string, boolean> = $state({});
	let groupIds = [];
	let tags = $state([]);
	let selectedTag = $state('');
	let query = $state('');
	let viewOption = $state('');
	let sortKey = $state('updated_at');
	let sortDirection = $state('desc');
	let page = $state(1);
	let models = $state(null);
	let total = $state(null);
	let searchDebounceTimer: ReturnType<typeof setTimeout> = $state();
	let searchController: AbortController = $state();
	onDestroy(() => {
		clearTimeout(searchDebounceTimer);
		searchController?.abort();
	});
	const setSortKey = (key: string) => {
		if (sortKey === key) {
			sortDirection = sortDirection === 'asc' ? 'desc' : 'asc';
		} else {
			sortKey = key;
			sortDirection = key === 'updated_at' ? 'desc' : 'asc';
		}
	};
	const openModel = (model) => {
		if (model.write_access) {
			goto(`/workspace/models/edit?id=${encodeURIComponent(model.id)}`);
		}
	};
	const shouldIgnoreRowClick = (target: EventTarget | null) => {
		return target instanceof Element && !!target.closest('button, a, input, [role="menu"]');
	};
	const confirmDeleteModel = (model: any) => {
		selectedModel = model;
		showModelDeleteConfirm = true;
	};
	const toggleModelHandler = async (model: any) => {
		if (updatingModels[model.id]) return;
		const previousState = !model.is_active;
		updatingModels = { ...updatingModels, [model.id]: true };
		try {
			const updatedModel = await toggleModelById(localStorage.token, model.id);
			model.is_active = updatedModel.is_active;
			models = models;
		} catch (error: any) {
			model.is_active = previousState;
			models = models;
			toast.error(`${error?.detail ?? error}`);
			return;
		} finally {
			updatingModels = { ...updatingModels, [model.id]: false };
		}
		try {
			_models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections
						? ($settings?.directConnections ?? null)
						: null
				)
			);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		}
	};
	const getModelList = async () => {
		if (!loaded) return;
		clearTimeout(searchDebounceTimer);
		searchController?.abort();
		searchController = new AbortController();
		const { signal } = searchController;
		try {
			const res = await getWorkspaceModels(
				localStorage.token,
				query,
				viewOption,
				selectedTag,
				sortKey,
				sortDirection,
				page,
				signal
			).catch((error) => {
				if (!signal.aborted) toast.error(`${error}`);
				return null;
			});
			if (signal.aborted) return;
			if (res) {
				models = res.items;
				total = res.total;
				workspaceCounts.update((counts) => ({ ...counts, models: total }));
				// get tags
				const fetchedTags = await getModelTags(localStorage.token).catch((error) => {
					if (!signal.aborted) toast.error(`${error}`);
					return [];
				});
				if (!signal.aborted) tags = fetchedTags;
			}
		} catch (err) {
			console.error(err);
		}
	};
	const deleteModelHandler = async (model) => {
		const res = await deleteModelById(localStorage.token, model.id).catch((e) => {
			toast.error(`${e}`);
			return null;
		});
		if (res) {
			toast.success($i18n.t(`Deleted {{name}}`, { name: model.id }));
			page = 1;
			getModelList();
		}
		await _models.set(
			await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
			)
		);
	};
	const getFullModel = async (model: any) =>
		(await getModelById(localStorage.token, model.id).catch(() => null)) ?? model;
	const cloneModelHandler = async (model) => {
		model = await getFullModel(model);
		sessionStorage.model = JSON.stringify({
			...model,
			id: `${model.id}-clone`,
			name: `${model.name} (Clone)`
		});
		goto('/workspace/models/create');
	};
	const hideModelHandler = async (model) => {
		const updatedModel = {
			...model,
			meta: {
				...model.meta,
				hidden: !(model?.meta?.hidden ?? false)
			}
		};
		const res = await updateModelById(localStorage.token, updatedModel.id, updatedModel);
		if (res) {
			models = models.map((model) => (model.id === updatedModel.id ? updatedModel : model));
			toast.success(
				$i18n.t(`Model {{name}} is now {{status}}`, {
					name: updatedModel.id,
					status: updatedModel.meta.hidden ? 'hidden' : 'visible'
				})
			);
			page = 1;
			await getModelList();
		}
		await _models.set(
			await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
			)
		);
	};
	const copyLinkHandler = async (model) => {
		const baseUrl = window.location.origin;
		const res = await copyToClipboard(`${baseUrl}/?model=${encodeURIComponent(model.id)}`);
		if (res) {
			toast.success($i18n.t('Copied link to clipboard'));
		} else {
			toast.error($i18n.t('Failed to copy link'));
		}
	};
	const downloadModels = async (models = null) => {
		try {
			models = await exportModels(
				localStorage.token,
				models ? models.map((model: { id: string }) => model.id) : undefined
			);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
			return;
		}
		let blob = new Blob([JSON.stringify(models)], {
			type: 'application/json'
		});
		saveAs(blob, `models-export-${Date.now()}.json`);
	};
	const exportModelHandler = async (model) => {
		try {
			[model] = await exportModels(localStorage.token, [model.id]);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
			return;
		}
		let blob = new Blob([JSON.stringify([model])], {
			type: 'application/json'
		});
		saveAs(blob, `${model.id}-${Date.now()}.json`);
	};
	const pinModelHandler = async (modelId) => {
		settings.set({
			...$settings,
			pinnedModels: $pinnedModels.includes(modelId)
				? $pinnedModels.filter((id) => id !== modelId)
				: [...$pinnedModels, modelId]
		});
		await updateUserSettings(localStorage.token, { ui: { pinnedModels: $settings.pinnedModels } });
	};
	const fetchAllWorkspaceModels = async () => {
		// Fetch all workspace models across every page
		const allModels = [];
		let currentPage = 1;
		let fetchedTotal = 0;
		while (true) {
			const res = await getWorkspaceModels(
				localStorage.token,
				query,
				viewOption,
				selectedTag,
				null,
				null,
				currentPage
			);
			if (!res || !res.items || res.items.length === 0) break;
			allModels.push(...res.items);
			fetchedTotal = res.total;
			if (allModels.length >= fetchedTotal) break;
			currentPage++;
		}
		return allModels;
	};
	const enableAllHandler = async () => {
		const allModels = await fetchAllWorkspaceModels();
		const modelsToEnable = allModels.filter((m) => !(m.is_active ?? true));
		if (modelsToEnable.length === 0) return;
		// Optimistic UI update for current page
		(models ?? []).forEach((m) => (m.is_active = true));
		models = models;
		// Sync with server
		await Promise.all(modelsToEnable.map((model) => toggleModelById(localStorage.token, model.id)));
		await getModelList();
	};
	const disableAllHandler = async () => {
		const allModels = await fetchAllWorkspaceModels();
		const modelsToDisable = allModels.filter((m) => m.is_active ?? true);
		if (modelsToDisable.length === 0) return;
		// Optimistic UI update for current page
		(models ?? []).forEach((m) => (m.is_active = false));
		models = models;
		// Sync with server
		await Promise.all(
			modelsToDisable.map((model) => toggleModelById(localStorage.token, model.id))
		);
		await getModelList();
	};
	const showAllHandler = async () => {
		const allModels = await fetchAllWorkspaceModels();
		const modelsToShow = allModels.filter((m) => m?.meta?.hidden === true);
		if (modelsToShow.length === 0) return;
		// Optimistic UI update for current page
		(models ?? []).forEach((m) => {
			m.meta = { ...m.meta, hidden: false };
		});
		models = models;
		// Sync with server
		await Promise.all(
			modelsToShow.map((model) => {
				model.meta = { ...model.meta, hidden: false };
				return updateModelById(localStorage.token, model.id, model);
			})
		);
		await getModelList();
		toast.success($i18n.t('All models are now visible'));
	};
	const hideAllHandler = async () => {
		const allModels = await fetchAllWorkspaceModels();
		const modelsToHide = allModels.filter((m) => !(m?.meta?.hidden ?? false));
		if (modelsToHide.length === 0) return;
		// Optimistic UI update for current page
		(models ?? []).forEach((m) => {
			m.meta = { ...m.meta, hidden: true };
		});
		models = models;
		// Sync with server
		await Promise.all(
			modelsToHide.map((model) => {
				model.meta = { ...model.meta, hidden: true };
				return updateModelById(localStorage.token, model.id, model);
			})
		);
		await getModelList();
		toast.success($i18n.t('All models are now hidden'));
	};
	onMount(() => {
		void (async () => {
			viewOption = localStorage.workspaceViewOption ?? '';
			page = 1;
			let groups = await getGroups(localStorage.token);
			groupIds = groups.map((group) => group.id);
			await tick();
			loaded = true;
		})();
		return listenForShift((pressed) => (shiftKey = pressed));
	});
	let hasFilters = $derived(Boolean(query || viewOption || selectedTag));
	$effect(() => {
		if (loaded) {
			workspaceActions.set([
				{
					id: 'models-new',
					label: $i18n.t('Create'),
					href: '/workspace/models/create'
				},
				{
					id: 'models-import',
					label: $i18n.t('Import JSON'),
					onClick: () => modelsImportInputElement?.click(),
					visible: $user?.role === 'admin' || $user?.permissions?.workspace?.models_import
				},
				{
					id: 'models-export',
					label: $i18n.t('Export JSON'),
					onClick: async () => {
						await downloadModels();
					},
					visible: $user?.role === 'admin' || $user?.permissions?.workspace?.models_export
				}
			]);
		}
	});
	$effect(() => {
		if (loaded) {
			void [page, selectedTag, viewOption, sortKey, sortDirection];
			untrack(getModelList);
		}
	});
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	const Dropdown = DropdownWithSlots as unknown as NamedSlotComponent<
		typeof DropdownWithSlots,
		'content'
	>;
</script>

<WorkspaceAccessModal bind:this={accessModal} resourceType="models" onUpdated={getModelList} />
<svelte:head>
	<title>
		{$i18n.t('Models')} / {$WEAI_NAME}
	</title>
</svelte:head>
<h1 class="sr-only">{$i18n.t('Models')}</h1>
{#if loaded}
	<ModelDeleteConfirmDialog
		bind:show={showModelDeleteConfirm}
		onConfirm={() => {
			deleteModelHandler(selectedModel);
		}}
	/>
	<input
		id="models-import-input"
		bind:this={modelsImportInputElement}
		bind:files={importFiles}
		type="file"
		accept=".json"
		hidden
		onchange={() => {
			console.log(importFiles);
			let reader = new FileReader();
			reader.onload = async (event) => {
				let savedModels = [];
				try {
					savedModels = JSON.parse(String(event.target.result));
					console.log(savedModels);
				} catch (e) {
					toast.error($i18n.t('Invalid JSON file'));
					return;
				}
				if (!Array.isArray(savedModels)) {
					toast.error($i18n.t('Invalid JSON file'));
					return;
				}
				try {
					await importModels(
						localStorage.token,
						savedModels.map((model) => model.info ?? model)
					);
				} catch (error: any) {
					toast.error(`${error?.detail ?? error}`);
					return;
				}
				await _models.set(
					await getModels(
						localStorage.token,
						$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
					)
				);
				page = 1;
				getModelList();
			};
			reader.readAsText(importFiles[0]);
		}}
	/>
	<div class="space-y-0">
		<div class="flex h-8 flex-1 items-center w-full gap-2">
			<div class="flex min-w-0 flex-1 items-center">
				<div class=" self-center ml-1 mr-3">
					<Search className="size-3.5" />
				</div>
				<input
					class=" w-full text-sm py-1 rounded-r-xl outline-hidden bg-transparent"
					bind:value={query}
					aria-label={$i18n.t('Search Models')}
					placeholder={$i18n.t('Search Models')}
					maxlength="500"
					oninput={() => {
						searchController?.abort();
						clearTimeout(searchDebounceTimer);
						searchDebounceTimer = setTimeout(() => {
							page = 1;
							getModelList();
						}, 300);
					}}
				/>
				{#if query}
					<div class="self-center pl-1.5 translate-y-[0.5px] rounded-l-xl bg-transparent">
						<button
							class="py-0.5 rounded-full transition hover:text-gray-900 dark:hover:text-gray-100 text-gray-500 dark:text-gray-400 px-0"
							aria-label={$i18n.t('Clear search')}
							onclick={() => {
								query = '';
								page = 1;
								getModelList();
							}}
						>
							<XMark className="size-3" strokeWidth="2" />
						</button>
					</div>
				{/if}
			</div>
			<div
				class="flex max-w-[60%] shrink-0 items-center gap-1 overflow-x-auto scrollbar-none"
				bind:this={tagsContainerElement}
				onwheel={(e) => {
					if (e.deltaY !== 0) {
						e.preventDefault();
						e.currentTarget.scrollLeft += e.deltaY;
					}
				}}
			>
				<div
					class="flex w-fit gap-0.5 text-center text-sm rounded-full bg-transparent whitespace-nowrap"
				>
					<ViewSelector
						bind:value={viewOption}
						align="end"
						onChange={async (value) => {
							localStorage.workspaceViewOption = value;
							page = 1;
							await tick();
						}}
					/>
					{#if (tags ?? []).length > 0}
						<TagSelector
							bind:value={selectedTag}
							align="end"
							items={tags.map((tag) => {
								return { value: tag, label: tag };
							})}
							onChange={async () => {
								page = 1;
								await tick();
							}}
						/>
					{/if}
				</div>
				<Dropdown align="end">
					<Tooltip content={$i18n.t('Actions')}>
						<button
							class="flex h-8 min-w-0 max-w-28 items-center gap-1.5 rounded-xl bg-transparent px-1.5 text-[0.8125rem] font-normal text-gray-700 transition hover:text-gray-900 dark:text-gray-200 dark:hover:text-gray-100"
							type="button"
						>
							<span class="min-w-0 truncate">{$i18n.t('Actions')}</span>
							<ChevronDown className="size-3" strokeWidth="2.5" />
						</button>
					</Tooltip>
					{#snippet content()}
						<div>
							<DropdownMenu className="min-w-[10.625rem] shadow-sm">
								<button
									class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
									type="button"
									onclick={() => {
										enableAllHandler();
									}}
								>
									<CheckCircle className="size-3.5" />
									<div class="flex items-center">{$i18n.t('Enable All')}</div>
								</button>
								<button
									class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
									type="button"
									onclick={() => {
										disableAllHandler();
									}}
								>
									<Minus className="size-3.5" />
									<div class="flex items-center">{$i18n.t('Disable All')}</div>
								</button>
								<hr class="mx-1 my-0.5 border-gray-100 dark:border-gray-800" />
								<button
									class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
									type="button"
									onclick={() => {
										showAllHandler();
									}}
								>
									<Eye className="size-3.5" />
									<div class="flex items-center">{$i18n.t('Show All')}</div>
								</button>
								<button
									class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
									type="button"
									onclick={() => {
										hideAllHandler();
									}}
								>
									<EyeSlash className="size-3.5" />
									<div class="flex items-center">{$i18n.t('Hide All')}</div>
								</button>
							</DropdownMenu>
						</div>
					{/snippet}
				</Dropdown>
			</div>
		</div>
		{#if models !== null}
			{#if (models ?? []).length !== 0}
				<!-- Previous labels retained for i18n extraction: {$i18n.t('Sort by')} -->
				<div class="@container" id="model-list">
					<div
						class="grid grid-cols-[minmax(0,1fr)_9rem_8rem_9.5rem] items-center gap-x-4 px-2 @max-[48rem]:grid-cols-[minmax(0,1fr)_7rem_9.5rem] @max-[48rem]:gap-x-3 @max-[36rem]:grid-cols-[minmax(0,1fr)_9.5rem] @max-[36rem]:gap-x-2 min-h-6 text-xs text-gray-500 dark:text-gray-400"
					>
						<button
							class="flex min-w-0 flex-1 items-center gap-1 py-0.5 text-left"
							type="button"
							onclick={() => setSortKey('name')}
						>
							{$i18n.t('Name')}
							{#if sortKey === 'name'}
								{#if sortDirection === 'asc'}
									<ChevronUp className="size-2" />
								{:else}
									<ChevronDown className="size-2" />
								{/if}
							{/if}
						</button>
						<div class="@max-[48rem]:hidden">{$i18n.t('Owner')}</div>
						<button
							class="@max-[36rem]:hidden flex min-w-0 items-center gap-1 py-0.5 text-left"
							type="button"
							onclick={() => setSortKey('updated_at')}
						>
							{$i18n.t('Updated at')}
							{#if sortKey === 'updated_at'}
								{#if sortDirection === 'asc'}
									<ChevronUp className="size-2" />
								{:else}
									<ChevronDown className="size-2" />
								{/if}
							{/if}
						</button>
						<span class="sr-only">{$i18n.t('Actions')}</span>
					</div>
					<div class="grid gap-y-0.5">
						{#each models as model, index (model.id)}
							{@const localizedModelName = resolveLocalizedModelName(model, $i18n.language)}
							<ModelWorkspaceRow
								{accessModal}
								{shiftKey}
								{updatingModels}
								{openModel}
								{shouldIgnoreRowClick}
								{confirmDeleteModel}
								{toggleModelHandler}
								{cloneModelHandler}
								{hideModelHandler}
								{copyLinkHandler}
								{exportModelHandler}
								{pinModelHandler}
								bind:model={models[index]}
								{localizedModelName}
							/>
						{/each}
					</div>
				</div>
				{#if total > 30}
					<Pagination bind:page count={total} perPage={30} />
				{/if}
			{:else}
				<div class="flex w-full flex-col items-center justify-center py-16 pb-24">
					<div class="max-w-sm text-center text-gray-900 dark:text-gray-100">
						<div class="mb-1.5 text-sm">
							{hasFilters ? $i18n.t('No models found') : $i18n.t('No models yet')}
						</div>
						<div class="text-center text-xs leading-5 text-gray-500">
							{hasFilters
								? $i18n.t('Try adjusting your search or filter to find what you are looking for.')
								: $i18n.t('Items you create or that are shared with you will appear here.')}
						</div>
					</div>
				</div>
			{/if}
		{:else}
			<div class="w-full h-full flex justify-center items-center py-10">
				<Spinner variant="brand" />
			</div>
		{/if}
	</div>
{:else}
	<div class="w-full h-full flex justify-center items-center">
		<Spinner variant="brand" />
	</div>
{/if}
