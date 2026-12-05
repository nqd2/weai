<script lang="ts">
	import { getContext, createEventDispatcher } from 'svelte';
	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	import RecursiveFolder from './RecursiveFolder.svelte';

	interface Props {
		onUpdate?: ((event: CustomEvent<any>) => void) | undefined;
		onImport?: ((event: CustomEvent<any>) => void) | undefined;
		onChange?: ((event: CustomEvent<any>) => void) | undefined;
		folderRegistry?: any;
		folders?: any;
		shiftKey?: boolean;
		onDelete?: (folderId?: string) => void;
		onFolderUnreadCounts?: (counts?: Record<string, number>) => void;
	}

	let {
		onUpdate = undefined,
		onImport = undefined,
		onChange = undefined,
		folderRegistry = $bindable({}),
		folders = {},
		shiftKey = false,
		onDelete = () => {},
		onFolderUnreadCounts = () => {}
	}: Props = $props();

	let ownedList = $state([]);
	let sharedList = $state([]);

	$effect(() => {
		const rootKeys = Object.keys(folders)
			.filter((key) => {
				const f = folders[key];
				if (!f.name) return false;
				// Root folder: no parent, or shared folder whose parent isn't in our folders
				if (f.shared) {
					return !f.parent_id || !folders[f.parent_id];
				}
				return f.parent_id === null;
			})
			.sort((a, b) =>
				(folders[a].name ?? '').localeCompare(folders[b].name ?? '', undefined, {
					numeric: true,
					sensitivity: 'base'
				})
			);
		ownedList = rootKeys.filter((key) => !folders[key].shared);
		sharedList = rootKeys.filter((key) => folders[key].shared);
	});

	const onItemMove = (e?) => {
		if (e.originFolderId) {
			folderRegistry[e.originFolderId]?.setFolderItems();
		}
	};
	const notifyUpdate = (detail?: any) => {
		if (onUpdate) onUpdate(new CustomEvent('update', { detail }));
		else dispatch('update', detail);
	};
	const notifyImport = (detail?: any) => {
		if (onImport) onImport(new CustomEvent('import', { detail }));
		else dispatch('import', detail);
	};
	const notifyChange = (detail?: any) => {
		if (onChange) onChange(new CustomEvent('change', { detail }));
		else dispatch('change', detail);
	};
</script>

{#if ownedList.length > 0}
	<div role="list">
		{#each ownedList as folderId (folderId)}
			<RecursiveFolder
				className=""
				bind:folderRegistry
				{folders}
				{folderId}
				{shiftKey}
				{onDelete}
				{onItemMove}
				{onFolderUnreadCounts}
				onImport={(e) => {
					notifyImport(e.detail);
				}}
				onUpdate={(e) => {
					notifyUpdate(e.detail);
				}}
				onChange={(e) => {
					notifyChange(e.detail);
				}}
			/>
		{/each}
	</div>
{/if}

{#if sharedList.length > 0}
	<div class="w-full pl-2.5 text-[0.6875rem] text-gray-400 dark:text-gray-600 pt-2 pb-0.5">
		{$i18n.t('Shared')}
	</div>
	<div role="list">
		{#each sharedList as folderId (folderId)}
			<RecursiveFolder
				className=""
				bind:folderRegistry
				{folders}
				{folderId}
				{shiftKey}
				{onDelete}
				{onItemMove}
				{onFolderUnreadCounts}
				onImport={(e) => {
					notifyImport(e.detail);
				}}
				onUpdate={(e) => {
					notifyUpdate(e.detail);
				}}
				onChange={(e) => {
					notifyChange(e.detail);
				}}
			/>
		{/each}
	</div>
{/if}
