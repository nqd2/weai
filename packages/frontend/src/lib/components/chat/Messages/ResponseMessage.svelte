<script lang="ts">
	import { untrack } from 'svelte';
	import ResponseMessageEditor from './ResponseMessageEditor.svelte';
	import ResponseActionBar from './ResponseActionBar.svelte';

	import { toast } from 'svelte-sonner';
	import { onDestroy } from 'svelte';
	import { onMount, tick, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType, t } from 'i18next';
	const i18n = getContext<Writable<i18nType>>('i18n');
	const contextCompactions =
		getContext<Writable<Record<string, 'in_progress' | { error: string }>>>('contextCompactions');
	import { config, models, settings, user } from '$lib/stores';
	import { copyToClipboard as _copyToClipboard } from '$lib/utils/clipboard';
	import { formatMessageTimestamp, formatMessageTimestampFull } from '$lib/utils/dateTime';
	import { removeAllDetails } from '$lib/utils/markdown';

	import { resolveLocalizedModelName } from '$lib/utils/localizedContent';
	import { formatModelNameWithProvider } from '$lib/utils/providerTag';
	import equal from 'fast-deep-equal';
	import Name from './Name.svelte';

	import ModelIcon from '$lib/components/common/ModelIcon.svelte';
	import Image from '$lib/components/common/Image.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';

	import DeleteConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Error from './Error.svelte';
	import Citations from './Citations.svelte';
	import CodeExecutions from './CodeExecutions.svelte';
	import ContentRenderer from './ContentRenderer.svelte';
	import ContextCompactionLabel from './ContextCompactionLabel.svelte';
	import FileItem from '$lib/components/common/FileItem.svelte';
	import FollowUps from './ResponseMessage/FollowUps.svelte';
	import { fade } from 'svelte/transition';

	import StatusHistory from './ResponseMessage/StatusHistory.svelte';
	import DocumentAnalysisStatus from './ResponseMessage/DocumentAnalysisStatus.svelte';
	import ResourceTaskProgress from './ResponseMessage/ResourceTaskProgress.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import MCPApp from '$lib/components/chat/Messages/MCPApp.svelte';

	import { getOutputText, replaceOutputMessageText, type OutputItem } from './structuredOutput';
	interface MessageType {
		user_id?: string;
		id: string;
		model: string;
		content: string;
		output?: OutputItem[];
		contextSummary?: string;
		files?: { type: string; url: string; name?: string; size?: number; content_type?: string }[];
		embeds?: any[];
		citations?: any[];
		followUps?: string[];
		timestamp: number;
		role: string;
		statusHistory?: {
			done: boolean;
			action: string;
			description: string;
			hidden?: boolean;
			urls?: string[];
			query?: string;
		}[];
		status?: {
			done: boolean;
			action: string;
			description: string;
			hidden?: boolean;
			urls?: string[];
			query?: string;
		};
		done: boolean;
		error?: boolean | { content: string };
		sources?: string[];
		code_executions?: {
			uuid: string;
			name: string;
			code: string;
			language?: string;
			result?: {
				error?: string;
				output?: string;
				files?: { name: string; url: string }[];
			};
		}[];
		info?: {
			openai?: boolean;
			prompt_tokens?: number;
			completion_tokens?: number;
			total_tokens?: number;
			eval_count?: number;
			eval_duration?: number;
			prompt_eval_count?: number;
			prompt_eval_duration?: number;
			total_duration?: number;
			load_duration?: number;
			usage?: unknown;
		};
		meta?: {
			document_analysis?: import('./ResponseMessage/documentAnalysis').AnalysisReceipt;
			resource_task_progress?:
				| import('svelte').ComponentProps<typeof ResourceTaskProgress>['receipt']
				| null;
		};
		annotation?: { type: string; rating: number };
	}
	interface Props {
		chatId?: string;
		history: any;
		messageId: any;
		// svelte-ignore export_let_unused
		selectedModels?: any;
		siblings: any;
		setInputText?: Function;
		gotoMessage?: Function;
		showPreviousMessage: Function;
		showNextMessage: Function;
		updateChat: Function;
		editMessage: Function;
		saveMessage: Function;
		deleteMessage: Function;
		submitMessage: Function;
		continueResponse: Function;
		regenerateResponse: Function;
		forkHandler?: Function | null;
		// svelte-ignore export_let_unused
		addMessages: Function;
		onToolCallResolved?: (event: any) => void;
		isLastMessage?: boolean;
		readOnly?: boolean;
		shareMode?: 'continue' | null;
		allowDelete?: boolean;
		compactPreview?: boolean;
		editCodeBlock?: boolean;
		topPadding?: boolean;
	}
	let {
		chatId = '',
		history = $bindable(),
		messageId,
		selectedModels = [],
		siblings,
		setInputText = () => {},
		gotoMessage = () => {},
		showPreviousMessage,
		showNextMessage,
		updateChat,
		editMessage,
		saveMessage,
		deleteMessage,
		submitMessage,
		continueResponse,
		regenerateResponse,
		forkHandler = null,
		addMessages,
		onToolCallResolved = () => {},
		isLastMessage = true,
		readOnly = false,
		shareMode = null,
		allowDelete = true,
		compactPreview = false,
		editCodeBlock = true,
		topPadding = false
	}: Props = $props();
	let messageSource = $state.raw(untrack(() => history.messages[messageId]));
	let message: MessageType = $state.raw(
		untrack(() => structuredClone($state.snapshot(messageSource)))
	);
	let citationsElement = $state.raw<Citations>();
	let contentContainerElement: HTMLDivElement = $state.raw();
	let buttonsContainerElement: HTMLDivElement = $state.raw();
	let showDeleteConfirm = $state(false);
	let edit = $state(false);
	let editedContent = $state('');
	let editedOutput: any[] | null = $state(null);
	let editTextAreaElement: HTMLTextAreaElement = $state.raw();
	let messageIndexEdit = $state(false);
	const copyToClipboard = async (text) => {
		text = removeAllDetails(text);
		if (($config?.ui?.response_watermark ?? '').trim() !== '') {
			text = `${text}\n\n${$config?.ui?.response_watermark}`;
		}
		const res = await _copyToClipboard(text, null, $settings?.copyFormatted ?? false);
		if (res) {
			toast.success($i18n.t('Copying to clipboard was successful!'));
		}
	};
	let preprocessedDetailsCache = [];
	function preprocessForEditing(content: string): string {
		// Replace <details>...</details> with unique ID placeholder
		const detailsBlocks = [];
		let i = 0;
		content = content.replace(/<details[\s\S]*?<\/details>/gi, (match) => {
			detailsBlocks.push(match);
			return `<details id="__DETAIL_${i++}__"/>`;
		});
		// Store original blocks in the editedContent or globally (see merging later)
		preprocessedDetailsCache = detailsBlocks;
		return content;
	}
	function postprocessAfterEditing(content: string): string {
		const restoredContent = content.replace(
			/<details id="__DETAIL_(\d+)__"\/>/g,
			(_, index) => preprocessedDetailsCache[parseInt(index)] || ''
		);
		return restoredContent;
	}
	const editMessageHandler = async () => {
		edit = true;
		if (message.output?.length) {
			// Structured edit: use the block editor
			editedOutput = structuredClone($state.snapshot(message.output));
		} else {
			// Legacy text edit: use the textarea
			editedContent = preprocessForEditing(message.content);
		}
		await tick();
		if (!editedOutput && editTextAreaElement) {
			const messagesContainer = document.getElementById('messages-container');
			const savedScrollTop = messagesContainer?.scrollTop ?? 0;
			editTextAreaElement.style.height = '';
			editTextAreaElement.style.height = `${editTextAreaElement.scrollHeight}px`;
			if (messagesContainer) messagesContainer.scrollTop = savedScrollTop;
			editTextAreaElement?.focus({ preventScroll: true });
		}
	};
	const editMessageConfirmHandler = async () => {
		if (editedOutput) {
			editMessage(message.id, { output: editedOutput }, false);
		} else {
			// Legacy text edit
			const messageContent = postprocessAfterEditing(editedContent ?? '');
			editMessage(message.id, { content: messageContent }, false);
		}
		edit = false;
		editedContent = '';
		editedOutput = null;
		await tick();
	};
	const saveAsCopyHandler = async () => {
		if (editedOutput) {
			editMessage(message.id, { output: editedOutput });
		} else {
			const messageContent = postprocessAfterEditing(editedContent ?? '');
			editMessage(message.id, { content: messageContent });
		}
		edit = false;
		editedContent = '';
		editedOutput = null;
		await tick();
	};
	const cancelEditMessage = async () => {
		edit = false;
		editedContent = '';
		editedOutput = null;
		await tick();
	};
	const deleteMessageHandler = async () => {
		deleteMessage(message.id);
	};
	const buttonsWheelHandler = (event: WheelEvent) => {
		if (buttonsContainerElement) {
			if (buttonsContainerElement.scrollWidth <= buttonsContainerElement.clientWidth) {
				// If the container is not scrollable, horizontal scroll
				return;
			} else {
				event.preventDefault();
				if (event.deltaY !== 0) {
					// Adjust horizontal scroll position based on vertical scroll
					buttonsContainerElement.scrollLeft += event.deltaY;
				}
			}
		}
	};
	const contentCopyHandler = (e) => {
		if (contentContainerElement) {
			e.preventDefault();
			// Get the selected HTML
			const selection = window.getSelection();
			const range = selection.getRangeAt(0);
			const tempDiv = document.createElement('div');
			// Remove background, color, and font styles
			tempDiv.appendChild(range.cloneContents());
			tempDiv.querySelectorAll('table').forEach((table) => {
				table.style.borderCollapse = 'collapse';
				table.style.width = 'auto';
				table.style.tableLayout = 'auto';
			});
			tempDiv.querySelectorAll('th').forEach((th) => {
				th.style.whiteSpace = 'nowrap';
				th.style.padding = '4px 8px';
			});
			// Put cleaned HTML + plain text into clipboard
			e.clipboardData.setData('text/html', tempDiv.innerHTML);
			e.clipboardData.setData('text/plain', selection.toString());
		}
	};
	onMount(async () => {
		// console.log('ResponseMessage mounted');
		await tick();
		if (buttonsContainerElement) {
			buttonsContainerElement.addEventListener('wheel', buttonsWheelHandler);
		}
		if (contentContainerElement) {
			contentContainerElement.addEventListener('copy', contentCopyHandler);
		}
	});
	onDestroy(() => {
		if (buttonsContainerElement) {
			buttonsContainerElement.removeEventListener('wheel', buttonsWheelHandler);
		}
		if (contentContainerElement) {
			contentContainerElement.removeEventListener('copy', contentCopyHandler);
		}
	});
	let compactionStatus = $derived($contextCompactions?.[messageId]);
	$effect(() => {
		if (history.messages) {
			const source = history.messages[messageId];
			if (source) {
				// Fast path for the fields that change most often while streaming.
				// Responses streams update output even when legacy content is unchanged.
				if (source !== messageSource) {
					messageSource = source;
					message = structuredClone($state.snapshot(source));
				} else if (
					message.content !== source.content ||
					message.done !== source.done ||
					message.output?.length !== source.output?.length
				) {
					message = structuredClone($state.snapshot(source));
				} else if (!equal(message, source)) {
					// Slow path: full comparison for infrequent changes (sources, annotations, status, etc.)
					message = structuredClone($state.snapshot(source));
				}
			}
		}
	});
	const model = $derived($models.find((m) => m.id === message.model));
	const capabilities = $derived(
		model?.info?.meta?.capabilities as { citations?: boolean; status_updates?: boolean } | undefined
	);
	const textDirection = $derived(
		($settings?.chatDirection ?? 'auto').toLowerCase() as 'auto' | 'ltr' | 'rtl'
	);
	let localizedModelName = $derived(
		formatModelNameWithProvider(
			model ? resolveLocalizedModelName(model, $i18n.language) : message.model,
			model,
			message.model
		)
	);
	let statusEntries = $derived(
		message?.statusHistory ?? [...(message?.status ? [message?.status] : [])]
	);
	let hasVisibleStatus = $derived(
		(capabilities?.status_updates ?? true) &&
			statusEntries.length > 0 &&
			!(statusEntries.at(-1)?.hidden ?? false)
	);
	let visibleResponseContent = $derived(
		getOutputText(message.output) || removeAllDetails(message.content ?? '')
	);
	let hasResponseContent = $derived(
		Boolean((message.content ?? '').trim() || message.output?.length)
	);
</script>

<DeleteConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete message?')}
	onConfirm={() => {
		deleteMessageHandler();
	}}
/>
{#key message.id}
	<div
		class=" flex w-full message-{message.id}"
		id="message-{message.id}"
		dir={textDirection}
		style="scroll-margin-top: 3rem;"
	>
		<div class={`shrink-0 ltr:mr-2 rtl:ml-2 hidden @lg:flex mt-0.5 `}>
			<ModelIcon
				modelId={model?.id ?? message.model}
				className={'size-7 rounded-full assistant-message-profile-image'}
			/>
		</div>
		<div class="flex-auto w-0 pl-1 relative">
			{#if !compactPreview}
				<Name>
					<Tooltip content={localizedModelName} placement="top-start">
						<span id="response-message-model-name" class="line-clamp-1 text-black dark:text-white">
							{localizedModelName}
						</span>
					</Tooltip>
				</Name>
			{/if}
			{#if message.contextSummary && !compactionStatus}
				<ContextCompactionLabel summary={message.contextSummary} {compactPreview} />
			{/if}
			<div>
				<div class="chat-{message.role} w-full min-w-full">
					<div>
						{#if capabilities?.status_updates ?? true}
							<StatusHistory statusHistory={message?.statusHistory} />
						{/if}
						{#if message.meta?.document_analysis}
							{#key message.meta.document_analysis.task_id}
								<DocumentAnalysisStatus
									receipt={message.meta.document_analysis}
									onResult={(task) => {
										const current = history.messages[messageId];
										if (current?.meta?.document_analysis?.task_id !== task.task_id) return;
										history.messages[messageId] = {
											...current,
											content: task.result ?? '',
											output: [],
											meta: {
												...current.meta,
												document_analysis: {
													...current.meta.document_analysis,
													status: task.status,
													phase: task.phase,
													progress: task.progress
												}
											}
										};
										history = { ...history };
									}}
								/>
							{/key}
						{/if}
						{#if message.meta?.resource_task_progress}
							<ResourceTaskProgress
								receipt={message.meta.resource_task_progress}
								{chatId}
								{messageId}
							/>
						{/if}
						{#if message?.files && message.files?.filter( (f) => ['image', 'file'].includes(f.type) ).length > 0}
							<div class="my-1 w-full flex overflow-x-auto gap-2 flex-wrap" dir={textDirection}>
								{#each message.files.filter((f) => ['image', 'file'].includes(f.type)) as file}
									<div>
										{#if file.type === 'image' || (file?.content_type ?? '').startsWith('image/')}
											<Image src={file.url} alt={file.name || $i18n.t('Generated Image')} />
										{:else}
											<FileItem
												item={file}
												url={file.url}
												name={file.name}
												type={file.type}
												size={file?.size}
												small={true}
											/>
										{/if}
									</div>
								{/each}
							</div>
						{/if}
						{#if !readOnly && message?.embeds && message.embeds.length > 0}
							<div
								class="my-1 w-full flex overflow-x-auto gap-2 flex-wrap"
								id={`${message.id}-embeds-container`}
							>
								{#each message.embeds as embed, idx}
									<div class="my-2 w-full" id={`${message.id}-embeds-${idx}`}>
										{#if typeof embed === 'object' && embed?.type === 'mcp_app'}
											{#key embed}<MCPApp app={embed} />{/key}
										{:else if typeof embed === 'string'}
											<FullHeightIframe
												src={embed}
												allowScripts={true}
												allowForms={$settings?.iframeSandboxAllowForms ?? true}
												allowSameOrigin={$settings?.iframeSandboxAllowSameOrigin ?? false}
												allowPopups={true}
											/>
										{/if}
									</div>
								{/each}
							</div>
						{/if}
						<ResponseMessageEditor
							{message}
							{edit}
							bind:editedContent
							bind:editedOutput
							bind:editTextAreaElement
							{editMessageConfirmHandler}
							{saveAsCopyHandler}
							{cancelEditMessage}
						/>
						<div
							bind:this={contentContainerElement}
							class="w-full flex flex-col relative {edit ? 'hidden' : ''}"
							id="response-content-container"
						>
							{#if hasResponseContent && message.error !== true}
								<!-- always show message contents even if there's an error -->
								<!-- unless message.error === true which is legacy error handling, where the error message is stored in message.content -->
								<ContentRenderer
									{history}
									id={`${chatId}-${message.id}`}
									{chatId}
									messageId={message.id}
									content={message.content}
									output={message.output}
									sources={message.sources}
									floatingButtons={message?.done &&
										!readOnly &&
										($settings?.showFloatingActionButtons ?? true)}
									save={(!readOnly && (!message.user_id || message.user_id === $user?.id)) ||
										(shareMode === 'continue' && message.user_id === $user?.id)}
									preview={!readOnly}
									{compactPreview}
									editCodeBlock={!readOnly && editCodeBlock}
									{topPadding}
									done={message?.done ?? false}
									allowEmbeds={!readOnly}
									{model}
									onTaskClick={async (e) => {
										console.log(e);
									}}
									{onToolCallResolved}
									onSourceClick={async (id) => {
										console.log(id);
										if (citationsElement) {
											citationsElement?.showSourceModal(id);
										}
									}}
									onSetInputText={(text) => {
										setInputText(text);
									}}
									onSave={({ raw, oldContent, newContent }) => {
										const sourceMessage = history.messages[message.id];
										if (sourceMessage.output?.length) {
											const updatedOutput = replaceOutputMessageText(
												sourceMessage.output,
												oldContent,
												newContent
											);
											if (updatedOutput !== sourceMessage.output) {
												sourceMessage.output = updatedOutput;
											} else {
												sourceMessage.content = sourceMessage.content.replace(raw, () =>
													raw.replace(oldContent, () => newContent)
												);
											}
										} else {
											sourceMessage.content = sourceMessage.content.replace(raw, () =>
												raw.replace(oldContent, () => newContent)
											);
										}
										updateChat();
									}}
								/>
							{/if}
							{#if compactionStatus}
								<ContextCompactionLabel status={compactionStatus} {compactPreview} />
							{/if}
							{#if !compactionStatus && !message.done && !message.error && (hasResponseContent || !hasVisibleStatus)}
								<div class="text-[0.9375rem] leading-relaxed">
									<span
										class="inline-block w-[0.125rem] h-3.5 bg-gray-400 dark:bg-gray-500 ml-0.5 animate-cursor-pulse align-text-bottom"
									></span>
								</div>
							{/if}
							{#if message?.error}
								<Error
									content={typeof message.error === 'object'
										? message.error.content
										: message.content}
								/>
							{/if}
							{#if (message?.sources || message?.citations) && (capabilities?.citations ?? true)}
								<Citations
									bind:this={citationsElement}
									id={message?.id}
									{chatId}
									sources={message?.sources ?? message?.citations}
									{readOnly}
								/>
							{/if}
							{#if message.code_executions}
								<CodeExecutions codeExecutions={message.code_executions} />
							{/if}
						</div>
					</div>
				</div>
				{#if compactPreview && message.timestamp}
					<div class="mt-0.5 flex justify-start whitespace-nowrap text-gray-600 dark:text-gray-500">
						<Tooltip
							className="flex self-center"
							content={formatMessageTimestampFull(message.timestamp * 1000, $i18n.language)}
							placement="bottom"
						>
							<time
								datetime={new Date(message.timestamp * 1000).toISOString()}
								class="ml-1 shrink-0 whitespace-nowrap text-[0.6875rem] tabular-nums text-gray-400 dark:text-gray-600 select-none"
							>
								{formatMessageTimestamp(message.timestamp * 1000, $i18n.language)}
							</time>
						</Tooltip>
					</div>
				{:else if !edit}
					<ResponseActionBar
						{message}
						{siblings}
						{gotoMessage}
						{showPreviousMessage}
						{showNextMessage}
						{continueResponse}
						{regenerateResponse}
						{forkHandler}
						{isLastMessage}
						{readOnly}
						{shareMode}
						{allowDelete}
						bind:buttonsContainerElement
						bind:showDeleteConfirm
						bind:messageIndexEdit
						{copyToClipboard}
						{editMessageHandler}
						{deleteMessageHandler}
						{visibleResponseContent}
					/>
					{#if (isLastMessage || ($settings?.keepFollowUpPrompts ?? false)) && message.done && !readOnly && (message?.followUps ?? []).length > 0}
						<div class="my-2.5" in:fade={{ duration: 100 }}>
							<FollowUps
								followUps={message?.followUps}
								onClick={(prompt) => {
									if ($settings?.insertFollowUpPrompt ?? false) {
										// Insert the follow-up prompt into the input box
										setInputText(prompt);
									} else {
										// Submit the follow-up prompt directly
										submitMessage(message?.id, prompt);
									}
								}}
							/>
						</div>
					{/if}
				{/if}
			</div>
		</div>
	</div>
{/key}
