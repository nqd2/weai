<script lang="ts">
	import { untrack } from 'svelte';
	import { createSidebarSelection } from './Sidebar/sidebarSelectionStore.svelte';
	import { importSidebarChats } from './Sidebar/sidebarChatImport';
	import { MIN_WIDTH, MAX_WIDTH } from './Sidebar/sidebarResize';
	import SidebarCollapsedRail from './Sidebar/SidebarCollapsedRail.svelte';
	import SidebarPinnedNav from './Sidebar/SidebarPinnedNav.svelte';
	import SidebarFoldersSection from './Sidebar/SidebarFoldersSection.svelte';
	import SidebarChatListSection from './Sidebar/SidebarChatListSection.svelte';
	import SidebarResizeHandle from './Sidebar/SidebarResizeHandle.svelte';
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import Sortable from 'sortablejs';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import {
		user,
		chats,
		settings,
		chatId,
		tags,
		folders as _folders,
		showSidebar,
		showTabs,
		showSearch,
		mobile,
		temporaryChatEnabled,
		socket,
		config,
		visibleControls,
		selectedFolder,
		WEAI_NAME,
		sidebarWidth
	} from '$lib/stores';
	import {
		allLoaded,
		loadNextChatListPage,
		refreshChatList,
		refreshSidebar,
		registerFolderRefreshHandler,
		setAllChatsRead,
		setChatActive,
		setChatReadAt
	} from '$lib/stores/chatList';
	import { onMount, getContext, setContext, tick } from 'svelte';

	const i18n: any = getContext('i18n');
	// Preserve the former app sidebar label for i18n extraction.
	// t('App navigation')
	let canImportChats = $derived(
		$user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true)
	);
	import { getAllTags } from '$lib/apis/chats/tags';
	import { archiveChatById, deleteChatById, markChatsRead } from '$lib/apis/chats/crud';
	import { createNewFolder, getFolders, getSharedFolders } from '$lib/apis/folders';
	import { updateUserSettings } from '$lib/apis/users';
	import { WEAI_API_BASE_URL, WEAI_BASE_URL } from '$lib/constants';
	import InboxButton from './InboxButton.svelte';
	import InboxHost from './InboxHost.svelte';
	import InboxPanel from './InboxPanel.svelte';
	let inboxHost: InboxHost = $state.raw();
	let inboxPanel: InboxPanel = $state.raw();
	let inboxOpened = $derived(
		$config?.features?.enable_notifications &&
			!!$page.state.inbox &&
			$page.state.inboxUserId === $user?.id
	);

	import UserMenu from './Sidebar/UserMenu.svelte';

	import Folder from '../common/Folder.svelte';

	import Tooltip from '../common/Tooltip.svelte';

	import SearchModal from './SearchModal.svelte';
	import FolderModal from './Sidebar/Folders/FolderModal.svelte';

	import Sidebar from '../icons/Sidebar.svelte';

	import ArchiveBoxIcon from '../icons/ArchiveBox.svelte';
	import GarbageBinIcon from '../icons/GarbageBin.svelte';
	import XMarkIcon from '../icons/XMark.svelte';
	import ConfirmDialog from '../common/ConfirmDialog.svelte';

	import MobileSwipePanel from '../common/MobileSwipePanel.svelte';
	const DEFAULT_PINNED_ITEMS = ['workspace'];
	let scrollTop = $state(0);
	let navElement: HTMLDivElement = $state();
	let openSidebarButton: HTMLButtonElement = $state();
	let closeSidebarButton: HTMLButtonElement = $state();
	let shiftKey = $state(false);
	let selectedChatId = $state(null);
	const { selectedChatIds, selectionBusy, chatSelection } = createSidebarSelection(
		() => navElement
	);
	let showDeleteSelectedConfirm = $state(false);
	let deleteSelectedIds: string[] = $state([]);
	let canDeleteChats = $derived(
		$user?.role === 'admin' || ($user?.permissions?.chat?.delete ?? true)
	);
	setContext('sidebar-chat-selection', chatSelection);
	const applySelectedChatAction = async (action: 'archive' | 'delete', ids: string[]) => {
		if ($selectionBusy || ids.length === 0 || (action === 'delete' && !canDeleteChats)) return;
		selectionBusy.set(true);
		const succeeded = new Set<string>();
		try {
			for (const id of ids) {
				try {
					const result = await (action === 'archive' ? archiveChatById : deleteChatById)(
						localStorage.token,
						id
					);
					if (!result) throw new Error('Chat action failed');
					succeeded.add(id);
				} catch (error) {
					console.error(`Failed to ${action} chat:`, error);
				}
			}
			selectedChatIds.update(
				(selected) => new Set([...selected].filter((id) => !succeeded.has(id)))
			);
			if (succeeded.size > 0) {
				toast.success(
					$i18n.t(action === 'archive' ? '{{count}} chats archived.' : '{{count}} chats deleted.', {
						count: succeeded.size
					})
				);
				if (succeeded.has($chatId)) {
					await goto('/');
					chatId.set('');
				}
				await Promise.all([
					refreshSidebar(localStorage.token),
					...(action === 'delete'
						? [getAllTags(localStorage.token).then((value) => tags.set(value))]
						: [])
				]);
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			if (succeeded.size < ids.length) {
				toast.error(
					$i18n.t('Could not update {{count}} chats. They remain selected so you can try again.', {
						count: ids.length - succeeded.size
					})
				);
			}
			selectionBusy.set(false);
			if ($selectedChatIds.size === 0) chatSelection.clear();
		}
	};
	// Follow chatId changes on navigation; preserve the click's optimistic highlight until chatId catches up.
	$effect(() => {
		selectedChatId = $chatId || null;
	});
	// Pagination variables
	let chatListLoading = $state(false);
	let chatListReady = $state(false);
	// Read pagination state when the shared list publishes its rows.
	let allChatsLoaded = $derived($chats !== null && allLoaded);
	let showCreateFolderModal = $state(false);
	let showPinnedModels = $state(true);
	let showFolders = $state(false);
	let showSharedFolders = false;
	let showChatsMenu = $state(false);
	let folders = $state<Record<string, any>>({});
	type SelectedSidebarFolder = { id: string } | null;
	let folderRegistry: Record<
		string,
		{
			setFolderItems?: () => unknown;
			upsertChat?: (chat: Record<string, unknown>) => unknown;
			setChatActive?: (chatId: string, active: boolean, pendingApproval: boolean) => boolean;
			setChatReadAt?: (chatId: string, lastReadAt: number) => boolean;
			setAllChatsRead?: () => unknown;
		}
	> = $state({});
	let newFolderId = null;
	let sharedFolders: any[] = [];
	const initSelectedFolderChats = (folder: SelectedSidebarFolder) => {
		if (!folder?.id) {
			return;
		}
		folderRegistry[folder.id]?.setFolderItems?.();
	};
	let pinnedItems = $derived($settings?.pinnedMenuItems ?? DEFAULT_PINNED_ITEMS);
	let isMenuItemVisible = $derived((id) => {
		switch (id) {
			case 'workspace':
				return Boolean($user);
			default:
				return false;
		}
	});
	const getMenuItemMeta = (id) => {
		const items = {
			workspace: {
				label: $i18n.t('Workspace'),
				href: '/workspace/documents',
				iconType: 'workspace'
			}
		};
		return items[id];
	};
	const menuItemPathPrefixes = {
		workspace: '/workspace'
	};
	const getActiveMenuItemId = (pathname) => {
		for (const [id, pathPrefix] of Object.entries(menuItemPathPrefixes)) {
			if (pathname === pathPrefix || pathname.startsWith(`${pathPrefix}/`)) {
				return id;
			}
		}
		return null;
	};
	let activeMenuItemId = $derived(getActiveMenuItemId($page.url.pathname));
	const sortPinnedItems = (el: HTMLElement) => {
		let sortable: Sortable | undefined;
		$effect(() => {
			if ($mobile) return;
			sortable = new Sortable(el, {
				animation: 150,
				onUpdate: async (event) => {
					const itemId = event.item.dataset.id;
					const newIndex = event.newIndex;
					const current = [...pinnedItems];
					const oldIndex = current.indexOf(itemId);
					current.splice(oldIndex, 1);
					current.splice(newIndex, 0, itemId);
					settings.set({ ...$settings, pinnedMenuItems: current });
					await updateUserSettings(localStorage.token, { ui: { pinnedMenuItems: current } });
				}
			});
			return () => sortable?.destroy();
		});
	};
	$effect(() => {
		const folder = $selectedFolder as SelectedSidebarFolder;
		untrack(() => initSelectedFolderChats(folder));
	});
	const initFolders = async () => {
		if ($config?.features?.enable_folders === false) {
			return;
		}
		const [folderList, sharedFolderList] = await Promise.all([
			getFolders(localStorage.token).catch((error) => {
				return [];
			}),
			getSharedFolders(localStorage.token).catch((error) => {
				return [];
			})
		]);
		_folders.set(folderList.sort((a, b) => b.updated_at - a.updated_at));
		sharedFolders = sharedFolderList;
		const folderMap: Record<string, any> = {};
		// First pass: Initialize all folder entries
		for (const folder of folderList) {
			// Ensure folder is added to folders with its data
			folderMap[folder.id] = { ...(folderMap[folder.id] || {}), ...folder };
			if (newFolderId && folder.id === newFolderId) {
				folderMap[folder.id].new = true;
				newFolderId = null;
			}
		}
		// Second pass: Tie child folders to their parents
		for (const folder of folderList) {
			if (folder.parent_id) {
				// Ensure the parent folder is initialized if it doesn't exist
				if (!folderMap[folder.parent_id]) {
					folderMap[folder.parent_id] = {}; // Create a placeholder if not already present
				}
				// Initialize childrenIds array if it doesn't exist and add the current folder id
				folderMap[folder.parent_id].childrenIds = folderMap[folder.parent_id].childrenIds
					? [...folderMap[folder.parent_id].childrenIds, folder.id]
					: [folder.id];
				// Recently updated folders get the front seats.
				folderMap[folder.parent_id].childrenIds.sort((a, b) => {
					return folderMap[b].updated_at - folderMap[a].updated_at;
				});
			}
		}
		// Merge shared folders into the same structure
		for (const sf of sharedFolders) {
			if (folderMap[sf.id]) {
				folderMap[sf.id].showOwnerInfo = true;
				continue;
			}
			folderMap[sf.id] = { ...sf, shared: true };
		}
		// Build parent-child relationships for shared folders
		for (const sf of sharedFolders) {
			if (folderMap[sf.id]?.shared && sf.parent_id && folderMap[sf.parent_id]) {
				folderMap[sf.parent_id].childrenIds = folderMap[sf.parent_id].childrenIds
					? [...new Set([...folderMap[sf.parent_id].childrenIds, sf.id])]
					: [sf.id];
			}
		}
		folders = folderMap;
	};
	const createFolder = async ({ name, data, meta, parent_id }) => {
		name = name?.trim();
		if (!name) {
			toast.error($i18n.t('Folder name cannot be empty.'));
			return;
		}
		// Check sibling names before adding another folder called "New folder".
		const siblings = Object.values(folders).filter((folder) => folder.parent_id === parent_id);
		if (siblings.find((folder) => folder.name.toLowerCase() === name.toLowerCase())) {
			// Same name? Issue a numbered sequel.
			let i = 1;
			while (
				siblings.find((folder) => folder.name.toLowerCase() === `${name} ${i}`.toLowerCase())
			) {
				i++;
			}
			name = `${name} ${i}`;
		}
		// Add a dummy folder to the list to show the user that the folder is being created
		const tempId = uuidv4();
		folders = {
			...folders,
			[tempId]: {
				id: tempId,
				name: name,
				parent_id: parent_id,
				created_at: Date.now(),
				updated_at: Date.now()
			}
		};
		const res = await createNewFolder(localStorage.token, {
			name,
			data,
			meta,
			parent_id
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			// newFolderId = res.id;
			await initFolders();
			showFolders = true;
		}
	};
	const initChatList = async () => {
		// Mark the chat list as loading while tags and chats refresh.
		console.log('initChatList');
		chatListReady = false;
		await Promise.all([
			(async () => {
				console.log('Init tags');
				const _tags = await getAllTags(localStorage.token);
				tags.set(_tags);
			})(),
			(async () => {
				console.log('Init chat list');
				await refreshChatRows();
			})()
		]);
	};
	const initSidebarData = async () => {
		await initChatList();
	};
	const refreshChatRows = async () => {
		const result = await refreshChatList(localStorage.token, { refreshPinned: true });
		if (result.accepted) {
			await initFolders();
			await Promise.all(Object.values(folderRegistry).map((folder) => folder?.setFolderItems?.()));
			chatListReady = true;
		}
	};
	const loadMoreChats = async () => {
		if (chatListLoading || allChatsLoaded || !$showSidebar) {
			return;
		}
		chatListLoading = true;
		await loadNextChatListPage(localStorage.token);
		chatListLoading = false;
	};
	const applyFolderUnreadCounts = (folderUnreadCounts: Record<string, number>) => {
		folders = Object.fromEntries(
			Object.entries(folders).map(([id, folder]) => [
				id,
				id in folderUnreadCounts ? { ...folder, unread_count: folderUnreadCounts[id] } : folder
			])
		);
		_folders.update((folderList) =>
			folderList.map((folder) =>
				folder.id in folderUnreadCounts
					? { ...folder, unread_count: folderUnreadCounts[folder.id] }
					: folder
			)
		);
	};
	const applyChatReadState = (data) => {
		if (data?.folder_unread_counts) {
			applyFolderUnreadCounts(data.folder_unread_counts);
		}
		if (data?.chat_id && typeof data?.last_read_at === 'number') {
			setChatReadAt(data.chat_id, data.last_read_at);
			for (const folder of Object.values(folderRegistry)) {
				folder?.setChatReadAt?.(data.chat_id, data.last_read_at);
			}
		}
	};
	const markAllChatsReadHandler = async () => {
		const res = await markChatsRead(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (!res) return;
		showChatsMenu = false;
		if (res.folder_unread_counts) {
			applyFolderUnreadCounts(res.folder_unread_counts);
		}
		setAllChatsRead();
		for (const folder of Object.values(folderRegistry)) {
			folder?.setAllChatsRead?.();
		}
	};
	const importChatHandler = async (items, pinned = false, folderId = null) => {
		if (!canImportChats) {
			toast.error($i18n.t('Access prohibited'));
			return;
		}
		await importSidebarChats(items, pinned, folderId);
		initChatList();
	};
	const inputFilesHandler = async (files) => {
		console.log(files);
		for (const file of files) {
			const reader = new FileReader();
			reader.onload = async (e) => {
				const content = e.target.result;
				try {
					const chatItems = JSON.parse(String(content));
					importChatHandler(chatItems);
				} catch {
					toast.error($i18n.t(`Invalid file format.`));
				}
			};
			reader.readAsText(file);
		}
	};
	const tagEventHandler = async (type, tagName, chatId) => {
		console.log(type, tagName, chatId);
		if (type === 'delete') {
			initChatList();
		} else if (type === 'add') {
			initChatList();
		}
	};
	let draggedOver = false;
	const onDragOver = (e) => {
		e.preventDefault();
		// Check if a file is being draggedOver.
		if (e.dataTransfer?.types?.includes('Files')) {
			draggedOver = true;
		} else {
			draggedOver = false;
		}
	};
	const onDragLeave = () => {
		draggedOver = false;
	};
	const onDrop = async (e) => {
		e.preventDefault();
		console.log(e); // Log the drop event
		// Perform file drop check and handle it accordingly
		if (e.dataTransfer?.files) {
			const inputFiles = Array.from(e.dataTransfer?.files);
			if (inputFiles && inputFiles.length > 0) {
				console.log(inputFiles); // Log the dropped files
				inputFilesHandler(inputFiles); // Handle the dropped files
			}
		}
		draggedOver = false; // Reset draggedOver status after drop
	};
	const onKeyDown = (e) => {
		if (
			e.key === 'Escape' &&
			!inboxOpened &&
			$selectedChatIds.size > 0 &&
			!showDeleteSelectedConfirm
		) {
			e.preventDefault();
			chatSelection.clear();
		}
		if (e.key === 'Shift') {
			shiftKey = true;
		}
	};
	const onKeyUp = (e) => {
		if (e.key === 'Shift') {
			shiftKey = false;
		}
	};
	const onFocus = () => {};
	const onBlur = () => {
		shiftKey = false;
		selectedChatId = null;
	};
	const closeMobileSidebar = () => {
		if ($mobile) {
			showSidebar.set(false);
		}
	};
	let viewportWidth = $state(320);
	let mobileWidth = $derived(Math.min(380, Math.max(0, viewportWidth - 40)));
	onMount(() => {
		try {
			const width = Number(localStorage.getItem('sidebarWidth'));
			if (!Number.isNaN(width) && width >= MIN_WIDTH && width <= MAX_WIDTH) {
				sidebarWidth.set(width);
			}
		} catch {}
		document.documentElement.style.setProperty('--sidebar-width', `${$sidebarWidth}px`);
		const unsubscribeWidth = sidebarWidth.subscribe((w) => {
			document.documentElement.style.setProperty('--sidebar-width', `${w}px`);
		});
		showSidebar.set(!$mobile ? localStorage.sidebar === 'true' : false);
		const unsubscribers = [
			unsubscribeWidth,
			mobile.subscribe((value) => {
				if ($showSidebar && value) {
					showSidebar.set(false);
				}
				if ($showSidebar && !value) {
					const navElement = document.getElementsByTagName('nav')[0];
					if (navElement) {
						navElement.style['-webkit-app-region'] = 'drag';
					}
				}
			}),
			showSidebar.subscribe(async (value) => {
				localStorage.sidebar = value;
				// nav element is not available on the first render
				const navElement = document.getElementsByTagName('nav')[0];
				if (navElement) {
					if ($mobile) {
						if (!value) {
							navElement.style['-webkit-app-region'] = 'drag';
						} else {
							navElement.style['-webkit-app-region'] = 'no-drag';
						}
					} else {
						navElement.style['-webkit-app-region'] = 'drag';
					}
				}
			})
		];
		window.addEventListener('keydown', onKeyDown);
		window.addEventListener('keyup', onKeyUp);
		window.addEventListener('focus', onFocus);
		window.addEventListener('blur', onBlur);
		const dropZone = document.getElementById('sidebar');
		if (dropZone) {
			dropZone.addEventListener('dragover', onDragOver);
			dropZone.addEventListener('drop', onDrop);
			dropZone.addEventListener('dragleave', onDragLeave);
		}
		const socketInstance = $socket;
		socketInstance?.on('events', chatActiveEventHandler);
		socketInstance?.on('connect', refreshChatRows);
		const unregisterFolderRefreshHandler = registerFolderRefreshHandler(async (folderId, chat) => {
			// null refreshes the folder tree; undefined refreshes all folder chat lists.
			if (folderId === null) {
				return initFolders();
			}
			if (folderId) {
				if (chat) {
					return folderRegistry[folderId]?.upsertChat?.(chat);
				}
				return folderRegistry[folderId]?.setFolderItems?.();
			}
			return Promise.all(Object.values(folderRegistry).map((folder) => folder?.setFolderItems?.()));
		});
		void tick().then(initSidebarData);
		return () => {
			unsubscribers.forEach((unsubscriber) => unsubscriber());
			window.removeEventListener('keydown', onKeyDown);
			window.removeEventListener('keyup', onKeyUp);
			window.removeEventListener('focus', onFocus);
			window.removeEventListener('blur', onBlur);
			if (dropZone) {
				dropZone.removeEventListener('dragover', onDragOver);
				dropZone.removeEventListener('drop', onDrop);
				dropZone.removeEventListener('dragleave', onDragLeave);
			}
			socketInstance?.off('events', chatActiveEventHandler);
			socketInstance?.off('connect', refreshChatRows);
			unregisterFolderRefreshHandler();
		};
	});
	// Handler for chat events (defined outside onMount for proper cleanup)
	const chatActiveEventHandler = async (event: {
		chat_id: string;
		message_id: string;
		data: {
			type: string;
			data: {
				active?: boolean;
				pending_approval?: boolean;
				folder_id?: string | null;
				last_read_at?: number;
				folder_unread_counts?: Record<string, number>;
			};
		};
	}) => {
		if (event.data?.type === 'chat:active') {
			const eventData = event.data.data ?? {};
			const active = eventData.active ?? false;
			const pendingApproval = eventData.pending_approval ?? false;
			const found = setChatActive(event.chat_id, active, pendingApproval);
			let foundInFolder = false;
			for (const folder of Object.values(folderRegistry)) {
				foundInFolder =
					folder?.setChatActive?.(event.chat_id, active, pendingApproval) || foundInFolder;
			}
			if (!foundInFolder && active && eventData.folder_id) {
				await folderRegistry[eventData.folder_id]?.setFolderItems?.();
			}
			if (!found && active) {
				await refreshChatRows();
			}
		} else if (event.data?.type === 'chat:list') {
			const eventData = event.data.data ?? {};
			const folderUnreadCounts = eventData.folder_unread_counts;
			if (folderUnreadCounts) {
				applyFolderUnreadCounts(folderUnreadCounts);
			}
			if (typeof eventData.last_read_at === 'number') {
				setChatReadAt(event.chat_id, eventData.last_read_at);
				for (const folder of Object.values(folderRegistry)) {
					folder?.setChatReadAt?.(event.chat_id, eventData.last_read_at);
				}
				return;
			}
			await refreshChatRows();
			if (eventData.folder_id) {
				await folderRegistry[eventData.folder_id]?.setFolderItems?.();
			}
		}
	};
	const newChatHandler = async () => {
		selectedChatId = null;
		selectedFolder.set(null);
		closeMobileSidebar();
		if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
			await temporaryChatEnabled.set(true);
		} else {
			await temporaryChatEnabled.set(false);
		}
	};
	const itemClickHandler = async () => {
		selectedChatId = null;
		chatId.set('');
		closeMobileSidebar();
		await tick();
	};
	const isWindows = /Windows/i.test(navigator.userAgent);
</script>

<ConfirmDialog
	bind:show={showDeleteSelectedConfirm}
	title={$i18n.t('Delete {{count}} chats?', { count: deleteSelectedIds.length })}
	confirmLabel={$i18n.t('Delete')}
	onConfirm={() => applySelectedChatAction('delete', deleteSelectedIds)}
/>
<FolderModal
	bind:show={showCreateFolderModal}
	onSubmit={async (folder) => {
		await createFolder(folder);
		showCreateFolderModal = false;
	}}
/>
<svelte:window bind:innerWidth={viewportWidth} />
{#if $config?.features?.enable_notifications}
	{#key $user?.id}<InboxHost bind:this={inboxHost} panel={inboxPanel} />{/key}
{/if}
<MobileSwipePanel
	open={$showSidebar}
	enabled={$mobile}
	blocked={!!$showTabs}
	width={$mobile ? mobileWidth : $sidebarWidth}
	onOpenChange={(open) => showSidebar.set(open)}
>
	{#snippet children({ visible, progress, panelStyle, backdropStyle })}
		<!-- svelte-ignore a11y_no_static_element_interactions -->
		{#if visible}
			<div
				class="fixed md:hidden z-40 top-0 right-0 left-0 bottom-0 bg-black w-full min-h-screen h-screen flex justify-center overflow-hidden overscroll-contain {progress >
				0.02
					? ''
					: 'pointer-events-none'}"
				style={backdropStyle}
				onmousedown={() => {
					showSidebar.set(false);
				}}
			></div>
		{/if}
		<SearchModal
			bind:show={$showSearch}
			onClose={() => {
				if ($mobile) {
					showSidebar.set(false);
				}
			}}
		/>
		<button
			id="sidebar-new-chat-button"
			aria-label={$i18n.t('New Chat')}
			class="hidden"
			onclick={() => {
				goto('/');
				newChatHandler();
			}}
		></button>
		{#if !$mobile && !$showSidebar}
			<SidebarCollapsedRail
				{inboxOpened}
				bind:openSidebarButton
				{closeSidebarButton}
				{pinnedItems}
				{isMenuItemVisible}
				{getMenuItemMeta}
				{activeMenuItemId}
				{newChatHandler}
				{itemClickHandler}
				{isWindows}
			/>
		{/if}
		<!-- {$i18n.t('New Folder')} -->
		<!-- {$i18n.t('Pinned')} -->
		{#if visible || !$mobile}
			<div
				bind:this={navElement}
				id={visible ? 'sidebar' : undefined}
				role="navigation"
				aria-label={$i18n.t('Chat history')}
				aria-hidden={!$showSidebar}
				inert={!$showSidebar}
				class="h-screen max-h-[100dvh] min-h-screen select-none {$mobile
					? visible
						? 'bg-gray-50 dark:bg-gray-950 z-50'
						: 'bg-transparent z-0 pointer-events-none'
					: `bg-gray-50 dark:bg-gray-950 z-50 ${$showSidebar ? '' : 'pointer-events-none'}`} shrink-0 text-gray-700 dark:text-gray-300 text-[0.8125rem] leading-5 fixed top-0 left-0 overflow-x-hidden
	        "
				style={$mobile
					? `${panelStyle} --sidebar-width: ${mobileWidth}px;`
					: `width: ${$showSidebar ? 'var(--sidebar-width)' : '0'}; transition: width 250ms cubic-bezier(0.22, 1, 0.36, 1);`}
				data-state={$showSidebar}
			>
				<div
					class=" my-auto flex flex-col justify-between h-screen max-h-[100dvh] w-[var(--sidebar-width)] overflow-x-hidden scrollbar-hidden z-50 border-e border-gray-50 dark:border-gray-850/30"
				>
					<div
						class="sidebar {$mobile
							? 'px-0.75 pt-1 pb-1 -mb-2'
							: 'px-1 pt-0.5 pb-0.5'} flex shrink-0 justify-between space-x-1 text-gray-600 dark:text-gray-400 sticky top-0 z-10"
					>
						<a
							class="flex items-center rounded-xl size-8.5 {$mobile
								? 'h-full'
								: 'shrink-0'} justify-center hover:bg-gray-100 dark:hover:bg-gray-900 transition no-drag-region"
							href="/"
							draggable="false"
							aria-label={$i18n.t('New Chat')}
							onclick={newChatHandler}
						>
							<img
								crossorigin="anonymous"
								src="{WEAI_BASE_URL}/static/favicon.png"
								class="sidebar-new-chat-icon size-5 rounded-full"
								alt=""
							/>
						</a>
						<a href="/" class="flex min-w-0 flex-1 px-0.5" onclick={newChatHandler}>
							<div
								id="sidebar-weai-name"
								class=" self-center truncate font-normal text-gray-700 dark:text-gray-200"
							>
								{$WEAI_NAME}
							</div>
						</a>
						<div class="flex shrink-0 items-center gap-px">
							{#if $config?.features?.enable_notifications}<InboxButton
									onClose={() => inboxHost.close()}
								/>{/if}
							<Tooltip
								content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
								placement="bottom"
							>
								<button
									bind:this={closeSidebarButton}
									class="flex size-[1.875rem] justify-center items-center rounded-lg hover:bg-gray-100 dark:hover:bg-gray-900 transition {isWindows
										? 'cursor-pointer'
										: 'cursor-[w-resize]'}"
									onclick={async () => {
										showSidebar.set(!$showSidebar);
										await tick();
										openSidebarButton?.focus();
									}}
									aria-label={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
								>
									<div class=" self-center">
										<Sidebar className="size-4" />
									</div>
								</button>
							</Tooltip>
						</div>
						<div
							class="{!inboxOpened && scrollTop > 0
								? 'visible'
								: 'invisible'} sidebar-bg-gradient-to-b bg-linear-to-b from-gray-50 dark:from-gray-950 to-transparent from-50% pointer-events-none absolute inset-0 -z-10 -mb-6"
						></div>
					</div>
					{#if $config?.features?.enable_notifications}
						{#key $user?.id}
							<InboxPanel
								bind:this={inboxPanel}
								active={inboxOpened}
								onClose={() => void inboxHost.close()}
								onSelect={(item) => inboxHost.select(item)}
							/>
						{/key}
					{/if}
					<div
						class="relative flex flex-col flex-1 overflow-y-auto scrollbar-hidden space-y-1.5 {$mobile
							? 'pt-1.5'
							: ''} pb-2.5"
						style:display={inboxOpened ? 'none' : undefined}
						onscroll={(e) => {
							if ((e.currentTarget as HTMLElement).scrollTop === 0) {
								scrollTop = 0;
							} else {
								scrollTop = (e.currentTarget as HTMLElement).scrollTop;
							}
						}}
					>
						<SidebarPinnedNav
							{shiftKey}
							bind:selectedChatId
							bind:showPinnedModels
							{pinnedItems}
							{isMenuItemVisible}
							{getMenuItemMeta}
							{activeMenuItemId}
							{newChatHandler}
							{itemClickHandler}
							{sortPinnedItems}
						/>
						<SidebarFoldersSection
							{shiftKey}
							bind:showCreateFolderModal
							bind:showFolders
							{folders}
							bind:folderRegistry
							{initFolders}
							{initChatList}
							{applyFolderUnreadCounts}
							{importChatHandler}
						/>
						<SidebarChatListSection
							{canImportChats}
							{shiftKey}
							bind:selectedChatId
							{chatListLoading}
							{chatListReady}
							{allChatsLoaded}
							bind:showChatsMenu
							{folders}
							{folderRegistry}
							{initFolders}
							{initChatList}
							{loadMoreChats}
							{applyChatReadState}
							{markAllChatsReadHandler}
							{importChatHandler}
							{tagEventHandler}
						/>
					</div>
					<div class="px-1 pt-1 pb-1.5 sticky bottom-0 z-10 -mt-2 sidebar">
						{#if !inboxOpened && $selectedChatIds.size > 0}
							<div
								class="flex items-center justify-between gap-1 px-2 py-0.5 text-[0.6875rem] text-gray-500 dark:text-gray-400"
								aria-busy={$selectionBusy}
							>
								<span role="status"
									>{$i18n.t('{{count}} selected', { count: $selectedChatIds.size })}</span
								>
								<div class="flex items-center gap-0.5">
									{#if $visibleControls['chat.archive']}
										<Tooltip content={$i18n.t('Archive')}>
											<button
												type="button"
												aria-label={$i18n.t('Archive selected chats')}
												disabled={$selectionBusy}
												class="flex size-6 items-center justify-center rounded-md hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-900 dark:hover:text-gray-100 disabled:opacity-40"
												onclick={() => applySelectedChatAction('archive', [...$selectedChatIds])}
											>
												<ArchiveBoxIcon className="size-3.5" strokeWidth="1.7" />
											</button>
										</Tooltip>
									{/if}
									{#if canDeleteChats}
										<Tooltip content={$i18n.t('Delete')}>
											<button
												type="button"
												aria-label={$i18n.t('Delete selected chats')}
												disabled={$selectionBusy}
												class="flex size-6 items-center justify-center rounded-md hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-900 dark:hover:text-gray-100 disabled:opacity-40"
												onclick={() => {
													deleteSelectedIds = [...$selectedChatIds];
													showDeleteSelectedConfirm = true;
												}}
											>
												<GarbageBinIcon className="size-3.5" strokeWidth="1.7" />
											</button>
										</Tooltip>
									{/if}
									<Tooltip content={$i18n.t('Clear selection')}>
										<button
											type="button"
											disabled={$selectionBusy}
											class="flex h-6 items-center justify-center rounded-md hover:text-gray-900 dark:hover:text-gray-100 disabled:opacity-40 text-gray-500 dark:text-gray-400 px-0"
											aria-label={$i18n.t('Clear selection')}
											onclick={chatSelection.clear}
										>
											<XMarkIcon className="size-3.5" strokeWidth="1.7" />
										</button>
									</Tooltip>
								</div>
							</div>
						{/if}
						<div
							class=" sidebar-bg-gradient-to-t bg-linear-to-t from-gray-50 dark:from-gray-950 to-transparent from-50% pointer-events-none absolute inset-0 -z-10 -mt-6"
						></div>
						<div class="flex flex-col">
							{#if $user !== undefined && $user !== null}
								<UserMenu
									role={$user?.role}
									profile={$config?.features?.enable_user_status ?? true}
									className="w-[calc(var(--sidebar-width)-1rem)]"
								>
									<button
										type="button"
										class=" flex items-center rounded-xl py-1.5 px-1.5 w-full hover:bg-gray-100 dark:hover:bg-gray-900 transition"
									>
										<div class=" self-center mr-3 relative flex-shrink-0">
											<img
												src={`${WEAI_API_BASE_URL}/users/${$user?.id}/profile/image`}
												class="size-5.5 object-cover rounded-full"
												alt={$i18n.t('Open User Profile Menu')}
												aria-label={$i18n.t('Open User Profile Menu')}
											/>
											{#if $config?.features?.enable_user_status}
												<div class="absolute -bottom-0.5 -right-0.5">
													<span class="relative flex size-2.5">
														<span
															class="relative inline-flex size-2.5 rounded-full {true
																? 'bg-green-500'
																: 'bg-gray-300 dark:bg-gray-700'} border-2 border-white dark:border-gray-900"
														></span>
													</span>
												</div>
											{/if}
										</div>
										<div class=" self-center font-normal truncate">{$user?.name}</div>
									</button>
								</UserMenu>
							{/if}
						</div>
					</div>
				</div>
			</div>
			{#if !$mobile && visible}
				<SidebarResizeHandle />
			{/if}
		{/if}
	{/snippet}
</MobileSwipePanel>

<style>
	@media (max-width: 767px) {
		#sidebar {
			will-change: transform;
			touch-action: pan-y;
		}
	}
</style>
