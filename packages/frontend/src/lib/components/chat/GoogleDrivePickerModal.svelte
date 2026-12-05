<script lang="ts">
	import { createEventDispatcher, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import Search from '$lib/components/icons/Search.svelte';
	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import Check from '$lib/components/icons/Check.svelte';
	import Select from '$lib/components/common/Select.svelte';

	import {
		listGoogleDriveFiles,
		type DriveFileItem,
		type DriveFileTypeFilter,
		type DriveOrderBy,
		type DrivePickerView
	} from '$lib/apis/google-drive';
	import { GoogleDriveConnectionError, type PickedDriveFile } from '$lib/utils/google-drive-picker';

	const dispatch = createEventDispatcher<{
		select: PickedDriveFile[];
		authError: void;
	}>();
	const i18n = getContext<Writable<i18nType>>('i18n');

	export let show = false;
	export let multiselect = true;

	type Crumb = { id: string | null; name: string; driveId?: string | null };

	const VIEW_TABS: Array<{ id: DrivePickerView; label: string }> = [
		{ id: 'recent', label: 'Recent' },
		{ id: 'my_drive', label: 'My Drive' },
		{ id: 'shared', label: 'Shared with me' },
		{ id: 'shared_drives', label: 'Shared drives' },
		{ id: 'starred', label: 'Starred' }
	];

	const TYPE_FILTERS: Array<{ id: DriveFileTypeFilter; label: string }> = [
		{ id: 'all', label: 'All' },
		{ id: 'sheets', label: 'Sheets' },
		{ id: 'docs', label: 'Docs' },
		{ id: 'slides', label: 'Slides' },
		{ id: 'pdf', label: 'PDF' }
	];

	let view: DrivePickerView = 'recent';
	let fileType: DriveFileTypeFilter = 'all';
	let orderBy: DriveOrderBy = 'modified';
	let layoutMode: 'list' | 'grid' = 'list';
	let searchQuery = '';
	let searchTimer: ReturnType<typeof setTimeout> | null = null;

	let breadcrumbs: Crumb[] = [];
	let currentFolderId: string | null = null;
	let currentDriveId: string | null = null;

	let items: DriveFileItem[] = [];
	let nextPageToken: string | null = null;
	let accountEmail = '';
	let loading = false;
	let loadingMore = false;
	let errorMessage = '';
	let selectedMap: Record<string, DriveFileItem> = {};
	let requestSeq = 0;

	$: selectedItems = Object.values(selectedMap);
	$: selectedCount = selectedItems.length;

	$: if (show) {
		resetAndLoad();
	}

	function resetAndLoad() {
		view = 'recent';
		fileType = 'all';
		orderBy = 'modified';
		searchQuery = '';
		breadcrumbs = [];
		currentFolderId = null;
		currentDriveId = null;
		selectedMap = {};
		errorMessage = '';
		loadFiles({ reset: true });
	}

	async function loadFiles({ reset = true }: { reset?: boolean } = {}) {
		const seq = ++requestSeq;
		if (reset) {
			loading = true;
			errorMessage = '';
		} else {
			loadingMore = true;
		}

		try {
			const res = await listGoogleDriveFiles(localStorage.token, {
				view,
				folderId: currentFolderId,
				driveId: currentDriveId,
				q: searchQuery,
				fileType,
				orderBy,
				pageToken: reset ? null : nextPageToken,
				pageSize: 40
			});
			if (seq !== requestSeq) return;
			accountEmail = res.account_email || accountEmail;
			items = reset ? res.items : [...items, ...res.items];
			nextPageToken = res.next_page_token ?? null;
		} catch (err) {
			if (seq !== requestSeq) return;
			if (err instanceof GoogleDriveConnectionError) {
				show = false;
				dispatch('authError');
				return;
			}
			errorMessage = err instanceof Error ? err.message : String(err);
		} finally {
			if (seq === requestSeq) {
				loading = false;
				loadingMore = false;
			}
		}
	}

	function selectView(nextView: DrivePickerView) {
		if (view === nextView && breadcrumbs.length === 0 && !searchQuery) return;
		view = nextView;
		breadcrumbs = [];
		currentFolderId = null;
		currentDriveId = null;
		loadFiles({ reset: true });
	}

	function selectFileType(nextType: DriveFileTypeFilter) {
		if (fileType === nextType) return;
		fileType = nextType;
		loadFiles({ reset: true });
	}

	function handleOrderChange() {
		loadFiles({ reset: true });
	}

	function handleSearchInput() {
		if (searchTimer) clearTimeout(searchTimer);
		searchTimer = setTimeout(() => {
			loadFiles({ reset: true });
		}, 250);
	}

	function clearSearch() {
		if (!searchQuery) return;
		searchQuery = '';
		if (searchTimer) clearTimeout(searchTimer);
		loadFiles({ reset: true });
	}

	function enterFolder(item: DriveFileItem) {
		if (item.is_shared_drive) {
			currentDriveId = item.drive_id || item.id;
			currentFolderId = null;
			breadcrumbs = [{ id: null, name: item.name, driveId: currentDriveId }];
		} else {
			if (breadcrumbs.length === 0) {
				const rootLabel = VIEW_TABS.find((t) => t.id === view)?.label ?? 'Drive';
				breadcrumbs = [{ id: null, name: rootLabel, driveId: currentDriveId }];
			}
			currentFolderId = item.id;
			breadcrumbs = [...breadcrumbs, { id: item.id, name: item.name, driveId: currentDriveId }];
		}
		searchQuery = '';
		loadFiles({ reset: true });
	}

	function jumpToBreadcrumb(index: number) {
		if (index < 0) {
			breadcrumbs = [];
			currentFolderId = null;
			currentDriveId = null;
		} else {
			const target = breadcrumbs[index];
			breadcrumbs = breadcrumbs.slice(0, index + 1);
			currentFolderId = target.id;
			currentDriveId = target.driveId ?? null;
			if (index === 0 && !target.driveId) {
				breadcrumbs = [];
			}
		}
		loadFiles({ reset: true });
	}

	function toggleFileSelection(item: DriveFileItem) {
		if (item.is_folder) {
			enterFolder(item);
			return;
		}
		if (selectedMap[item.id]) {
			const next = { ...selectedMap };
			delete next[item.id];
			selectedMap = next;
		} else if (multiselect) {
			selectedMap = { ...selectedMap, [item.id]: item };
		} else {
			selectedMap = { [item.id]: item };
		}
	}

	function handleItemDoubleClick(item: DriveFileItem) {
		if (item.is_folder) {
			enterFolder(item);
			return;
		}
		emitSelection([item]);
	}

	function emitSelection(chosen: DriveFileItem[]) {
		const picked: PickedDriveFile[] = chosen.map((item) => ({
			id: item.id,
			name: item.name,
			mimeType: item.mime_type,
			url: item.url || `https://drive.google.com/file/d/${item.id}/view`
		}));
		show = false;
		dispatch('select', picked);
	}

	function confirmSelection() {
		if (selectedItems.length === 0) return;
		emitSelection(selectedItems);
	}

	function formatDate(iso: string): string {
		if (!iso) return '—';
		const date = new Date(iso);
		if (Number.isNaN(date.getTime())) return '—';
		return new Intl.DateTimeFormat(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric'
		}).format(date);
	}

	function formatSize(bytes: number | null): string {
		if (bytes === null || bytes === undefined || bytes < 0) return '—';
		if (bytes < 1024) return `${bytes} B`;
		if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
		if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
		return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
	}
</script>

<Modal
	bind:show
	size="xl"
	ariaLabel={$i18n.t('Google Drive')}
	className="bg-white dark:bg-gray-900 rounded-2xl border border-gray-200/80 dark:border-white/[0.08] overflow-hidden shadow-2xl"
>
	<div class="flex flex-col text-gray-900 dark:text-gray-100">
		<!-- Header -->
		<div
			class="flex items-center justify-between gap-3 border-b border-gray-200/80 dark:border-white/[0.08] px-5 py-3.5"
		>
			<div class="flex min-w-0 items-center gap-2.5">
				<div
					class="flex size-8 shrink-0 items-center justify-center rounded-lg bg-gray-100/80 dark:bg-white/[0.06]"
				>
					<MaterialFileIcon filename="drive" mimeType="application/vnd.google-apps.folder" className="size-5" />
				</div>
				<div class="min-w-0">
					<h2 class="text-sm font-semibold text-gray-900 dark:text-white">
						{$i18n.t('Select from Google Drive')}
					</h2>
					{#if accountEmail}
						<p class="truncate text-xs text-gray-500 dark:text-gray-400">
							{accountEmail}
						</p>
					{/if}
				</div>
			</div>

			<button
				type="button"
				aria-label={$i18n.t('Close')}
				class="inline-flex size-8 items-center justify-center rounded-lg text-gray-500 transition hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-white/[0.06] dark:hover:text-white"
				on:click={() => {
					show = false;
				}}
			>
				<XMark className="size-4" />
			</button>
		</div>

		<!-- Search & View Controls -->
		<div
			class="flex flex-col gap-2.5 border-b border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02] px-5 py-3"
		>
			<div class="flex flex-wrap items-center gap-2">
				<!-- Search input -->
				<div class="relative flex-1 min-w-[14rem]">
					<div
						class="pointer-events-none absolute inset-y-0 left-3 flex items-center text-gray-400 dark:text-gray-500"
					>
						<Search className="size-4" />
					</div>
					<input
						type="text"
						bind:value={searchQuery}
						on:input={handleSearchInput}
						on:keydown={(e) => {
							if (e.key === 'Enter') {
								e.preventDefault();
								if (searchTimer) clearTimeout(searchTimer);
								loadFiles({ reset: true });
							}
						}}
						placeholder={$i18n.t('Search in Google Drive...')}
						class="w-full rounded-lg border border-gray-200 bg-white py-1.5 pl-9 pr-8 text-xs text-gray-900 placeholder:text-gray-400 outline-none transition focus:border-blue-500 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:placeholder:text-gray-500 dark:focus:border-blue-400"
					/>
					{#if searchQuery}
						<button
							type="button"
							aria-label={$i18n.t('Clear search')}
							class="absolute inset-y-0 right-2 flex items-center text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
							on:click={clearSearch}
						>
							<XMark className="size-3.5" />
						</button>
					{/if}
				</div>

				<!-- Sort select -->
				<Select
					bind:value={orderBy}
					onChange={handleOrderChange}
					ariaLabel={$i18n.t('Sort by')}
					align="end"
					items={[
						{ value: 'modified', label: $i18n.t('Last modified') },
						{ value: 'viewed', label: $i18n.t('Last opened') },
						{ value: 'name', label: $i18n.t('Name (A-Z)') }
					]}
					triggerClass="flex h-7 items-center justify-between gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 text-xs text-gray-700 outline-none transition hover:bg-gray-50 focus:border-blue-500 dark:border-white/[0.08] dark:bg-gray-900 dark:text-gray-200 dark:hover:bg-white/[0.06] dark:focus:border-blue-400"
				/>

				<!-- List / Grid toggle -->
				<div
					class="inline-flex rounded-lg border border-gray-200 bg-white p-0.5 dark:border-white/[0.08] dark:bg-white/[0.03]"
					role="group"
					aria-label={$i18n.t('Layout')}
				>
					<button
						type="button"
						class="rounded-md px-2.5 py-1 text-xs font-medium transition {layoutMode === 'list'
							? 'bg-gray-900 text-white dark:bg-white dark:text-gray-950'
							: 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white'}"
						on:click={() => {
							layoutMode = 'list';
						}}
					>
						{$i18n.t('List')}
					</button>
					<button
						type="button"
						class="rounded-md px-2.5 py-1 text-xs font-medium transition {layoutMode === 'grid'
							? 'bg-gray-900 text-white dark:bg-white dark:text-gray-950'
							: 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white'}"
						on:click={() => {
							layoutMode = 'grid';
						}}
					>
						{$i18n.t('Grid')}
					</button>
				</div>
			</div>

			<!-- Navigation Tabs & File Type Filter Pills -->
			<div class="flex flex-wrap items-center justify-between gap-2">
				<div class="flex flex-wrap items-center gap-1" role="tablist">
					{#each VIEW_TABS as tab}
						<button
							type="button"
							role="tab"
							aria-selected={view === tab.id}
							class="rounded-lg px-2.5 py-1 text-xs font-medium transition {view === tab.id
								? 'bg-gray-900 text-white dark:bg-white dark:text-gray-950'
								: 'text-gray-600 hover:bg-gray-200/70 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-white/[0.06] dark:hover:text-white'}"
							on:click={() => selectView(tab.id)}
						>
							{$i18n.t(tab.label)}
						</button>
					{/each}
				</div>

				<div class="flex flex-wrap items-center gap-1">
					{#each TYPE_FILTERS as filter}
						<button
							type="button"
							class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition {fileType ===
							filter.id
								? 'border-gray-900 bg-gray-900 text-white dark:border-white dark:bg-white dark:text-gray-950'
								: 'border-gray-200 bg-white text-gray-600 hover:border-gray-300 hover:text-gray-900 dark:border-white/[0.1] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.08]'}"
							on:click={() => selectFileType(filter.id)}
						>
							{$i18n.t(filter.label)}
						</button>
					{/each}
				</div>
			</div>

			<!-- Breadcrumbs -->
			{#if breadcrumbs.length > 0 && !searchQuery}
				<nav class="flex flex-wrap items-center gap-1 pt-0.5 text-xs text-gray-500 dark:text-gray-400">
					{#if view === 'shared_drives'}
						<button
							type="button"
							class="rounded px-1.5 py-0.5 hover:bg-gray-200/70 hover:text-gray-900 dark:hover:bg-white/[0.06] dark:hover:text-white"
							on:click={() => jumpToBreadcrumb(-1)}
						>
							{$i18n.t('Shared drives')}
						</button>
						<ChevronRight className="size-3 shrink-0" />
					{/if}
					{#each breadcrumbs as crumb, idx}
						<button
							type="button"
							class="max-w-[14rem] truncate rounded px-1.5 py-0.5 transition {idx ===
							breadcrumbs.length - 1
								? 'font-medium text-gray-900 dark:text-white'
								: 'hover:bg-gray-200/70 hover:text-gray-900 dark:hover:bg-white/[0.06] dark:hover:text-white'}"
							on:click={() => jumpToBreadcrumb(idx)}
						>
							{crumb.name}
						</button>
						{#if idx < breadcrumbs.length - 1}
							<ChevronRight className="size-3 shrink-0" />
						{/if}
					{/each}
				</nav>
			{/if}
		</div>

		<!-- Content Area -->
		<div class="h-[25rem] overflow-y-auto px-5 py-3">
			{#if loading}
				<div class="flex h-full flex-col items-center justify-center gap-2 text-xs text-gray-500 dark:text-gray-400">
					<Spinner className="size-5" />
					<span>{$i18n.t('Loading Google Drive files...')}</span>
				</div>
			{:else if errorMessage}
				<div
					class="flex h-full flex-col items-center justify-center gap-3 rounded-xl border border-dashed border-gray-200 p-6 text-center dark:border-white/[0.1]"
				>
					<p class="max-w-md text-xs text-rose-600 dark:text-rose-400">{errorMessage}</p>
					<button
						type="button"
						class="rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
						on:click={() => loadFiles({ reset: true })}
					>
						{$i18n.t('Retry')}
					</button>
				</div>
			{:else if items.length === 0}
				<div
					class="flex h-full flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed border-gray-200 p-6 text-center dark:border-white/[0.1]"
				>
					<p class="text-sm font-medium text-gray-700 dark:text-gray-200">
						{$i18n.t('No files found')}
					</p>
					<p class="text-xs text-gray-500 dark:text-gray-400">
						{$i18n.t('Try another search query, tab, or file type filter.')}
					</p>
				</div>
			{:else if layoutMode === 'list'}
				<div class="flex flex-col divide-y divide-gray-200/70 dark:divide-white/[0.06]">
					{#each items as item (item.id)}
						{@const isSelected = Boolean(selectedMap[item.id])}
						<button
							type="button"
							class="group flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left transition {isSelected
								? 'bg-blue-50/80 dark:bg-blue-500/15'
								: 'hover:bg-gray-100/80 dark:hover:bg-white/[0.04]'}"
							on:click={() => toggleFileSelection(item)}
							on:dblclick={() => handleItemDoubleClick(item)}
						>
							<!-- Selection indicator or folder spacer -->
							<div class="flex size-5 shrink-0 items-center justify-center">
								{#if !item.is_folder}
									<div
										class="flex size-4 items-center justify-center rounded border transition {isSelected
											? 'border-blue-600 bg-blue-600 text-white dark:border-blue-400 dark:bg-blue-500'
											: 'border-gray-300 bg-white dark:border-white/20 dark:bg-transparent'}"
									>
										{#if isSelected}
											<Check className="size-3" />
										{/if}
									</div>
								{/if}
							</div>

							<!-- File icon -->
							<div
								class="flex size-8 shrink-0 items-center justify-center rounded-lg bg-gray-100/80 dark:bg-white/[0.06]"
							>
								<MaterialFileIcon filename={item.name} mimeType={item.mime_type} className="size-5" />
							</div>

							<!-- Name & Owner -->
							<div class="min-w-0 flex-1">
								<div class="truncate text-xs font-medium text-gray-900 dark:text-gray-100">
									{item.name}
								</div>
								<div class="truncate text-[11px] text-gray-500 dark:text-gray-400">
									{item.owner || (item.is_folder ? $i18n.t('Folder') : '')}
								</div>
							</div>

							<!-- Modified date -->
							<div class="hidden w-24 shrink-0 text-right text-[11px] text-gray-500 dark:text-gray-400 sm:block">
								{formatDate(item.modified_time)}
							</div>

							<!-- Size or Chevron -->
							<div class="flex w-16 shrink-0 items-center justify-end text-[11px] text-gray-500 dark:text-gray-400">
								{#if item.is_folder}
									<ChevronRight className="size-4 text-gray-400 group-hover:text-gray-700 dark:group-hover:text-gray-200" />
								{:else}
									{formatSize(item.size)}
								{/if}
							</div>
						</button>
					{/each}
				</div>
			{:else}
				<div class="grid grid-cols-2 gap-2.5 sm:grid-cols-3 md:grid-cols-4">
					{#each items as item (item.id)}
						{@const isSelected = Boolean(selectedMap[item.id])}
						<button
							type="button"
							class="group relative flex flex-col items-start gap-2.5 rounded-xl border p-3 text-left transition {isSelected
								? 'border-blue-500 bg-blue-50/70 dark:border-blue-400 dark:bg-blue-500/15'
								: 'border-gray-200/80 bg-white/70 hover:bg-gray-50 dark:border-white/[0.08] dark:bg-white/[0.02] dark:hover:bg-white/[0.05]'}"
							on:click={() => toggleFileSelection(item)}
							on:dblclick={() => handleItemDoubleClick(item)}
						>
							<div class="flex w-full items-start justify-between gap-2">
								<div
									class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-gray-100/80 dark:bg-white/[0.08]"
								>
									<MaterialFileIcon filename={item.name} mimeType={item.mime_type} className="size-6" />
								</div>
								{#if !item.is_folder}
									<div
										class="flex size-4 shrink-0 items-center justify-center rounded border transition {isSelected
											? 'border-blue-600 bg-blue-600 text-white dark:border-blue-400 dark:bg-blue-500'
											: 'border-gray-300 bg-white dark:border-white/20 dark:bg-transparent'}"
									>
										{#if isSelected}
											<Check className="size-3" />
										{/if}
									</div>
								{:else}
									<ChevronRight className="size-4 text-gray-400" />
								{/if}
							</div>

							<div class="w-full min-w-0">
								<div class="truncate text-xs font-medium text-gray-900 dark:text-gray-100" title={item.name}>
									{item.name}
								</div>
								<div class="mt-0.5 truncate text-[11px] text-gray-500 dark:text-gray-400">
									{item.is_folder ? $i18n.t('Folder') : formatDate(item.modified_time)}
								</div>
							</div>
						</button>
					{/each}
				</div>
			{/if}

			{#if nextPageToken && !loading}
				<div class="mt-3 flex justify-center">
					<button
						type="button"
						disabled={loadingMore}
						class="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-3.5 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 disabled:opacity-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
						on:click={() => loadFiles({ reset: false })}
					>
						{#if loadingMore}
							<Spinner className="size-3.5" />
						{/if}
						<span>{$i18n.t('Load more')}</span>
					</button>
				</div>
			{/if}
		</div>

		<!-- Footer -->
		<div
			class="flex items-center justify-between gap-3 border-t border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02] px-5 py-3"
		>
			<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
				{#if selectedCount > 0}
					<span class="font-medium text-gray-800 dark:text-gray-200">
						{$i18n.t('{{count}} selected', { count: selectedCount })}
					</span>
					<button
						type="button"
						class="text-xs text-blue-600 hover:underline dark:text-blue-400"
						on:click={() => {
							selectedMap = {};
						}}
					>
						{$i18n.t('Clear')}
					</button>
				{:else}
					<span>{$i18n.t('Double-click a file to attach immediately.')}</span>
				{/if}
			</div>

			<div class="flex items-center gap-2">
				<button
					type="button"
					class="rounded-lg border border-gray-200 bg-white px-3.5 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
					on:click={() => {
						show = false;
					}}
				>
					{$i18n.t('Cancel')}
				</button>
				<button
					type="button"
					disabled={selectedCount === 0}
					class="rounded-lg bg-gray-900 px-4 py-1.5 text-xs font-medium text-white transition hover:bg-black disabled:cursor-not-allowed disabled:opacity-40 dark:bg-white dark:text-gray-950 dark:hover:bg-gray-200"
					on:click={confirmSelection}
				>
					{selectedCount > 0
						? $i18n.t('Select ({{count}})', { count: selectedCount })
						: $i18n.t('Select')}
				</button>
			</div>
		</div>
	</div>
</Modal>
