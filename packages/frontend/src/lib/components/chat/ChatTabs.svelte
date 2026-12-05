<script lang="ts">
	import { onMount, onDestroy, tick, getContext } from 'svelte';
	import Sortable from 'sortablejs';
	import { beforeNavigate, goto } from '$app/navigation';
	import {
		artifactContents,
		config,
		embed,
		showTabs,
		sideChatRequest,
		showOverview,
		showSidebar,
		mobile,
		showArtifacts,
		showEmbeds,
		user,
		visibleControls
	} from '$lib/stores';

	import {
		emptyTabs,
		openTab,
		activateTab,
		removeTab,
		moveTab,
		mainChatTabId,
		setFullWidthTabs,
		type PanelTab
	} from './ChatTabs/tabs';
	import Dropdown from '../common/Dropdown.svelte';
	import DropdownMenu from '../common/DropdownMenu.svelte';
	import Icon from './FileNav/Icon.svelte';
	import Drawer from '../common/Drawer.svelte';
	import MobileSwipePanel from '../common/MobileSwipePanel.svelte';
	import ResizableSidePanel from '../common/ResizableSidePanel.svelte';
	import Artifacts from './Artifacts.svelte';
	import Embeds from './ChatTabs/Embeds.svelte';
	import SideChat from './ChatTabs/SideChat.svelte';
	import PyodideFileNav from './PyodideFileNav.svelte';
	import Overview from './Overview.svelte';
	import A2UISurface from './A2UI/A2UISurface.svelte';
	import { expandedA2UISurface } from './A2UI/surfaceStore';
	import Modal from '../common/Modal.svelte';
	import XMark from '../icons/XMark.svelte';

	const i18n = getContext<any>('i18n');

	export let history;

	export let chatId: string | null = null;
	export let chatUser = null;

	export let showMessage: Function;
	export let modelId;
	export let systemPrompt = '';
	export let canSideChat = false;

	export let codeInterpreterEnabled = false;
	export let fullWidth = false;
	export let mainChatActive = false;
	export let title = '';
	export let tabTitleEditor: import('svelte').Snippet | undefined = undefined;
	export let tabActions: import('svelte').Snippet | undefined = undefined;
	let expanded = false;
	$: fullWidth = expanded && largeScreen && !!$showTabs;
	$: mainChatActive = fullWidth && tabs.activeId === mainChatTabId;
	$: if (fullWidth !== tabs.tabs.some((tab) => tab.id === mainChatTabId)) {
		tabs = setFullWidthTabs(tabs, fullWidth, title);
		if (fullWidth) void tick().then(() => document.getElementById(domId(mainChatTabId))?.focus());
	}
	const toggleLayout = async () => {
		if (panelTarget) releasePanel(panelTarget);
		expanded = !expanded;
		localStorage.setItem('chatTabsLayout', expanded ? 'full' : 'side');
		await tick();
		if (!fullWidth) document.getElementById('chat-tabs-layout-toggle')?.focus();
	};

	let largeScreen = false;
	let dragged = false;
	let mounted = false;
	let controlsWidth = 300;
	let viewportWidth = 0;

	let tabs = emptyTabs();
	let sideChatNumber = 0;
	let panelTarget: HTMLElement | null = null;
	let tabsChatId = chatId;
	let hasOpenedTabs = false;
	let closing = new Set<string>();
	let releasePanel: (target: HTMLElement) => void = () => {};
	const preservePanel = (target: HTMLElement) => ({ destroy: () => releasePanel(target) });

	// Move a single mounted panel between desktop, mobile, and its hidden parking spot.
	const placePanel = (node: HTMLElement, target: HTMLElement | null) => {
		const home = node.parentElement!;
		const move = (destination: HTMLElement | null) => {
			const parent = (destination ?? home) as HTMLElement & {
				moveBefore?: (node: Node, before: Node | null) => void;
			};
			if (node.parentElement === parent) return;
			if (parent.moveBefore && node.isConnected && parent.isConnected)
				parent.moveBefore(node, null);
			else parent.appendChild(node);
		};
		releasePanel = (target) => {
			if (node.parentElement === target) move(null);
		};
		const update = (destination: HTMLElement | null) => {
			if (!destination) {
				move(null);
				return;
			}
			// Wait until the drawer has attached its destination to the document.
			void tick().then(() => {
				if ($showTabs && panelTarget === destination && destination.isConnected) move(destination);
			});
		};
		update(target);
		return { update, destroy: () => node.remove() };
	};
	const tabIcon = (kind: PanelTab['kind']) =>
		({
			chat: 'chat-lines',
			files: 'folder',
			artifacts: 'code',
			preview: 'browser',
			side: 'chat-lines',
			a2ui: 'grid'
		})[kind];
	const domId = (id: string) => `chat-panel-${encodeURIComponent(id)}`;
	$: activeTabId = tabs.activeId;
	$: activeTab = tabs.tabs.find((tab) => tab.id === tabs.activeId);
	$: if (activeTabId && panelTarget) {
		const id = activeTabId;
		void tick().then(() =>
			document
				.getElementById(domId(id))
				?.parentElement?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
		);
	}

	const selectTab = (id: string) => {
		tabs = activateTab(tabs, id);
		showTabs.set(true);
	};
	const openPanel = (tab: PanelTab) => {
		hasOpenedTabs = true;
		tabs = openTab(tabs, tab);
		showTabs.set(true);
	};
	const openFiles = () => {
		if (!showFilesTab) return;
		openPanel({
			id: 'files',
			kind: 'files',
			label: $i18n.t('Files')
		});
	};
	const openFeature = (kind: 'artifacts' | 'preview' | 'side' | 'a2ui') => {
		if (!availableViews.some((view) => view.kind === kind && view.available)) return;
		const view = availableViews.find((view) => view.kind === kind)!;
		if (kind === 'side') {
			const pending = $sideChatRequest;
			const initialPrompt = pending?.parentId === chatId ? pending.prompt : '';
			if (pending?.parentId === chatId) sideChatRequest.set(null);
			openPanel({
				id: crypto.randomUUID(),
				kind,
				label: `${view.label} ${++sideChatNumber}`,
				initialPrompt
			});
			return;
		}
		const existing = tabs.tabs.find((tab) => tab.kind === kind);
		if (existing) {
			if (kind === 'a2ui' && existing.label !== view.label) {
				tabs = {
					...tabs,
					tabs: tabs.tabs.map((tab) =>
						tab.id === existing.id ? { ...tab, label: view.label } : tab
					)
				};
			}
			selectTab(existing.id);
			return;
		}
		openPanel({ id: kind, kind, label: view.label });
	};
	const closeTab = async (id: string) => {
		if (id === mainChatTabId) return;
		if (closing.has(id)) return;
		closing.add(id);
		try {
			const tab = tabs.tabs.find((item) => item.id === id);
			if (!tab) return;
			if (tab.kind === 'artifacts') showArtifacts.set(false);
			if (tab.kind === 'preview') showEmbeds.set(false);
			if (
				tab.kind === 'a2ui' &&
				$expandedA2UISurface &&
				($expandedA2UISurface.chatId ?? '') === (chatId ?? '')
			) {
				expandedA2UISurface.set(null);
			}
			tabs = removeTab(tabs, id);
			if (!tabs.tabs.length) showTabs.set(false);
			await tick();
			document.getElementById(domId(tabs.activeId))?.focus();
		} finally {
			closing.delete(id);
		}
	};
	const sortableTabs = (node: HTMLElement) => {
		let nextSibling: ChildNode | null = null;
		const sortable = new Sortable(node, {
			animation: 150,
			direction: 'horizontal',
			draggable: '[data-panel-tab]',
			handle: '[role="tab"]',
			delay: 200,
			delayOnTouchOnly: true,
			touchStartThreshold: 5,
			ghostClass: 'opacity-40',
			setData: (transfer: DataTransfer, item: HTMLElement) =>
				transfer.setData('application/x-chat-panel-tab', item.dataset.panelTab ?? ''),
			onStart: ({ item }: { item: HTMLElement }) => {
				nextSibling = item.nextSibling;
				dragged = true;
			},
			onEnd: ({
				item,
				from,
				newDraggableIndex
			}: {
				item: HTMLElement;
				from: HTMLElement;
				newDraggableIndex?: number;
			}) => {
				// Restore the DOM before Svelte reconciles its keyed tabs.
				from.insertBefore(item, nextSibling?.parentNode === from ? nextSibling : null);
				if (newDraggableIndex != null)
					tabs = moveTab(tabs, item.dataset.panelTab!, newDraggableIndex + (fullWidth ? 1 : 0));
				dragged = false;
			}
		});
		return { destroy: () => sortable.destroy() };
	};
	const navigateTabs = (event: KeyboardEvent) => {
		if (!(event.target instanceof HTMLElement) || event.target.getAttribute('role') !== 'tab')
			return;
		const index = tabs.tabs.findIndex((tab) => tab.id === tabs.activeId);
		if (event.altKey && event.shiftKey && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
			event.preventDefault();
			tabs = moveTab(tabs, tabs.activeId, index + (event.key === 'ArrowLeft' ? -1 : 1));
			return;
		}
		let next = index;
		if (event.key === 'ArrowRight') next = (index + 1) % tabs.tabs.length;
		else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.tabs.length) % tabs.tabs.length;
		else if (event.key === 'Home') next = 0;
		else if (event.key === 'End') next = tabs.tabs.length - 1;
		else return;
		event.preventDefault();
		selectTab(tabs.tabs[next].id);
		document.getElementById(domId(tabs.tabs[next].id))?.focus();
	};

	$: hasMessages = history?.messages && Object.keys(history.messages).length > 0;

	$: showFilesTab = codeInterpreterEnabled && $config?.code?.interpreter_engine !== 'jupyter';
	$: if (!hasMessages) showOverview.set(false);
	$: showArtifactsTab = ($artifactContents ?? []).length > 0 && $visibleControls['chat.artifacts'];
	$: showPreviewTab = !!$embed && $embed.chatId === chatId;
	$: showA2UITab =
		!!$expandedA2UISurface && ($expandedA2UISurface.chatId ?? '') === (chatId ?? '');
	$: availableViews = [
		{ kind: 'files', label: $i18n.t('Files'), available: showFilesTab },
		{
			kind: 'side',
			label: $i18n.t('Side chat'),
			available: canSideChat && !!chatId && hasMessages
		},
		{ kind: 'artifacts', label: $i18n.t('Artifacts'), available: showArtifactsTab },
		{ kind: 'preview', label: $i18n.t('Preview'), available: showPreviewTab },
		{
			kind: 'a2ui',
			label: $expandedA2UISurface?.title || $i18n.t('Interactive View'),
			available: showA2UITab
		}
	];

	$: showFilesMenuItem = showFilesTab && !tabs.tabs.some((tab) => tab.id === 'files');
	$: newTabViews = availableViews.filter((view) => view.kind !== 'files' && view.available);
	$: canOpenNewTab = showFilesMenuItem || newTabViews.length > 0;

	const pruneTabs = () => {
		const hadTabs = tabs.tabs.length > 0;
		for (const tab of tabs.tabs) {
			if (tab.kind === 'chat') continue;
			const available = availableViews.some((view) => view.kind === tab.kind && view.available);
			if (!available) {
				tabs = removeTab(tabs, tab.id);
			}
		}
		if (hadTabs && !tabs.tabs.length) showTabs.set(false);
	};
	$: {
		availableViews;
		pruneTabs();
	}

	$: if (chatId !== tabsChatId) {
		if (tabsChatId || !chatId) {
			tabs = setFullWidthTabs(emptyTabs(), fullWidth, title);
			sideChatNumber = 0;
			hasOpenedTabs = false;
			if (!chatId && !showFilesTab) {
				showTabs.set(false);
			}
		}
		tabsChatId = chatId;
	}
	$: if ($showTabs === true && !tabs.tabs.length && !canOpenNewTab && !fullWidth) {
		showTabs.set(false);
	}
	$: if ($showTabs === true && !tabs.tabs.length) {
		const options = availableViews
			.filter((view) => view.available)
			.map((view) => () => {
				if (view.kind === 'files') openFiles();
				else openFeature(view.kind as 'artifacts' | 'preview' | 'side' | 'a2ui');
			});
		if (!hasOpenedTabs && showFilesTab) openFiles();
		else if (options.length === 1) options[0]();
		hasOpenedTabs = true;
	}
	$: if (
		!(
			$user?.role === 'admin' ||
			($user?.role === 'user' &&
				($user.permissions?.chat?.temporary ?? true) &&
				($user.permissions?.chat?.side_chat ?? false))
		) &&
		$sideChatRequest?.parentId === chatId
	)
		sideChatRequest.set(null);
	$: if ($showTabs === 'files' && showFilesTab) openFiles();
	$: if ($showTabs === 'side' && chatId && hasMessages) {
		if (canSideChat) openFeature('side');
		else sideChatRequest.set(null);
		showTabs.set(tabs.tabs.length > 0);
	}
	$: if ($showArtifacts && showArtifactsTab) {
		openFeature('artifacts');
		showArtifacts.set(false);
	}
	$: if ($showEmbeds && showPreviewTab) {
		openFeature('preview');
		showEmbeds.set(false);
	}
	let lastExpandedA2UI: typeof $expandedA2UISurface = null;
	$: if (showA2UITab && $expandedA2UISurface && $expandedA2UISurface !== lastExpandedA2UI) {
		lastExpandedA2UI = $expandedA2UISurface;
		openFeature('a2ui');
	} else if (!$expandedA2UISurface) {
		lastExpandedA2UI = null;
	}

	onDestroy(() => {
		showOverview.set(false);
	});

	const handleMediaQuery = (event: MediaQueryList | MediaQueryListEvent) => {
		if (panelTarget && largeScreen !== event.matches) releasePanel(panelTarget);
		largeScreen = event.matches;
	};

	const onPointerDown = (event: PointerEvent) => {
		if (event.target instanceof Element && event.target.closest('#controls-resizer'))
			dragged = true;
	};
	const onPointerUp = () => {
		dragged = false;
	};

	onMount(() => {
		const unsubscribeVisibility = showTabs.subscribe((visible) => {
			if (!visible && panelTarget) releasePanel(panelTarget);
		});
		const mediaQuery = window.matchMedia('(min-width: 768px)');
		mediaQuery.addEventListener('change', handleMediaQuery);
		handleMediaQuery(mediaQuery);
		expanded = localStorage.getItem('chatTabsLayout') === 'full';
		if (expanded && largeScreen && !$showTabs && chatId && hasMessages) showTabs.set(true);

		let isDestroyed = false;

		const init = async () => {
			await tick();

			if (isDestroyed) return;

			setTimeout(() => {
				mounted = true;
			}, 0);
		};
		init();

		document.addEventListener('pointerdown', onPointerDown);
		document.addEventListener('pointerup', onPointerUp);
		document.addEventListener('pointercancel', onPointerUp);

		return () => {
			unsubscribeVisibility();
			isDestroyed = true;
			mounted = false;
			if (!largeScreen) {
				showTabs.set(false);
			}
			mediaQuery.removeEventListener('change', handleMediaQuery);
			document.removeEventListener('pointerdown', onPointerDown);
			document.removeEventListener('pointerup', onPointerUp);
			document.removeEventListener('pointercancel', onPointerUp);
		};
	});
</script>

<svelte:window bind:innerWidth={viewportWidth} />

<Modal
	bind:show={$showOverview}
	size="full"
	ariaLabel={$i18n.t('Overview')}
	containerClassName="p-2 sm:p-6"
	className="bg-white dark:bg-gray-900 rounded-2xl overflow-hidden"
>
	<div class="flex h-[calc(100dvh-1rem-2px)] sm:h-[calc(100dvh-3rem-2px)] flex-col">
		<div class="flex items-center justify-between px-4 py-3 shrink-0">
			<h2 class="text-sm font-medium text-gray-700 dark:text-gray-200">{$i18n.t('Overview')}</h2>
			<button
				class="rounded-lg p-1 text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-100"
				aria-label={$i18n.t('Close')}
				on:click={() => showOverview.set(false)}
			>
				<XMark className="size-5" />
			</button>
		</div>
		<div class="flex-1 min-h-0">
			<Overview
				{history}
				{chatUser}
				onNodeClick={(e: any) => {
					const { node } = e;
					history.messages[node.data.message.id].favorite = node.data.message.favorite
						? true
						: null;
					showOverview.set(false);
					showMessage(node.data.message, true);
				}}
			/>
		</div>
	</div>
</Modal>

<div
	class:hidden={!$showTabs || !panelTarget}
	use:placePanel={$showTabs ? panelTarget : null}
	class={fullWidth ? 'contents' : 'h-full w-full min-h-0 flex flex-col'}
	style:--chat-tabs-dark-background={'var(--color-gray-900)'}
	id="controls-container"
>
	<div
		class="flex items-center px-2 pt-1 pb-1 gap-1 shrink-0 select-none col-start-1 row-start-1 min-w-0 z-10 bg-white dark:bg-gray-900"
	>
		<div class="flex items-center gap-0.5 flex-1 min-w-0 py-0.5">
			<div
				role="tablist"
				data-swipe-no-gesture
				use:sortableTabs
				tabindex="-1"
				aria-label={$i18n.t('Tabs')}
				on:keydown={navigateTabs}
				class="panel-tab-strip flex items-center gap-0.5 min-w-0 overflow-x-auto"
				on:wheel|nonpassive={(event) => {
					const strip = event.currentTarget;
					if (
						event.ctrlKey ||
						event.shiftKey ||
						Math.abs(event.deltaY) <= Math.abs(event.deltaX) ||
						strip.scrollWidth <= strip.clientWidth
					)
						return;
					const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? strip.clientWidth : 1;
					event.preventDefault();
					strip.scrollLeft += event.deltaY * unit;
				}}
			>
				{#each tabs.tabs as tab (tab.id)}
					<div
						role="presentation"
						data-panel-tab={tab.kind === 'chat' ? undefined : tab.id}
						on:click={() => selectTab(tab.id)}
						class="panel-tab flex cursor-pointer items-center gap-1.5 ps-2.5 pe-2 h-7 rounded-lg text-sm font-normal whitespace-nowrap shrink-0 transition {tabs.activeId ===
						tab.id
							? 'bg-gray-100/40 dark:bg-gray-800/25 text-gray-700 dark:text-gray-200'
							: 'text-gray-500 dark:text-gray-400 hover:bg-gray-100/30 dark:hover:bg-gray-800/20 hover:text-gray-600 dark:hover:text-gray-300'}"
					>
						<button
							role="tab"
							aria-keyshortcuts={tab.kind === 'chat'
								? undefined
								: 'Alt+Shift+ArrowLeft Alt+Shift+ArrowRight'}
							id={domId(tab.id)}
							aria-controls={`${domId(tab.id)}-view`}
							aria-selected={tabs.activeId === tab.id}
							tabindex={tabs.activeId === tab.id ? 0 : -1}
							title={tab.kind === 'chat' ? title : (tab.path ?? tab.label)}
							aria-label={tab.kind === 'chat' ? title : undefined}
							class="flex h-full items-center gap-1.5 min-w-0"
						>
							<Icon name={tabIcon(tab.kind)} size={14} />
							{#if tab.kind !== 'chat' || !tabTitleEditor}
								<span class="max-w-30 overflow-hidden text-ellipsis"
									>{tab.kind === 'chat' ? title : tab.label}</span
								>
							{/if}
						</button>
						{#if tab.kind === 'chat'}
							{@render tabTitleEditor?.()}
							{@render tabActions?.()}
						{:else}<button
								type="button"
								class="flex items-center justify-center w-4 h-4 rounded text-gray-400 hover:bg-gray-200 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-white"
								aria-label={`${$i18n.t('Close')} ${tab.label}`}
								on:click|stopPropagation={() => closeTab(tab.id)}
								><Icon name="xmark" size={12} /></button
							>{/if}
					</div>
				{/each}
			</div>
			{#if canOpenNewTab}
				<Dropdown align="start" closeOnSelect>
					<button
						type="button"
						class="flex items-center justify-center w-7 h-7 rounded-lg text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors duration-100 shrink-0"
						aria-label={$i18n.t('New tab')}><Icon name="plus" size={14} /></button
					>
					<div slot="content">
						<DropdownMenu className="w-48">
							{#if showFilesMenuItem}
								<button on:click={() => openFiles()}
									><Icon name="folder" size={14} />{$i18n.t('Files')}</button
								>
							{/if}
							{#each newTabViews as view}
								<button
									on:click={() => openFeature(view.kind as 'artifacts' | 'preview' | 'side' | 'a2ui')}
								>
									<Icon name={tabIcon(view.kind as PanelTab['kind'])} size={14} />{view.label}
								</button>
							{/each}
						</DropdownMenu>
					</div>
				</Dropdown>
			{/if}
		</div>
		{#if largeScreen}
			<button
				id="chat-tabs-layout-toggle"
				type="button"
				class="flex items-center justify-center w-7 h-7 rounded-lg text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors duration-100 shrink-0"
				on:click={toggleLayout}
				aria-label={fullWidth ? $i18n.t('Use side tabs') : $i18n.t('Use full-width tabs')}
				title={fullWidth ? $i18n.t('Use side tabs') : $i18n.t('Use full-width tabs')}
				aria-pressed={fullWidth}
			>
				<Icon name={fullWidth ? 'split-horizontal' : 'expand'} size={14} />
			</button>
		{/if}
		{#if !fullWidth}
			<button
				type="button"
				class="flex items-center justify-center w-7 h-7 rounded-lg text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors duration-100 shrink-0"
				on:click={() => showTabs.set(false)}
				aria-label={$i18n.t('Hide tabs')}><Icon name="xmark" size={12} /></button
			>
		{/if}
	</div>
	<div
		class="relative flex-1 min-h-0 min-w-0 col-start-1 row-start-2"
		class:hidden={mainChatActive}
	>
		{#each tabs.tabs.filter((tab) => tab.kind !== 'chat') as tab (tab.id)}
			<div
				id={`${domId(tab.id)}-view`}
				role="tabpanel"
				aria-labelledby={domId(tab.id)}
				class="h-full w-full min-h-0"
				class:hidden={tabs.activeId !== tab.id}
			>
				{#if tab.kind === 'preview'}
					<Embeds overlay={dragged} />
				{:else if tab.kind === 'artifacts'}
					<Artifacts overlay={dragged} />
				{:else if tab.kind === 'side' && chatId}
					<SideChat {history} {modelId} {systemPrompt} initialPrompt={tab.initialPrompt ?? ''} />
				{:else if tab.kind === 'files' && codeInterpreterEnabled}
					<PyodideFileNav overlay={dragged} />
				{:else if tab.kind === 'a2ui' && $expandedA2UISurface && ($expandedA2UISurface.chatId ?? '') === (chatId ?? '')}
					<div
						class="h-full w-full min-h-0 overflow-y-auto border-t border-gray-200/80 bg-white p-3 dark:border-white/[0.08] dark:bg-gray-900"
					>
						<A2UISurface
							surfaceId={$expandedA2UISurface.surfaceId}
							title={$expandedA2UISurface.title}
							expanded={true}
						/>
					</div>
				{/if}
			</div>
		{/each}
		{#if !tabs.tabs.length && canOpenNewTab}<div
				class="flex h-full items-center justify-center p-4 text-center text-xs text-gray-400"
			>
				{$i18n.t('Open a tab using the + menu.')}
			</div>{/if}
	</div>
</div>

{#if !largeScreen}
	<MobileSwipePanel
		open={!!$showTabs}
		enabled={$mobile}
		side="right"
		blocked={$showSidebar}
		startTarget="#chat-container"
		width={viewportWidth}
		onOpenChange={(open) => showTabs.set(open)}
		let:visible
		let:panelStyle
		let:backdropStyle
	>
		{#if visible}
			<Drawer
				show={true}
				ariaLabel={$i18n.t('Tabs')}
				onClose={() => showTabs.set(false)}
				onRequestClose={() => showTabs.set(false)}
				panelStyle={$mobile ? panelStyle : ''}
				backdropStyle={$mobile ? backdropStyle : ''}
				swipeSide={$mobile ? 'right' : undefined}
				className="min-h-[100dvh] !bg-white dark:!bg-gray-900"
			>
				<div use:preservePanel bind:this={panelTarget} class="h-[100dvh] flex flex-col"></div>
			</Drawer>
		{/if}
	</MobileSwipePanel>
{:else}
	<ResizableSidePanel
		open={!!$showTabs && !fullWidth}
		bind:width={controlsWidth}
		minWidth={280}
		minSiblingWidth={360}
		storageKey="chatControlsSize"
		className="h-full z-10 bg-white dark:bg-gray-900"
	>
		<div
			use:preservePanel
			bind:this={panelTarget}
			class="h-full w-full z-40 pointer-events-auto"
		></div>
	</ResizableSidePanel>
	{#if fullWidth}
		<!-- The tab strip and pane share the parent chat's grid without remounting either view. -->
		<div use:preservePanel bind:this={panelTarget} class="contents"></div>
	{/if}
{/if}

<style>
	.panel-tab:not(:has(:global(button:not([role='tab'])))) {
		padding-inline: 0.625rem;
	}

	.panel-tab-strip {
		scrollbar-width: none;
	}
	.panel-tab-strip::-webkit-scrollbar {
		display: none;
	}
</style>
