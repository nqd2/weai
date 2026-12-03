<script lang="ts">
	import { getContext, tick } from 'svelte';
	import { getChatSessionContext } from './chatSessionState.svelte';
	import MessageInput from './MessageInput.svelte';
	import Placeholder from './Placeholder.svelte';
	import type { AskUserPrompt } from './MessageInput/ComposerDock.svelte';
	import type { HITLConfirmationItem } from './hitlDock';
	import type { PendingOAuthTool } from './chatLoaderController';
	import type { TypingUser } from './chatSocketController';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface ChatComposerHostProps {
		mode: 'active' | 'embedded-empty' | 'placeholder';
		chatId?: string;
		embedded?: boolean;
		dropzoneId?: string;
		isShared?: boolean;
		shareMode?: string | null;
		canClone?: boolean;
		cloning?: boolean;
		onCloneSharedChat?: () => void;
		suggestedPrompts?: string[];
		onSelectSuggestionPrompt?: (suggestion: string) => Promise<void> | void;
		typingUsers?: TypingUser[];
		taskIds?: string[] | null;
		pendingOAuthTools?: PendingOAuthTool[];
		contextUsage?: any;
		contextCompactionEnabled?: boolean;
		toolApprovalMode?: string;
		generating?: boolean;
		messageQueue?: { id: string; prompt: string; files: any[]; error?: string }[];
		chatTasks?: any[];
		askUser?: AskUserPrompt;
		hitlConfirmation?: HITLConfirmationItem | null;
		onModelSelect?: (models: string[]) => void;
		onParamChange?: (key: string, value: unknown) => void;
		onToolApprovalModeChange?: (mode: string) => void;
		oauthRedirectHandler?: (tool: any, draft?: any) => void;
		compactHandler?: () => void;
		statusHandler?: () => void;
		forkHandler?: () => void;
		stopResponse?: () => void;
		createMessagePair?: (prompt: string) => void;
		onUpload?: (event: any) => void;
		onUpdate?: (data?: { file?: any }) => void;
		onSelect?: (e: any) => void;
		onChange?: (data: any) => void;
		onWebSearchToggle?: (enabled: boolean) => void;
		onQueueSendNow?: (id: string) => void;
		onQueueEdit?: (id: string) => void;
		onQueueDelete?: (id: string) => void;
		onTyping?: (typing: boolean) => void;
		onChatVariables?: () => void;
		onSubmit?: (prompt: string) => void;
	}

	let {
		mode,
		chatId = '',
		embedded = false,
		dropzoneId = 'chat-pane',
		isShared = false,
		shareMode = null,
		canClone = false,
		cloning = false,
		onCloneSharedChat = () => {},
		suggestedPrompts = [],
		onSelectSuggestionPrompt = () => {},
		typingUsers = [],
		taskIds = null,
		pendingOAuthTools = [],
		contextUsage = null,
		contextCompactionEnabled = false,
		toolApprovalMode = 'full',
		generating = false,
		messageQueue = [],
		chatTasks = [],
		askUser,
		hitlConfirmation = null,
		onModelSelect = () => {},
		onParamChange = () => {},
		onToolApprovalModeChange = () => {},
		oauthRedirectHandler = () => {},
		compactHandler = () => {},
		statusHandler = () => {},
		forkHandler = () => {},
		stopResponse = () => {},
		createMessagePair = () => {},
		onUpload = () => {},
		onUpdate = () => {},
		onSelect = () => {},
		onChange = () => {},
		onWebSearchToggle = () => {},
		onQueueSendNow = () => {},
		onQueueEdit = () => {},
		onQueueDelete = () => {},
		onTyping = () => {},
		onChatVariables = () => {},
		onSubmit = () => {}
	}: ChatComposerHostProps = $props();
</script>

{#if mode === 'active'}
	{#if isShared && shareMode !== 'continue'}
		{#if canClone}
			<div
				class="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex justify-center gap-2 bg-linear-to-t from-white dark:from-gray-900 to-transparent pb-5 pt-10"
			>
				<button
					type="button"
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white pointer-events-auto"
					disabled={cloning}
					onclick={onCloneSharedChat}
				>
					{$i18n.t('Clone Chat')}
				</button>
			</div>
		{/if}
	{:else}
		<div
			id={embedded ? dropzoneId : undefined}
			class=" pb-2 {session.dragged ? 'z-0' : 'z-10'}"
		>
			<MessageInput
				{typingUsers}
				{onTyping}
				{taskIds}
				{onModelSelect}
				{onParamChange}
				{pendingOAuthTools}
				{oauthRedirectHandler}
				{dropzoneId}
				{chatId}
				{contextUsage}
				{contextCompactionEnabled}
				{embedded}
				{compactHandler}
				{statusHandler}
				{forkHandler}
				{toolApprovalMode}
				{onToolApprovalModeChange}
				{generating}
				{stopResponse}
				{createMessagePair}
				{onUpload}
				{onUpdate}
				{messageQueue}
				{chatTasks}
				{askUser}
				{hitlConfirmation}
				{onQueueSendNow}
				{onQueueEdit}
				{onQueueDelete}
				{onChange}
				{onWebSearchToggle}
				{onChatVariables}
				{onSubmit}
			/>

			<div class="absolute bottom-1 text-xs text-gray-500 text-center line-clamp-1 right-0 left-0">
				<!-- {$i18n.t('LLMs can make mistakes. Verify important information.')} -->
			</div>
		</div>
	{/if}
{:else if mode === 'embedded-empty'}
	<div class="flex h-full min-h-0 flex-col justify-end">
		{#if suggestedPrompts.length > 0}
			<div class="flex flex-1 items-end px-5 pb-8">
				<div class="w-full">
					<div class="mb-2 text-[0.75rem] text-gray-300 dark:text-gray-700">
						{$i18n.t('Suggested prompts')}
					</div>
					<div class="flex flex-col">
						{#each suggestedPrompts as suggestion}
							<button
								type="button"
								class="flex min-h-8 w-full items-center justify-between py-1 text-left text-[0.8125rem] leading-5 text-gray-500 transition hover:text-gray-700 dark:text-gray-500 dark:hover:text-gray-300"
								onclick={async () => {
									await tick();
									await onSelectSuggestionPrompt(suggestion);
								}}
							>
								<span class="min-w-0 truncate">{suggestion}</span>
							</button>
						{/each}
					</div>
				</div>
			</div>
		{/if}
		<div id={embedded ? dropzoneId : undefined} class="pb-2 z-10">
			<MessageInput
				{typingUsers}
				{onTyping}
				{taskIds}
				{onModelSelect}
				{onParamChange}
				{pendingOAuthTools}
				{oauthRedirectHandler}
				{dropzoneId}
				{chatId}
				{contextUsage}
				{contextCompactionEnabled}
				{embedded}
				{compactHandler}
				{statusHandler}
				{forkHandler}
				{toolApprovalMode}
				{onToolApprovalModeChange}
				{generating}
				{stopResponse}
				{createMessagePair}
				{onUpload}
				{onUpdate}
				{messageQueue}
				{chatTasks}
				{askUser}
				{hitlConfirmation}
				{onQueueSendNow}
				{onQueueEdit}
				{onQueueDelete}
				{onChange}
				{onWebSearchToggle}
				{onChatVariables}
				{onSubmit}
			/>
		</div>
	</div>
{:else}
	<div class="flex items-center h-full">
		<Placeholder
			{chatId}
			{onModelSelect}
			{onParamChange}
			{toolApprovalMode}
			{onToolApprovalModeChange}
			{pendingOAuthTools}
			{oauthRedirectHandler}
			{stopResponse}
			{createMessagePair}
			{onSelect}
			{onUpload}
			{onUpdate}
			{messageQueue}
			{askUser}
			{onQueueSendNow}
			{onQueueEdit}
			{onQueueDelete}
			{onWebSearchToggle}
			{onChatVariables}
			{onChange}
			{onSubmit}
		/>
	</div>
{/if}
