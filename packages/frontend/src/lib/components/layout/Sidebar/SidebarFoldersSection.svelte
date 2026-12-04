<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { user, config, selectedFolder } from '$lib/stores';
	import { updateFolderParentIdById } from '$lib/apis/folders';
	import SidebarSection from './Section.svelte';
	import Folders from './Folders.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		shiftKey,
		showCreateFolderModal = $bindable(),
		showFolders = $bindable(),
		folders,
		folderRegistry = $bindable(),
		initFolders,
		initChatList,
		applyFolderUnreadCounts,
		importChatHandler
	}: {
		shiftKey: any;
		showCreateFolderModal: any;
		showFolders: any;
		folders: any;
		folderRegistry: any;
		initFolders: any;
		initChatList: any;
		applyFolderUnreadCounts: any;
		importChatHandler: any;
	} = $props();
</script>

{#if $config?.features?.enable_folders && ($user?.role === 'admin' || ($user?.permissions?.features?.folders ?? true))}
	<SidebarSection
		id="sidebar-folders"
		bind:open={showFolders}
		name={$i18n.t('Folders')}
		onAdd={() => {
			showCreateFolderModal = true;
		}}
		onAddLabel={$i18n.t('New Folder')}
		onItemDrop={async (e) => {
			const { type, id, item } = e.detail;
			if (type === 'folder') {
				if (folders[id].parent_id === null) {
					return;
				}
				const res = await updateFolderParentIdById(localStorage.token, id, null).catch((error) => {
					toast.error(`${error}`);
					return null;
				});
				if (res) {
					await initFolders();
				}
			}
		}}
	>
		<Folders
			bind:folderRegistry
			{folders}
			{shiftKey}
			onFolderUnreadCounts={applyFolderUnreadCounts}
			onDelete={(folderId) => {
				let id = $selectedFolder?.id;
				while (id && id !== folderId) id = folders[id]?.parent_id;
				if (id) selectedFolder.set(null);
				initChatList();
			}}
			onUpdate={() => {
				initChatList();
			}}
			onImport={(e) => {
				const { folderId, items } = e.detail;
				importChatHandler(items, false, folderId);
			}}
			onChange={async () => {
				initChatList();
			}}
		/>
	</SidebarSection>
{/if}
