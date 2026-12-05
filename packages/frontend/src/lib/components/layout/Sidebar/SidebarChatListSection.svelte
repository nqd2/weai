<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { chats, pinnedChats, selectedFolder } from '$lib/stores';
	import {
		toggleChatPinnedStatusById,
		getChatById,
		updateChatFolderIdById,
		importChats
	} from '$lib/apis/chats/crud';
	import { updateFolderParentIdById } from '$lib/apis/folders';
	import ChatItem from './ChatItem.svelte';
	import Spinner from '../../common/Spinner.svelte';
	import Loader from '../../common/Loader.svelte';
	import Folder from '../../common/Folder.svelte';
	import SidebarSectionWithSlots from './Section.svelte';
	import Tooltip from '../../common/Tooltip.svelte';
	import DropdownWithSlots from '../../common/Dropdown.svelte';
	import DropdownMenu from '../../common/DropdownMenu.svelte';
	import CheckIcon from '../../icons/Check.svelte';
	import MoreHorizontalIcon from './icons/MoreHorizontal.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		canImportChats,
		shiftKey,
		selectedChatId = $bindable(),
		chatListLoading,
		chatListReady,
		allChatsLoaded,
		showChatsMenu = $bindable(),
		folders,
		folderRegistry,
		initFolders,
		initChatList,
		loadMoreChats,
		applyChatReadState,
		markAllChatsReadHandler,
		importChatHandler,
		tagEventHandler
	}: {
		canImportChats: any;
		shiftKey: any;
		selectedChatId: any;
		chatListLoading: any;
		chatListReady: any;
		allChatsLoaded: any;
		showChatsMenu: any;
		folders: any;
		folderRegistry: any;
		initFolders: any;
		initChatList: any;
		loadMoreChats: any;
		applyChatReadState: any;
		markAllChatsReadHandler: any;
		importChatHandler: any;
		tagEventHandler: any;
	} = $props();
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	const SidebarSection = SidebarSectionWithSlots as unknown as NamedSlotComponent<
		typeof SidebarSectionWithSlots,
		'action'
	>;
	const Dropdown = DropdownWithSlots as unknown as NamedSlotComponent<
		typeof DropdownWithSlots,
		'content'
	>;
</script>

<SidebarSection
	id="sidebar-chats"
	name={$i18n.t('Chats')}
	onChange={async (e) => {
		selectedFolder.set(null);
	}}
	onImport={(e) => {
		importChatHandler(e.detail);
	}}
	onItemDrop={async (e) => {
		const { type, id, item } = e.detail;
		if (type === 'chat') {
			let chat = await getChatById(localStorage.token, id).catch((error) => {
				return null;
			});
			if (!chat && item) {
				if (!canImportChats) {
					toast.error($i18n.t('Access prohibited'));
					return;
				}
				chat = await importChats(localStorage.token, [
					{
						chat: item.chat,
						meta: item?.meta ?? {},
						pinned: false,
						folder_id: null,
						created_at: item?.created_at ?? null,
						updated_at: item?.updated_at ?? null
					}
				]);
			}
			if (chat) {
				console.log(chat);
				if (!chat.folder_id && !chat.pinned) {
					return;
				}
				if (chat.folder_id) {
					const res = await updateChatFolderIdById(localStorage.token, chat.id, null).catch(
						(error) => {
							toast.error(`${error}`);
							return null;
						}
					);
					folderRegistry[chat.folder_id]?.setFolderItems();
					if (res) {
						chat = res;
					}
				}
				if (chat.pinned) {
					const res = await toggleChatPinnedStatusById(localStorage.token, chat.id);
				}
				initChatList();
			}
		} else if (type === 'folder') {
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
	{#snippet action()}
		<Dropdown bind:show={showChatsMenu} align="end">
			<Tooltip content={$i18n.t('More')}>
				<button
					type="button"
					class="flex items-center justify-center w-7 h-7 rounded-lg text-gray-300 hover:text-gray-500 dark:text-gray-600 dark:hover:text-gray-400 transition-colors duration-100"
					aria-label={$i18n.t('More')}
				>
					<MoreHorizontalIcon className="size-3.5" strokeWidth="2" />
				</button>
			</Tooltip>
			{#snippet content()}
				<div>
					<DropdownMenu className="min-w-[10.625rem]">
						<button
							class="flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] select-none cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900"
							onclick={markAllChatsReadHandler}
						>
							<CheckIcon className="size-3.5" />
							<div class="flex items-center">{$i18n.t('Mark all as read')}</div>
						</button>
					</DropdownMenu>
				</div>
			{/snippet}
		</Dropdown>
	{/snippet}
	{#if $pinnedChats.length > 0}
		<div class="mb-1">
			<div class="flex flex-col space-y-1 rounded-xl">
				<Folder
					id="sidebar-pinned-chats"
					buttonClassName=" text-gray-500"
					onImport={(e) => {
						importChatHandler(e.detail, true);
					}}
					onItemDrop={async (e) => {
						const { type, id, item } = e.detail;
						if (type === 'chat') {
							let chat = await getChatById(localStorage.token, id).catch((error) => {
								return null;
							});
							if (!chat && item) {
								if (!canImportChats) {
									toast.error($i18n.t('Access prohibited'));
									return;
								}
								chat = await importChats(localStorage.token, [
									{
										chat: item.chat,
										meta: item?.meta ?? {},
										pinned: false,
										folder_id: null,
										created_at: item?.created_at ?? null,
										updated_at: item?.updated_at ?? null
									}
								]);
							}
							if (chat) {
								console.log(chat);
								if (chat.folder_id) {
									const res = await updateChatFolderIdById(localStorage.token, chat.id, null).catch(
										(error) => {
											toast.error(`${error}`);
											return null;
										}
									);
									if (res) {
										chat = res;
									}
								}
								if (!chat.pinned) {
									const res = await toggleChatPinnedStatusById(localStorage.token, chat.id);
								}
								initChatList();
							}
						}
					}}
					name={$i18n.t('Pinned')}
				>
					<div
						class="ml-3 pl-1 mt-[0.0625rem] flex flex-col overflow-y-auto scrollbar-hidden border-s border-gray-100 dark:border-gray-900 text-gray-700 dark:text-gray-300"
						role="list"
					>
						{#each $pinnedChats as chat, idx (`pinned-chat-${chat?.id ?? idx}`)}
							<div role="listitem">
								<ChatItem
									className=""
									id={chat.id}
									title={chat.title}
									createdAt={typeof chat.created_at === 'number' ? chat.created_at : null}
									updatedAt={typeof chat.updated_at === 'number' ? chat.updated_at : null}
									lastReadAt={typeof chat.last_read_at === 'number' ? chat.last_read_at : null}
									active={Boolean(chat.active)}
									pendingApproval={chat.pending_approval ?? false}
									{shiftKey}
									selected={selectedChatId === chat.id}
									onSelect={() => {
										selectedChatId = chat.id;
									}}
									onUnselect={() => {
										selectedChatId = null;
									}}
									onChange={async () => {
										initChatList();
									}}
									onReadStateChange={applyChatReadState}
									onTag={(e) => {
										const { type, name } = e.detail;
										tagEventHandler(type, name, chat.id);
									}}
								/>
							</div>
						{/each}
					</div>
				</Folder>
			</div>
		</div>
	{/if}
	<div class=" flex-1 flex flex-col overflow-y-auto scrollbar-hidden">
		<div class="pt-1.5">
			{#if $chats}
				<div role="list">
					{#each $chats as chat, idx (`chat-${chat?.id ?? idx}`)}
						<div role="listitem">
							{#if idx === 0 || (idx > 0 && chat.time_range !== $chats[idx - 1].time_range)}
								<h3
									class="w-full pl-2.5 text-xs text-gray-500 dark:text-gray-500 font-normal {idx ===
									0
										? ''
										: 'pt-4'} pb-1"
								>
									{$i18n.t(chat.time_range)}
									<!-- localisation keys for time_range to be recognized from the i18next parser (so they don't get automatically removed):
		{$i18n.t('Today')}
		{$i18n.t('Yesterday')}
		{$i18n.t('Previous 7 days')}
		{$i18n.t('Previous 30 days')}
		{$i18n.t('January')}
		{$i18n.t('February')}
		{$i18n.t('March')}
		{$i18n.t('April')}
		{$i18n.t('May')}
		{$i18n.t('June')}
		{$i18n.t('July')}
		{$i18n.t('August')}
		{$i18n.t('September')}
		{$i18n.t('October')}
		{$i18n.t('November')}
		{$i18n.t('December')}
		-->
								</h3>
							{/if}
							<ChatItem
								className=""
								id={chat.id}
								title={chat.title}
								createdAt={typeof chat.created_at === 'number' ? chat.created_at : null}
								updatedAt={typeof chat.updated_at === 'number' ? chat.updated_at : null}
								lastReadAt={typeof chat.last_read_at === 'number' ? chat.last_read_at : null}
								active={Boolean(chat.active)}
								pendingApproval={chat.pending_approval ?? false}
								{shiftKey}
								selected={selectedChatId === chat.id}
								onSelect={() => {
									selectedChatId = chat.id;
								}}
								onUnselect={() => {
									selectedChatId = null;
								}}
								onChange={async () => {
									initChatList();
								}}
								onReadStateChange={applyChatReadState}
								onTag={(e) => {
									const { type, name } = e.detail;
									tagEventHandler(type, name, chat.id);
								}}
							/>
						</div>
					{/each}
				</div>
				{#if chatListReady && !allChatsLoaded}
					<Loader
						onVisible={(e) => {
							if (!chatListLoading) {
								loadMoreChats();
							}
						}}
					>
						<div class="w-full flex justify-center py-1 text-xs animate-pulse items-center gap-2">
							<Spinner className=" size-4" />
							<div class=" ">{$i18n.t('Loading...')}</div>
						</div>
					</Loader>
				{/if}
			{:else}
				<div class="w-full flex justify-center py-1 text-xs animate-pulse items-center gap-2">
					<Spinner className=" size-4" />
					<div class=" ">{$i18n.t('Loading...')}</div>
				</div>
			{/if}
		</div>
	</div>
</SidebarSection>
