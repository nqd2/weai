<script lang="ts">
	import Fuse from 'fuse.js';
	import { getContext, onDestroy, onMount, tick } from 'svelte';

	import {
		folders,
		models,
		user
	} from '$lib/stores';
	import { WEAI_API_BASE_URL } from '$lib/constants';
	import { getFolders } from '$lib/apis/folders';
	import { searchKnowledgeBases } from '$lib/apis/knowledge/base';
	import { searchKnowledgeFiles } from '$lib/apis/knowledge/files';
	import { decodeString } from '$lib/utils/string';
	import { isValidHttpUrl, isYoutubeUrl } from '$lib/utils/url';
	import {
		resolveLocalizedModelDescription,
		resolveLocalizedModelName
	} from '$lib/utils/localizedContent';
	import { isTemporaryChatId } from '$lib/utils/chatId';

	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ModelIcon from '$lib/components/common/ModelIcon.svelte';
	import Database from '$lib/components/icons/Database.svelte';
	import DocumentPage from '$lib/components/icons/DocumentPage.svelte';
	import Folder from '$lib/components/icons/Folder.svelte';
	import GlobeAlt from '$lib/components/icons/GlobeAlt.svelte';
	import Youtube from '$lib/components/icons/Youtube.svelte';
	import { toast } from 'svelte-sonner';

	const i18n = getContext<any>('i18n');

	export let query = '';
	export let onSelect: (e: any) => void = () => {};
	export let fileUploadEnabled: boolean = true;

	let selectedIdx = 0;
	export let filteredItems: any[] = [];
	let searchDebounceTimer: ReturnType<typeof setTimeout>;

	let knowledgeItems: any[] = [];
	let fileItems: any[] = [];
	let modelItems: any[] = [];
	let filteredModels: any[] = [];
	let knowledgeResults: any[] = [];

	$: modelItems = (($models ?? []) as any[])
		.filter((model) => !model?.info?.meta?.hidden)
		.map((model) => ({
			...model,
			modelName: resolveLocalizedModelName(model, $i18n.language),
			tags: model?.info?.meta?.tags?.map((tag: any) => tag.name).join(' '),
			desc: resolveLocalizedModelDescription(model, $i18n.language)
		}));

	$: fuse = new Fuse(modelItems, {
		keys: ['value', 'tags', 'modelName'],
		threshold: 0.5
	});

	$: filteredModels = query ? fuse.search(query).map((e) => e.item) : modelItems;
	let webUploadEnabled: boolean = true;
	$: webUploadEnabled = $user?.role === 'admin' || ($user?.permissions?.chat?.web_upload ?? true);
	$: knowledgeResults = [
		...(query.startsWith('http')
			? isYoutubeUrl(query)
				? [{ type: 'youtube', name: query, description: query }]
				: [{ type: 'web', name: query, description: query }]
			: []),
		...folderItems,
		...knowledgeItems,
		...fileItems
	].filter((item) =>
		['youtube', 'web'].includes(item.type) ? webUploadEnabled : fileUploadEnabled
	);

	$: filteredItems = [
		...knowledgeResults.map((data) => ({ type: data.type, data })),
		...filteredModels.map((data) => ({ type: 'model', data }))
	];

	$: if (query) {
		selectedIdx = 0;
	}

	$: selectedIdx = Math.min(selectedIdx, Math.max(filteredItems.length - 1, 0));

	$: if (query !== undefined) {
		clearTimeout(searchDebounceTimer);
		searchDebounceTimer = setTimeout(() => {
			getItems();
		}, 200);
	}

	onDestroy(() => {
		clearTimeout(searchDebounceTimer);
	});

	const getItems = () => {
		getKnowledgeItems();
		getKnowledgeFileItems();
	};

	$: folderItems = (($folders ?? []) as any[])
		.map((folder) => ({
			...folder,
			type: 'folder',
			description: $i18n.t('Folder'),
			title: folder.name
		}))
		.filter((folder: any) => folder.name.toLowerCase().includes(query.toLowerCase()));

	const getKnowledgeItems = async () => {
		const res = await searchKnowledgeBases(localStorage.token, query).catch(() => null);

		if (res) {
			knowledgeItems = res.items.map((item: any) => ({
				...item,
				type: 'collection'
			}));
		}
	};

	const getKnowledgeFileItems = async () => {
		const res = await searchKnowledgeFiles(localStorage.token, query).catch(() => null);

		if (res) {
			fileItems = res.items.map((item: any) => ({
				...item,
				type: 'file',
				name: item.filename,
				description: item.collection ? item.collection.name : ''
			}));
		}
	};

	const selectKnowledgeItem = (item: any) => {
			if (['youtube', 'web'].includes(item.type)) {
			if (isValidHttpUrl(query)) {
				onSelect({ type: 'web', data: query });
			} else {
				toast.error(
					$i18n.t('Oops! Looks like the URL is invalid. Please double-check and try again.')
				);
			}
			return;
		}

		onSelect({ type: 'knowledge', data: item });
	};

	export const selectUp = () => {
		selectedIdx = Math.max(0, selectedIdx - 1);
	};

	export const selectDown = () => {
		selectedIdx = Math.min(selectedIdx + 1, filteredItems.length - 1);
	};

	export const select = async () => {
		const item = filteredItems[selectedIdx];
		if (!item) return;

		if (item.type === 'model') {
			onSelect({ type: 'model', data: item.data });
		} else {
			selectKnowledgeItem(item.data);
		}
	};

	onMount(async () => {
		if ($folders === null) {
			await folders.set(await getFolders(localStorage.token));
		}

		await tick();
	});
</script>

{#if knowledgeResults.length > 0 || query.startsWith('http')}
	{#each knowledgeResults as item, idx}
		{@const itemIdx = idx}
		{#if idx === 0 || item?.type !== knowledgeResults[idx - 1]?.type}
			<div class="app-muted mb-0.5 px-2 pt-1 pb-0.5 text-[0.625rem] leading-none">
				{#if item?.type === 'folder'}
					{$i18n.t('Folders')}
				{:else if item?.type === 'collection'}
					{$i18n.t('Collections')}
				{:else if item?.type === 'file'}
					{$i18n.t('Files')}
				{/if}
			</div>
		{/if}

		<button
			class="flex h-6 w-full max-w-full items-center justify-between overflow-hidden rounded-xl px-2 text-left text-[0.8125rem] transition-colors duration-75 hover:bg-gray-50/40 dark:hover:bg-gray-800/40 {itemIdx ===
			selectedIdx
				? 'app-interactive-active selected-command-option-button'
				: ''}"
			type="button"
			on:click={() => {
				selectKnowledgeItem(item);
			}}
			on:mousemove={() => {
				selectedIdx = itemIdx;
			}}
			data-selected={itemIdx === selectedIdx}
		>
			<div class="flex w-full min-w-0 items-center gap-2 overflow-hidden">
				<Tooltip
					className="app-icon-muted flex w-4 shrink-0 items-center justify-center"
					content={item?.legacy
						? $i18n.t('Legacy')
						: item?.type === 'file'
							? `${item?.collection?.name} > ${$i18n.t('File')}`
							: item?.type === 'collection'
								? $i18n.t('Collection')
								: item?.type === 'youtube'
									? $i18n.t('YouTube')
									: item?.type === 'web'
										? $i18n.t('Web')
										: ''}
					placement="top"
				>
					{#if item?.type === 'collection'}
						<Database className="size-3.5" />
					{:else if item?.type === 'folder'}
						<Folder className="size-3.5" />
					{:else if item?.type === 'youtube'}
						<Youtube className="size-3.5" />
					{:else if item?.type === 'web'}
						<GlobeAlt className="size-3.5" />
					{:else}
						<DocumentPage className="size-3.5" />
					{/if}
				</Tooltip>

				<Tooltip
					className="min-w-0 flex-1"
					content={`${decodeString(item?.name)}`}
					placement="top-start"
				>
					<div class="line-clamp-1 min-w-0 overflow-hidden break-all">
						{decodeString(item?.name)}
					</div>
				</Tooltip>
			</div>
		</button>
	{/each}
{/if}

{#if filteredModels.length > 0}
	<div class="app-muted mb-0.5 px-2 pt-1 pb-0.5 text-[0.625rem] leading-none">
		{$i18n.t('Models')}
	</div>

	{#each filteredModels as model, modelIdx}
		{@const itemIdx = knowledgeResults.length + modelIdx}
		<Tooltip content={model.id} placement="top-start">
			<button
				class="flex h-6 w-full items-center rounded-xl px-2 text-left text-[0.8125rem] transition-colors duration-75 hover:bg-gray-50/40 dark:hover:bg-gray-800/40 {itemIdx ===
				selectedIdx
					? 'app-interactive-active selected-command-option-button'
					: ''}"
				type="button"
				on:click={() => {
					onSelect({ type: 'model', data: model });
				}}
				on:mousemove={() => {
					selectedIdx = itemIdx;
				}}
				on:focus={() => {}}
				data-selected={itemIdx === selectedIdx}
			>
				<div class="flex min-w-0 items-center gap-2">
					<ModelIcon
						modelId={model.id}
						alt={resolveLocalizedModelName(model, $i18n.language) ?? model.id}
						className="size-4 rounded-full"
					/>
					<div class="min-w-0 truncate">
						{resolveLocalizedModelName(model, $i18n.language)}
					</div>
				</div>
			</button>
		</Tooltip>
	{/each}
{/if}
