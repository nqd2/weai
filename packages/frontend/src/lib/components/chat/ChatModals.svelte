<script lang="ts">
	import { getContext } from 'svelte';
	import { config, chatTitle, models } from '$lib/stores';
	import { getChatSessionContext } from './chatSessionState.svelte';
	import { getChatVariablesForm } from './chatVariablesHelper';
	import type { ChatInteraction } from './chatInteractionQueue';
	import Modal from '../common/Modal.svelte';
	import EventConfirmDialog from '../common/ConfirmDialog.svelte';
	import DeleteConfirmDialog from '../common/ConfirmDialog.svelte';
	import WebSearchConfirmDialog from '../common/ConfirmDialog.svelte';
	import InputVariablesModal from './MessageInput/InputVariablesModal.svelte';
	import ElicitationDialog from './ElicitationDialog.svelte';
	import A2UISurface from './A2UI/A2UISurface.svelte';
	import XMark from '../icons/XMark.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface ChatModalsProps {
		embedded?: boolean;
		pendingUrlActions?: { urls: string[] } | null;
		onConfirmUrlActions?: () => Promise<void> | void;
		onCancelUrlActions?: () => void;
		showWebSearchConfirm?: boolean;
		onConfirmWebSearch?: () => Promise<void> | void;
		onCancelWebSearch?: () => void;
		showDeleteConfirm?: boolean;
		onConfirmDeleteChat?: () => Promise<void> | void;
		browserInteraction?: ChatInteraction | undefined;
		onResolveBrowserInteraction?: (interaction: ChatInteraction, value: any) => void;
		showA2UIModal?: boolean;
		expandedEmbeddedA2UI?: { surfaceId: string; title?: string } | null;
		onSaveChatVariables?: (values: Record<string, any>) => Promise<void> | void;
	}

	let {
		embedded = false,
		pendingUrlActions = null,
		onConfirmUrlActions = () => {},
		onCancelUrlActions = () => {},
		showWebSearchConfirm = $bindable(false),
		onConfirmWebSearch = () => {},
		onCancelWebSearch = () => {},
		showDeleteConfirm = $bindable(false),
		onConfirmDeleteChat = () => {},
		browserInteraction = undefined,
		onResolveBrowserInteraction = () => {},
		showA2UIModal = $bindable(false),
		expandedEmbeddedA2UI = null,
		onSaveChatVariables = () => {}
	}: ChatModalsProps = $props();

	const chatVariablesForm = $derived(
		getChatVariablesForm(session.selectedModelIds, session.chatVariables, $models)
	);
</script>

{#if chatVariablesForm.conflicts.length > 0}
	<Modal ariaLabel={$i18n.t('Chat Variables')} bind:show={session.showChatVariablesModal} size="md">
		<div>
			<div class="flex justify-between px-4 pt-3 pb-1 dark:text-gray-300">
				<div class="self-center text-sm font-medium">
					{$i18n.t('Chat Variables')}
				</div>
				<button
					type="button"
					aria-label={$i18n.t('Close')}
					class="self-center rounded-lg py-1 text-gray-500 transition hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200 px-0"
					onclick={() => {
						session.showChatVariablesModal = false;
					}}
				>
					<XMark className="size-4" />
				</button>
			</div>

			<div class="px-5 pb-4 text-sm text-gray-600 dark:text-gray-300">
				<div class="mb-2 text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('Selected models define incompatible Chat Variables.')}
				</div>
				<div class="flex flex-col gap-1">
					{#each chatVariablesForm.conflicts as conflict}
						<div class="rounded-lg border border-red-200 px-3 py-2 text-xs dark:border-red-900/60">
							<div class="font-medium text-red-600 dark:text-red-400">
								{conflict.key}
							</div>
							<div class="mt-1 text-gray-500 dark:text-gray-400">
								{conflict.modelIds.join(', ')}
							</div>
						</div>
					{/each}
				</div>
			</div>
		</div>
	</Modal>
{:else}
	<InputVariablesModal
		bind:show={session.showChatVariablesModal}
		title={$i18n.t('Chat Variables')}
		variables={chatVariablesForm.variables}
		onSave={onSaveChatVariables}
	/>
{/if}

<EventConfirmDialog
	show={pendingUrlActions !== null}
	title={$i18n.t('Open link')}
	on:confirm={() => void onConfirmUrlActions()}
	on:cancel={() => onCancelUrlActions()}
>
	<div class="text-sm text-gray-500 space-y-2 max-h-60 overflow-auto break-words">
		{#if pendingUrlActions?.urls.length}
			<p>{$i18n.t('Load content from these URLs?')}</p>
			{#each pendingUrlActions.urls as url}
				<p>{url}</p>
			{/each}
		{/if}
	</div>
</EventConfirmDialog>

<WebSearchConfirmDialog
	bind:show={showWebSearchConfirm}
	title={$i18n.t('Use Web Search?')}
	message={($config?.features?.web_search_confirmation_content ?? '').trim() !== ''
		? ($config?.features?.web_search_confirmation_content ?? '')
		: $i18n.t('Your query will be sent to the configured web search provider.')}
	confirmLabel={$i18n.t('Continue')}
	cancelLabel={$i18n.t('Cancel')}
	on:confirm={() => void onConfirmWebSearch()}
	on:cancel={() => onCancelWebSearch()}
/>

<DeleteConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete chat?')}
	on:confirm={() => {
		void onConfirmDeleteChat();
	}}
>
	<div class=" text-sm text-gray-500 flex-1 line-clamp-3">
		{$i18n.t('This will delete')}
		<span class="  font-normal">{$chatTitle}</span>.
	</div>
</DeleteConfirmDialog>

{#if browserInteraction?.type === 'request:elicitation'}
	{#key browserInteraction.id}
		{@const interaction = browserInteraction}
		<ElicitationDialog
			data={interaction.data}
			onResponse={(value) => onResolveBrowserInteraction(interaction, value)}
		/>
	{/key}
{/if}

{#if embedded}
	<Modal
		bind:show={showA2UIModal}
		size="2xl"
		ariaLabel={expandedEmbeddedA2UI?.title || $i18n.t('Interactive View')}
		className="bg-white dark:bg-gray-900 rounded-2xl overflow-hidden"
	>
		<div class="flex max-h-[85dvh] flex-col">
			<div
				class="flex items-center justify-between border-b border-gray-200/80 px-4 py-3 shrink-0 dark:border-white/[0.08]"
			>
				<h2 class="truncate text-sm font-medium text-gray-800 dark:text-gray-100">
					{expandedEmbeddedA2UI?.title || $i18n.t('Interactive View')}
				</h2>
				<button
					type="button"
					class="rounded-lg p-1 text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-100"
					aria-label={$i18n.t('Close')}
					onclick={() => {
						showA2UIModal = false;
					}}
				>
					<XMark className="size-4" />
				</button>
			</div>
			{#if expandedEmbeddedA2UI}
				<div class="flex-1 min-h-0 overflow-y-auto p-4">
					<A2UISurface
						surfaceId={expandedEmbeddedA2UI.surfaceId}
						title={expandedEmbeddedA2UI.title}
						expanded={true}
					/>
				</div>
			{/if}
		</div>
	</Modal>
{/if}
