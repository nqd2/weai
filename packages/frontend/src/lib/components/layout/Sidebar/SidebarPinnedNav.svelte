<script lang="ts">
	import { settings, showSearch, visiblePinnedModels } from '$lib/stores';
	import SidebarSection from './Section.svelte';
	import PinnedModelList from './PinnedModelList.svelte';
	import EditPencilIcon from './icons/EditPencil.svelte';
	import SearchIcon from './icons/Search.svelte';
	import WorkspaceIcon from './icons/Workspace.svelte';
	import HotkeyHint from '../../common/HotkeyHint.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		shiftKey,
		selectedChatId = $bindable(),
		showPinnedModels = $bindable(),
		pinnedItems,
		isMenuItemVisible,
		getMenuItemMeta,
		activeMenuItemId,
		newChatHandler,
		itemClickHandler,
		sortPinnedItems
	}: {
		shiftKey: any;
		selectedChatId: any;
		showPinnedModels: any;
		pinnedItems: any;
		isMenuItemVisible: any;
		getMenuItemMeta: any;
		activeMenuItemId: any;
		newChatHandler: any;
		itemClickHandler: any;
		sortPinnedItems: any;
	} = $props();
</script>

<div class="pb-1">
	<div class="px-1 flex justify-center text-gray-700 dark:text-gray-300">
		<a
			id="sidebar-new-chat-button"
			class="group grow flex items-center space-x-2 rounded-xl px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-900 transition outline-none"
			href="/"
			draggable="false"
			onclick={newChatHandler}
			aria-label={$i18n.t('New Chat')}
		>
			<div class="self-center flex size-4 shrink-0 items-center justify-center">
				<EditPencilIcon className="size-4" strokeWidth="1.5" />
			</div>
			<div class="flex flex-1 self-center translate-y-[0.5px]">
				<div class=" self-center text-[0.8125rem] leading-5">{$i18n.t('New Chat')}</div>
			</div>
			<HotkeyHint name="newChat" className=" hover-reveal " />
		</a>
	</div>
	<div class="px-1 flex justify-center text-gray-700 dark:text-gray-300">
		<button
			id="sidebar-search-button"
			class="group grow flex items-center space-x-2 rounded-xl px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-900 transition outline-none"
			onclick={() => {
				showSearch.set(true);
			}}
			draggable="false"
			aria-label={$i18n.t('Search')}
		>
			<div class="self-center flex size-4 shrink-0 items-center justify-center">
				<SearchIcon strokeWidth="1.5" className="size-4" />
			</div>
			<div class="flex flex-1 self-center translate-y-[0.5px]">
				<div class=" self-center text-[0.8125rem] leading-5">{$i18n.t('Search')}</div>
			</div>
			<HotkeyHint name="search" className=" hover-reveal " />
		</button>
	</div>
	<div id="pinned-menu-items-list" use:sortPinnedItems>
		{#each pinnedItems as itemId (itemId)}
			{@const meta = getMenuItemMeta(itemId)}
			{#if meta && isMenuItemVisible(itemId)}
				<div class="px-1 flex justify-center text-gray-700 dark:text-gray-300" data-id={itemId}>
					<a
						id="sidebar-{itemId}-button"
						class="grow flex items-center space-x-2 rounded-xl px-2 py-1.5 transition {itemId ===
						activeMenuItemId
							? ($settings?.highContrastMode ?? false)
								? 'bg-black/[0.035] dark:bg-white/[0.06]'
								: 'bg-black/[0.035] dark:bg-white/[0.045]'
							: 'hover:bg-gray-100 dark:hover:bg-gray-900'}"
						href={meta.href}
						onclick={itemClickHandler}
						draggable="false"
						aria-label={$i18n.t(meta.label)}
					>
						<div class="self-center flex size-4 shrink-0 items-center justify-center">
							{#if itemId === 'workspace'}
								<WorkspaceIcon className="size-4" strokeWidth="1.5" />
							{/if}
						</div>
						<div class="flex self-center translate-y-[0.5px]">
							<div class=" self-center text-[0.8125rem] leading-5">
								{$i18n.t(meta.label)}
							</div>
						</div>
					</a>
				</div>
			{/if}
		{/each}
	</div>
</div>
{#if $visiblePinnedModels.length > 0}
	<SidebarSection
		id="sidebar-models"
		bind:open={showPinnedModels}
		name={$i18n.t('Models')}
		dragAndDrop={false}
	>
		<PinnedModelList bind:selectedChatId {shiftKey} />
	</SidebarSection>
{/if}
