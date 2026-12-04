<script lang="ts">
	import { goto } from '$app/navigation';
	import { user, settings, showSidebar, showSearch, config } from '$lib/stores';
	import { tick } from 'svelte';
	import { WEAI_API_BASE_URL, WEAI_BASE_URL } from '$lib/constants';
	import InboxBadge from '../InboxBadge.svelte';
	import { inboxCount } from '$lib/stores/inbox';
	import UserMenu from './UserMenu.svelte';
	import Tooltip from '../../common/Tooltip.svelte';
	import EditPencilIcon from './icons/EditPencil.svelte';
	import SearchIcon from './icons/Search.svelte';
	import Sidebar from '../../icons/Sidebar.svelte';
	import WorkspaceIcon from './icons/Workspace.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		inboxOpened,
		openSidebarButton = $bindable(),
		closeSidebarButton,
		pinnedItems,
		isMenuItemVisible,
		getMenuItemMeta,
		activeMenuItemId,
		newChatHandler,
		itemClickHandler,
		isWindows
	}: {
		inboxOpened: any;
		openSidebarButton: any;
		closeSidebarButton: any;
		pinnedItems: any;
		isMenuItemVisible: any;
		getMenuItemMeta: any;
		activeMenuItemId: any;
		newChatHandler: any;
		itemClickHandler: any;
		isWindows: any;
	} = $props();
</script>

<div
	class="w-[calc(42px*var(--app-text-scale,1))] shrink-0 pt-0.5 pb-1 px-1 flex flex-col justify-between text-gray-700 dark:text-gray-300 hover:bg-gray-50/30 dark:hover:bg-gray-800/30 h-full z-10 transition-all border-e-[0.5px] border-gray-50 dark:border-gray-850/30"
	id="sidebar"
	role="navigation"
	aria-label={$i18n.t(inboxOpened ? 'Notifications' : 'Chat history')}
>
	<div
		class="flex flex-col flex-1 {isWindows ? 'cursor-pointer' : 'cursor-[e-resize]'}"
		role="presentation"
		onclick={async () => {
			showSidebar.set(!$showSidebar);
			await tick();
			closeSidebarButton?.focus();
		}}
	>
		<div class="pb-0.5">
			<Tooltip
				content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
				placement="right"
			>
				<button
					bind:this={openSidebarButton}
					id="sidebar-open-button"
					class="flex size-8.5 shrink-0 items-center justify-center transition group {isWindows
						? 'cursor-pointer'
						: 'cursor-[e-resize]'}"
					aria-label={`${$i18n.t('Open Sidebar')}${$config?.features?.enable_notifications && $inboxCount ? ` · ${$i18n.t('Notifications')} (${$inboxCount})` : ''}`}
				>
					<div
						class="self-center relative flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
					>
						<img
							src="{WEAI_BASE_URL}/static/favicon.png"
							class="sidebar-new-chat-icon size-5 rounded-full group-hover:hidden"
							alt=""
						/>
						<Sidebar className="size-4 hidden group-hover:flex" />
						<InboxBadge className="-top-0.5 -translate-x-0.5 text-[0.5625rem]" />
					</div>
				</button>
			</Tooltip>
		</div>
		<div class="-gap-0.5">
			<div class="">
				<Tooltip content={$i18n.t('New Chat')} placement="right">
					<a
						class=" cursor-pointer flex size-8 items-center justify-center transition group"
						href="/"
						draggable="false"
						onclick={async (e) => {
							e.stopImmediatePropagation();
							e.preventDefault();
							goto('/');
							newChatHandler();
						}}
						aria-label={$i18n.t('New Chat')}
					>
						<div
							class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
						>
							<EditPencilIcon className="size-4" strokeWidth="1.5" />
						</div>
					</a>
				</Tooltip>
			</div>
			<div>
				<Tooltip content={$i18n.t('Search')} placement="right">
					<button
						class=" cursor-pointer flex size-8 items-center justify-center transition group"
						onclick={(e) => {
							e.stopImmediatePropagation();
							e.preventDefault();
							showSearch.set(true);
						}}
						draggable="false"
						aria-label={$i18n.t('Search')}
					>
						<div
							class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
						>
							<SearchIcon className="size-4" strokeWidth="1.5" />
						</div>
					</button>
				</Tooltip>
			</div>
			{#each pinnedItems as itemId (itemId)}
				{@const meta = getMenuItemMeta(itemId)}
				{#if meta && isMenuItemVisible(itemId)}
					<div class="">
						<Tooltip content={$i18n.t(meta.label)} placement="right">
							<a
								class=" cursor-pointer flex size-8 items-center justify-center transition group"
								href={meta.href}
								onclick={async (e) => {
									e.stopImmediatePropagation();
									e.preventDefault();
									goto(meta.href);
									itemClickHandler();
								}}
								draggable="false"
								aria-label={$i18n.t(meta.label)}
							>
								<div
									class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition {itemId ===
									activeMenuItemId
										? ($settings?.highContrastMode ?? false)
											? 'bg-black/[0.035] dark:bg-white/[0.06]'
											: 'bg-black/[0.035] dark:bg-white/[0.045]'
										: 'group-hover:bg-gray-100 dark:group-hover:bg-gray-900'}"
								>
									{#if itemId === 'workspace'}
										<WorkspaceIcon className="size-4" strokeWidth="1.5" />
									{/if}
								</div>
							</a>
						</Tooltip>
					</div>
				{/if}
			{/each}
		</div>
	</div>
	<div>
		<div>
			<div class=" flex justify-center items-center">
				{#if $user !== undefined && $user !== null}
					<UserMenu role={$user?.role} profile={$config?.features?.enable_user_status ?? true}>
						<button
							type="button"
							class=" cursor-pointer flex size-8.5 items-center justify-center transition group"
							aria-label={$i18n.t('User menu')}
						>
							<div
								class="self-center relative flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
							>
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
						</button>
					</UserMenu>
				{/if}
			</div>
		</div>
	</div>
</div>
