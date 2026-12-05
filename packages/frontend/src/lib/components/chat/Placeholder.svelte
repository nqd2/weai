<script lang="ts">
	import { marked } from 'marked';
	import DOMPurify from 'dompurify';
	import { getContext } from 'svelte';
	import { fade } from 'svelte/transition';

	import {
		config,
		user,
		models as _models,
		temporaryChatEnabled,
		selectedFolder,
		type Model
	} from '$lib/stores';
	import { refreshChatList, refreshFolderChatLists } from '$lib/stores/chatList';
	import { sanitizeResponseContent } from '$lib/utils/markdown';
	import {
		resolveLocalizedModelDescription,
		resolveLocalizedModelName,
		resolveLocalizedModelPromptSuggestions,
		resolveLocalizedPromptSuggestions
	} from '$lib/utils/localizedContent';

	import Suggestions from './Suggestions.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import MessageInput from './MessageInput.svelte';
	import FolderPlaceholder from './Placeholder/FolderPlaceholder.svelte';
	import FolderTitle from './Placeholder/FolderTitle.svelte';
	import { pickRandomGreeting } from './greetings';
	import { getChatSessionContext } from './chatSessionState.svelte';
	import type { AskUserPrompt } from './MessageInput/ComposerDock.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();
	const greetingSeed = Math.random();

	interface PlaceholderProps {
		chatId?: string;
		createMessagePair?: (prompt: string) => void;
		stopResponse?: () => void;
		onModelSelect?: (models: string[]) => void;
		onParamChange?: (key: string, value: unknown) => void;
		pendingOAuthTools?: {
			id: string;
			name?: string;
			serverId: string;
			authType?: string | null;
		}[];
		toolApprovalMode?: string;
		onToolApprovalModeChange?: (mode: string) => void;
		oauthRedirectHandler?: (tool: any, draft?: any) => void;
		onUpload?: (event: any) => void;
		onUpdate?: (data?: { file?: any }) => void;
		onSelect?: (e: any) => void;
		onChange?: (e: any) => void;
		onWebSearchToggle?: (enabled: boolean) => void;
		messageQueue?: { id: string; prompt: string; files: any[]; error?: string }[];
		onQueueSendNow?: (id: string) => void;
		onQueueEdit?: (id: string) => void;
		onQueueDelete?: (id: string) => void;
		askUser?: AskUserPrompt;
		onChatVariables?: () => void;
		onSubmit?: (prompt: string) => void;
	}

	let {
		chatId = '',
		createMessagePair = () => {},
		stopResponse = () => {},
		onModelSelect = () => {},
		onParamChange = () => {},
		pendingOAuthTools = [],
		toolApprovalMode = 'full',
		onToolApprovalModeChange = () => {},
		oauthRedirectHandler = () => {},
		onUpload = () => {},
		onUpdate = () => {},
		onSelect = () => {},
		onChange = () => {},
		onWebSearchToggle = () => {},
		messageQueue = [],
		onQueueSendNow = () => {},
		onQueueEdit = () => {},
		onQueueDelete = () => {},
		askUser = {
			show: false,
			questions: [],
			allowOther: true,
			timeoutMs: null,
			onConfirm: () => {},
			onCancel: () => {}
		},
		onChatVariables = () => {},
		onSubmit = () => {}
	}: PlaceholderProps = $props();

	const greetingText = $derived(
		pickRandomGreeting($user?.name, $i18n?.language, () => greetingSeed)
	);
	const selectedModelsList = $derived(
		session.selectedModels.map((id) => $_models.find((m) => m.id === id)) as Array<
			Model | undefined
		>
	);
	const selectedModel = $derived(
		session.atSelectedModel ?? selectedModelsList[session.selectedModelIdx]
	);
	const selectedModelDescription = $derived(
		resolveLocalizedModelDescription(selectedModel, $i18n.language)
	);
	const selectedSuggestionPrompts = $derived(
		resolveLocalizedModelPromptSuggestions(session.atSelectedModel, $i18n.language) ??
			resolveLocalizedModelPromptSuggestions(
				selectedModelsList[session.selectedModelIdx],
				$i18n.language
			) ??
			resolveLocalizedPromptSuggestions(
				$config?.default_prompt_suggestions,
				$config?.default_prompt_suggestions_i18n ?? {},
				$i18n.language,
				(key) => $i18n.t(key)
			)
	);
	const folderReadOnly = $derived(
		$selectedFolder != null &&
			$selectedFolder.user_id !== $user?.id &&
			!$selectedFolder.write_access
	);
	const activeModelAuthor = $derived(
		(selectedModelsList[session.selectedModelIdx] as any)?.info?.meta?.user
	);
</script>

<div class="m-auto w-full max-w-[58rem] px-1 md:@2xl:px-20 translate-y-6 py-24 text-center">
	{#if $temporaryChatEnabled}
		<Tooltip
			content={$i18n.t("This chat won't appear in history and your messages will not be saved.")}
			className="w-full flex justify-center mb-0.5"
			placement="top"
		>
			<div class="flex items-center gap-1.5 text-gray-500 text-xs my-1 w-fit">
				<EyeSlash strokeWidth="2" className="size-3.5" />{$i18n.t('Temporary Chat')}
			</div>
		</Tooltip>
	{/if}

	<div class="w-full text-3xl text-gray-800 dark:text-gray-100 text-center flex items-center gap-4">
		<div class="w-full flex flex-col justify-center items-center">
			{#if $selectedFolder}
				<FolderTitle
					folder={$selectedFolder}
					readOnly={folderReadOnly}
					onUpdate={async () => {
						await Promise.all([refreshChatList(localStorage.token), refreshFolderChatLists(null)]);
					}}
					onDelete={async () => {
						await Promise.all([refreshChatList(localStorage.token), refreshFolderChatLists(null)]);
						selectedFolder.set(null);
					}}
				/>
			{:else}
				<div class="flex flex-row justify-center items-center gap-2.5 @sm:gap-3 w-fit px-5 max-w-2xl">
					<div class="flex shrink-0 justify-center">
						<div class="flex mb-0.5 shrink-0" in:fade={{ duration: 100 }}>
							<img
								src="/favicon.png"
								alt=""
								class="size-8 @sm:size-10 rounded-2xl"
								aria-hidden="true"
								draggable="false"
							/>
						</div>
					</div>

					<h2
						class="text-xl @sm:text-2xl leading-tight flex items-center text-left"
						in:fade={{ duration: 100 }}
					>
						<span class="line-clamp-2 @sm:line-clamp-1">{greetingText}</span>
					</h2>
				</div>

				<div class="flex mt-1 mb-2">
					<div in:fade={{ duration: 100, delay: 50 }}>
						{#if selectedModelDescription}
							<Tooltip
								className=" w-fit"
								content={DOMPurify.sanitize(
									marked.parse(
										sanitizeResponseContent(selectedModelDescription).replaceAll('\n', '<br>')
									) as string
								)}
								allowHTML={true}
								placement="top"
							>
								<div
									class="mt-0.5 px-2 text-sm font-normal text-gray-500 dark:text-gray-400 line-clamp-2 max-w-xl markdown"
								>
									{@html DOMPurify.sanitize(
										marked.parse(
											sanitizeResponseContent(selectedModelDescription).replaceAll('\n', '<br>')
										) as string
									)}
								</div>
							</Tooltip>

							{#if activeModelAuthor && (!activeModelAuthor.community || $config?.features.enable_community_sharing)}
								<div class="mt-0.5 text-sm font-normal text-gray-400 dark:text-gray-500">
									{$i18n.t('By')}
									{#if activeModelAuthor.community}
										<a href="https://openwebui.com/m/{activeModelAuthor.username}">
											{activeModelAuthor.name
												? activeModelAuthor.name
												: `@${activeModelAuthor.username}`}
										</a>
									{:else}
										{activeModelAuthor.name}
									{/if}
								</div>
							{/if}
						{/if}
					</div>
				</div>
			{/if}

			<div
				class="text-base font-normal @md:max-w-3xl w-full py-3 {session.atSelectedModel
					? 'mt-2'
					: ''}"
			>
				{#if !($selectedFolder && folderReadOnly)}
					<MessageInput
						{chatId}
						{onModelSelect}
						{onParamChange}
						{pendingOAuthTools}
						{oauthRedirectHandler}
						{toolApprovalMode}
						{onToolApprovalModeChange}
						{stopResponse}
						{createMessagePair}
						placeholder={$i18n.t('How can I help you today?')}
						{onChange}
						{onUpload}
						{onUpdate}
						{messageQueue}
						{onQueueSendNow}
						{onQueueEdit}
						{onQueueDelete}
						{askUser}
						{onWebSearchToggle}
						{onChatVariables}
						{onSubmit}
					/>
				{/if}
			</div>
		</div>
	</div>

	{#if $selectedFolder}
		<div class="mx-auto px-4 md:max-w-3xl md:px-6 min-h-62" in:fade={{ duration: 200, delay: 200 }}>
			<FolderPlaceholder folder={$selectedFolder} />
		</div>
	{:else}
		<div class="mx-auto max-w-2xl mt-2" in:fade={{ duration: 200, delay: 200 }}>
			<div class="mx-5">
				<Suggestions
					suggestionPrompts={selectedSuggestionPrompts}
					inputValue={session.prompt}
					onSelect={onSelect as () => void}
				/>
			</div>
		</div>
	{/if}
</div>
