<script lang="ts">
	import { getContext, setContext, onMount, tick, untrack } from 'svelte';
	import { v4 as uuidv4 } from 'uuid';
	import {
		socket,
		user,
		openTemporaryChatIds,
		models,
		settings,
		config,
		toolServers
	} from '$lib/stores';
	import { createTemporaryChatId } from '$lib/utils/chatId';
	import { cloneSnapshot } from '$lib/utils/clone.svelte';
	import { generateOpenAIChatCompletion, getErrorMessage } from '$lib/apis/openai';
	import { resumeTemporaryChat, stopTasksByChatId } from '$lib/apis/tasks';
	import { applyResponseStreamEvent } from '../Messages/structuredOutput';
	import Messages from '../Messages.svelte';
	import MessageInput from '../MessageInput.svelte';
	import Modal from '$lib/components/common/Modal.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import ElicitationDialog from '../ElicitationDialog.svelte';
	import A2UISurface from '../A2UI/A2UISurface.svelte';
	import { createA2UISurfaceRegistry } from '../A2UI/surfaceStore';
	import {
		formatA2UIActionMessage,
		isForbiddenA2UIAction,
		parseA2UIPayload
	} from '../A2UI/parser';
	import {
		A2UI_CONTEXT_KEY,
		type A2UIContextValue,
		type A2UIUserActionEvent
	} from '../A2UI/types';
	import {
		formatHitlToolName,
		isMandatoryConfirmToolCall,
		summarizeToolArguments,
		type HITLConfirmationItem
	} from '../hitlDock';
	import { isRasterImageContentType } from '$lib/utils/image';
	import { ChatSessionState, setChatSessionContext } from '../chatSessionState.svelte';

	interface SideChatProps {
		initialPrompt?: string;
		history: any;
		modelId: string;
		systemPrompt?: string;
	}

	let {
		initialPrompt = '',
		history,
		modelId,
		systemPrompt = ''
	}: SideChatProps = $props();

	const i18n = getContext<any>('i18n');

	const session = setChatSessionContext(
		new ChatSessionState({
			selectedModels: [untrack(() => modelId)],
			params: { ...($settings?.params ?? {}) }
		})
	);

	// Snapshot the active branch once; later parent edits and streaming stay in the parent.
	const context = (() => {
		const branch: any[] = [];
		let current = history?.currentId;
		const seen = new Set<string>();
		while (current && !seen.has(current) && history.messages[current]) {
			seen.add(current);
			const message = history.messages[current];
			branch.unshift(message);
			current = message.parentId;
		}
		while (branch.at(-1)?.role === 'assistant' && !branch.at(-1)?.done) branch.pop();
		return cloneSnapshot(
			branch.map(({ id, role, content, output, files, contextSummary }) => ({
				id,
				role,
				files,
				contextSummary,
				...(output?.length && role === 'assistant' ? { output } : { content: content ?? '' })
			}))
		);
	})();

	const system = untrack(() => systemPrompt);
	const inputId = `side-chat-input-${uuidv4()}`;
	const messagesContainerId = `${inputId}-messages`;

	let id = $state('');
	let messages = $state<any[]>([]);
	let error = $state('');
	let busy = $state(false);
	let disposed = false;
	let request: Promise<any> | null = null;
	let scroller = $state<HTMLDivElement | null>(null);
	let interactions = $state<
		{ id: string; type: string; data: any; callback: (value: any) => void }[]
	>([]);
	let showA2UIModal = $state(false);
	let expandedA2UI = $state<{ surfaceId: string; title?: string } | null>(null);

	const a2uiRegistry = createA2UISurfaceRegistry();
	let lastSideA2UISignature = '';

	const sideChatAllowed = $derived(
		$user?.role === 'admin' ||
			($user?.role === 'user' &&
				($user.permissions?.chat?.temporary ?? true) &&
				($user.permissions?.chat?.side_chat ?? false))
	);
	const sideModelId = $derived(session.atSelectedModel?.id ?? session.selectedModels[0]);
	const toolApprovalMode = $derived(
		(session.params.tool_approval_mode ?? $settings.params?.tool_approval_mode) === 'ask'
			? 'ask'
			: 'full'
	);
	const interaction = $derived(interactions[0]);

	const resolveInteraction = (pending: typeof interaction, value: any) => {
		if (!pending || !interactions.includes(pending)) return;
		interactions = interactions.filter((item) => item !== pending);
		pending.callback(value);
	};

	const cancelInteractions = () => {
		for (const pending of interactions) {
			resolveInteraction(pending, { status: 'cancelled', answers: {} });
		}
	};

	const normalizeSideInputOptions = (
		rawOptions: unknown
	): Array<{ label: string; value: string }> | undefined => {
		if (!Array.isArray(rawOptions) || rawOptions.length === 0) return undefined;
		const normalized = rawOptions
			.map((opt) => {
				if (typeof opt === 'string') return { label: opt, value: opt };
				if (opt && typeof opt === 'object' && 'value' in opt) {
					const val = String((opt as any).value ?? '');
					return { label: String((opt as any).label ?? val), value: val };
				}
				return null;
			})
			.filter((opt): opt is { label: string; value: string } => opt !== null);
		return normalized.length > 0 ? normalized : undefined;
	};

	const approveAlwaysInSideChat = (pending: (typeof interactions)[number]) => {
		session.params = { ...session.params, tool_approval_mode: 'full' };
		resolveInteraction(pending, true);
		for (const item of [...interactions]) {
			const tc = item.data?.tool_call;
			if (tc && !isMandatoryConfirmToolCall(tc)) {
				resolveInteraction(item, true);
			}
		}
	};

	const askUser = $derived({
		id: interaction?.id,
		show: interaction?.type === 'request:user_input',
		questions: interaction?.data?.questions ?? [],
		allowOther: interaction?.data?.allow_other ?? true,
		timeoutMs: interaction?.data?.timeout_ms ?? null,
		onConfirm: (value: any) => resolveInteraction(interaction, value),
		onCancel: () => resolveInteraction(interaction, { status: 'cancelled', answers: {} })
	});

	const sideHitlConfirmation = $derived.by((): HITLConfirmationItem | null => {
		const pending = interaction;
		if (!pending || (pending.type !== 'confirmation' && pending.type !== 'input')) {
			return null;
		}
		const queueTotal = Math.max(
			1,
			interactions.filter((item) => item.type === 'confirmation' || item.type === 'input').length
		);
		if (pending.data?.tool_call) {
			const tc = pending.data.tool_call;
			const toolName = String(tc?.name ?? 'tool');
			const isMandatory = isMandatoryConfirmToolCall(tc);
			return {
				id: `side:${pending.id}`,
				kind: 'tool_approval',
				source: 'socket',
				callId: String(tc?.call_id ?? tc?.id ?? pending.id),
				toolName,
				displayName: formatHitlToolName(toolName),
				rawArguments: tc?.arguments,
				argSummaryRows: summarizeToolArguments(toolName, tc?.arguments),
				workspaceBatchPreview: tc?.workspace_batch_preview ?? null,
				allowChatWideApproval:
					!isMandatory && Boolean($config?.features?.enable_tool_permissions),
				queueIndex: 0,
				queueTotal,
				onAllowOnce: () => resolveInteraction(pending, true),
				onAllowAlwaysInChat: () => approveAlwaysInSideChat(pending),
				onDeny: (reason?: string) =>
					resolveInteraction(pending, reason ? { approved: false, reason } : false)
			};
		}
		if (pending.type === 'confirmation') {
			return {
				id: `side:${pending.id}`,
				kind: 'confirmation',
				title: pending.data?.title ?? $i18n.t('Confirm'),
				message: pending.data?.message ?? '',
				queueIndex: 0,
				queueTotal,
				onConfirm: () => resolveInteraction(pending, true),
				onCancel: () => resolveInteraction(pending, false)
			};
		}
		return {
			id: `side:${pending.id}`,
			kind: 'input',
			title: pending.data?.title ?? $i18n.t('Input'),
			message: pending.data?.message ?? '',
			placeholder: pending.data?.placeholder ?? '',
			value: pending.data?.value ?? '',
			inputType: pending.data?.input?.type ?? pending.data?.type ?? '',
			options: normalizeSideInputOptions(pending.data?.input?.options ?? pending.data?.options),
			queueIndex: 0,
			queueTotal,
			onConfirm: (value: string) => resolveInteraction(pending, value),
			onCancel: () => resolveInteraction(pending, false)
		};
	});

	const extractSideA2UIPayloads = (
		list: any[]
	): Array<{ surfaceId?: string; messages: unknown[] }> => {
		const payloads: Array<{ surfaceId?: string; messages: unknown[] }> = [];
		for (const msg of list) {
			const output = Array.isArray(msg?.output) ? msg.output : [];
			for (const item of output) {
				const rawEmbeds = item?.embeds;
				if (!rawEmbeds) continue;
				const embedList = Array.isArray(rawEmbeds) ? rawEmbeds : [rawEmbeds];
				for (const embed of embedList) {
					if (embed && typeof embed === 'object' && embed.type === 'a2ui') {
						const embedMessages = Array.isArray(embed.messages)
							? embed.messages
							: embed.messages
								? [embed.messages]
								: [];
						if (embedMessages.length > 0) {
							payloads.push({
								surfaceId:
									typeof embed.surfaceId === 'string'
										? embed.surfaceId
										: typeof embed.surface_id === 'string'
											? embed.surface_id
											: undefined,
								messages: embedMessages
							});
						}
					}
				}
			}
		}
		return payloads;
	};

	$effect(() => {
		const payloads = extractSideA2UIPayloads([...context, ...messages]);
		let signature = '';
		if (payloads.length > 0) {
			try {
				signature = JSON.stringify(payloads);
			} catch {
				signature = String(payloads.length);
			}
		}
		if (signature !== lastSideA2UISignature) {
			lastSideA2UISignature = signature;
			a2uiRegistry.reconcileFromMessagePayloads(payloads);
		}
	});

	$effect(() => {
		session.history = {
			currentId: messages.at(-1)?.id ?? null,
			messages: Object.fromEntries(messages.map((message) => [message.id, message]))
		};
	});

	setContext<A2UIContextValue>(A2UI_CONTEXT_KEY, {
		get chatId() {
			return id;
		},
		registry: a2uiRegistry,
		get readOnly() {
			return !sideChatAllowed;
		},
		get disabled() {
			return busy;
		},
		onAction: (event: A2UIUserActionEvent) => {
			if (!sideChatAllowed || busy) return;
			if (isForbiddenA2UIAction(event.name)) return;
			const formatted = formatA2UIActionMessage(event).trim();
			if (!formatted) return;
			void send(formatted);
		},
		expandSurface: (surfaceId: string, title?: string) => {
			expandedA2UI = { surfaceId, title };
			showA2UIModal = true;
		}
	});

	const scroll = async () => {
		await tick();
		if (session.autoScroll) scroller?.scrollTo({ top: scroller.scrollHeight });
	};

	const receive = (event: any, callback?: (value: any) => void) => {
		if (!id || event.chat_id !== id) return;
		const { type, data } = event.data ?? {};
		if (type === 'context_compaction') {
			const checkpoint = [...context, ...messages].find(
				(message) => message.id === data.checkpoint_message_id
			);
			if (checkpoint && data.context_summary) checkpoint.contextSummary = data.context_summary;
			return;
		}
		if (type === 'ui/a2ui_surface') {
			const payload = data ?? event?.data;
			if (payload) {
				const parsed = parseA2UIPayload(
					payload.surfaceId || payload.surface_id
						? {
								surfaceId: payload.surfaceId ?? payload.surface_id,
								messages: Array.isArray(payload.messages) ? payload.messages : [payload]
							}
						: (payload.messages ?? payload)
				);
				if (parsed.messages.length > 0) {
					a2uiRegistry.ingestMessages(parsed.messages);
				}
			}
			return;
		}
		if (type === 'request:interaction:done') {
			interactions = interactions.filter((item) => item.id !== data.interaction_id);
			return;
		}
		if (
			callback &&
			['request:user_input', 'request:elicitation', 'confirmation', 'input'].includes(type)
		) {
			if (!sideChatAllowed) callback({ status: 'cancelled', answers: {} });
			else if (
				data?.tool_call &&
				toolApprovalMode === 'full' &&
				!isMandatoryConfirmToolCall(data.tool_call)
			)
				callback(true);
			else
				interactions = [
					...interactions,
					{ id: data.interaction_id ?? uuidv4(), type, data, callback }
				];
			return;
		}
		const message = messages.find((m) => m.id === event.message_id);
		if (!message) return;
		if (type === 'response:completion') {
			message.output = applyResponseStreamEvent(message.output, data);
		} else if (type === 'chat:completion') {
			if (data.output) message.output = data.output;
			else if (data.content !== undefined) message.content = data.content;
			if (data.done) {
				message.done = true;
				busy = false;
			}
		} else if (type === 'chat:message:error') {
			error = getErrorMessage(data.error);
			message.done = true;
			busy = false;
		} else if (type === 'status') {
			message.statusHistory = [...(message.statusHistory ?? []), data];
		} else if (type === 'source' || type === 'citation') {
			message.sources = [...(message.sources ?? []), data];
		} else if (type === 'chat:message:files' || type === 'files') {
			message.files = [...(message.files ?? []), ...data.files];
		} else if (type === 'chat:message' || type === 'replace') {
			message.content = data.content;
		} else if (type === 'chat:message:delta' || type === 'message') {
			message.content += data.content;
		} else if (type === 'chat:tasks:cancel') {
			cancelInteractions();
			if (data.output) message.output = data.output;
			message.done = true;
			busy = false;
		}
		messages = [...messages];
		void scroll();
	};

	const reconnect = async () => {
		if (!sideChatAllowed || !id || !$socket?.id) return;
		try {
			const result = await resumeTemporaryChat(localStorage.token, id, $socket.id);
			if (disposed || !sideChatAllowed) return;
			for (const stream of result.streams) {
				const message = messages.find((m) => m.id === stream.message_id);
				if (message && !message.done) message.output = stream.output;
			}

			if (busy && !result.task_ids.length) {
				busy = false;
				error = $i18n.t('Connection lost. Please retry.');
				messages.forEach((m) => {
					m.done = true;
				});
			}
			messages = [...messages];
		} catch (err) {
			error = getErrorMessage(err);
			busy = false;
			messages = messages.map((message) => ({ ...message, done: true }));
		}
	};

	const send = async (overridePrompt?: string) => {
		if (!sideChatAllowed) return;
		const isActionSubmission = overridePrompt !== undefined;
		const question = (isActionSubmission ? overridePrompt : session.prompt).trim();
		const submittedFiles = isActionSubmission ? [] : [...session.files];
		if ((!question && !submittedFiles.length) || busy) return;
		if (!session.atSelectedModel && session.selectedModels.length !== 1) {
			error = $i18n.t('Select only one model');
			return;
		}
		if (
			!isActionSubmission &&
			session.files.some((file) => file.status === 'uploading' || file.status === 'error')
		) {
			error = $i18n.t('Please wait for files to finish uploading.');
			return;
		}
		if (!$socket?.connected || !sideModelId) {
			error = $i18n.t('Connect and select a model first.');
			return;
		}
		error = '';
		if (!id) {
			id = createTemporaryChatId($socket.id);
			openTemporaryChatIds.update((ids) => new Set([...ids, id]));
		}
		await tick();
		if (!sideChatAllowed) return;
		if (
			(!isActionSubmission && !(await session.composer.uploadPendingFiles(id))) ||
			busy ||
			!sideChatAllowed
		) {
			return;
		}

		const userMessage = {
			id: uuidv4(),
			parentId: messages.at(-1)?.id ?? null,
			childrenIds: [] as string[],
			role: 'user',
			content: question,
			files: isActionSubmission ? [] : [...session.files],
			done: true,
			timestamp: Math.floor(Date.now() / 1000),
			models: [sideModelId]
		};
		const answer = {
			id: uuidv4(),
			parentId: userMessage.id,
			childrenIds: [] as string[],
			role: 'assistant',
			content: '',
			output: [],
			done: false,
			timestamp: Math.floor(Date.now() / 1000),
			model: sideModelId
		};
		userMessage.childrenIds.push(answer.id);
		if (messages.length) messages.at(-1).childrenIds.push(userMessage.id);

		const conversation = [...context, ...messages, userMessage].map((message) => {
			if (message.role === 'assistant' && message.output?.length) {
				return {
					id: message.id,
					role: message.role,
					output: message.output,
					contextSummary: message.contextSummary
				};
			}
			const images = (message.files ?? []).filter(
				(file: any) => file.type === 'image' || isRasterImageContentType(file.content_type)
			);
			return {
				id: message.id,
				role: message.role,
				contextSummary: message.contextSummary,
				content: images.length
					? [
							{ type: 'text', text: message.content ?? '' },
							...images.map((file: any) => ({ type: 'image_url', image_url: { url: file.url } }))
						]
					: message.content
			};
		});
		const requestFiles = [...context, ...messages, userMessage].flatMap(
			(message) => message.files ?? []
		);
		const directServers = session.selectedToolIds
			.filter((toolId) => toolId.startsWith('direct_server:'))
			.map((toolId) => toolId.slice('direct_server:'.length));

		messages = [...messages, userMessage, answer];
		if (!isActionSubmission) {
			session.prompt = '';
			session.files = [];
			session.composer.setText('');
		}
		session.autoScroll = true;
		busy = true;
		void scroll();

		request = generateOpenAIChatCompletion(localStorage.token, {
			model: sideModelId,
			model_item: $models.find((model) => model.id === sideModelId),
			stream: true,
			chat_id: id,
			session_id: $socket.id,
			id: answer.id,
			user_message: userMessage,
			params: { ...session.params, tool_approval_mode: toolApprovalMode },
			files: requestFiles,
			tool_ids: session.selectedToolIds.filter((toolId) => !toolId.startsWith('direct_server:')),
			skill_ids: session.selectedSkillIds,
			tool_servers: $config?.features?.enable_tool_servers
				? [
						...($toolServers ?? []).filter(
							(server: any, index) =>
								directServers.includes(String(index)) || directServers.includes(server.id)
						)
					]
				: [],
			features: {
				web_search: session.webSearchEnabled,
				code_interpreter: session.codeInterpreterEnabled,
				memory: $settings.memory ?? $config?.features?.enable_memories ?? false
			},
			messages: [
				...(system ? [{ role: 'system', content: system }] : []),
				{
					role: 'system',
					content:
						'This is a separate side conversation. Earlier messages are reference context only. Answer the side question; do not continue the parent task.'
				},
				...conversation
			]
		});
		try {
			const result = await request;
			if (result?.error) throw result.error;
		} catch (err) {
			error = getErrorMessage(err);
			answer.done = true;
			busy = false;
			messages = [...messages];
		} finally {
			request = null;
		}
	};

	const stop = async () => {
		cancelInteractions();
		await request?.catch(() => {});
		if (!id) return;
		try {
			await stopTasksByChatId(localStorage.token, id);
			busy = false;
			messages.forEach((m) => {
				m.done = true;
			});
			messages = [...messages];
		} catch (err) {
			if (!disposed) error = getErrorMessage(err);
		}
	};

	$effect(() => {
		if (!sideChatAllowed) {
			cancelInteractions();
			if (busy) void stop();
		}
	});

	onMount(() => {
		const connection = $socket;
		connection?.on('events', receive);
		connection?.on('connect', reconnect);
		connection?.on('disconnect', cancelInteractions);
		void tick().then(() => {
			if (disposed) return;
			if (sideChatAllowed && initialPrompt) {
				session.prompt = initialPrompt;
				session.composer.setText(initialPrompt);
				void send();
			}
			session.composer.focus();
		});
		return () => {
			disposed = true;
			connection?.off('events', receive);
			connection?.off('connect', reconnect);
			connection?.off('disconnect', cancelInteractions);
			cancelInteractions();
			if (id) {
				void stop();
				openTemporaryChatIds.update((ids) => {
					const next = new Set(ids);
					next.delete(id);
					return next;
				});
			}
		};
	});
</script>

<div
	id={`${inputId}-pane`}
	class="flex h-full min-h-0 min-w-0 w-full flex-col @container overflow-hidden"
>
	<div
		id={messagesContainerId}
		bind:this={scroller}
		class="flex-1 min-h-0 overflow-y-auto pb-2.5 scrollbar-hidden"
		onscroll={() => {
			if (!scroller) return;
			session.autoScroll = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 50;
		}}
	>
		{#if messages.length}
			<Messages
				className="flex pt-4"
				chatId={id}
				history={session.history}
				selectedModels={[sideModelId]}
				prompt={session.prompt}
				atSelectedModel={undefined}
				readOnly
				forkHandler={null}
				shareMode={null}
				sendMessage={() => {}}
				continueResponse={() => {}}
				regenerateResponse={() => {}}
				mergeResponses={() => {}}
				allowDelete={false}
				editCodeBlock={false}
				autoScroll={session.autoScroll}
				{messagesContainerId}
			/>
		{:else}
			<div class="flex h-full items-center justify-center px-6">
				<div class="max-w-56 text-center">
					<p class="text-sm font-normal text-gray-600 dark:text-gray-300">
						{$i18n.t('Temporary chat')}
					</p>
					<p class="mt-1.5 text-xs leading-relaxed text-gray-400 dark:text-gray-500">
						{$i18n.t('Messages disappear when you close this tab.')}
					</p>
				</div>
			</div>
		{/if}
	</div>
	<div class="shrink-0 pb-2 z-10">
		{#if error}<p role="alert" class="px-4 py-2 text-xs text-gray-500 dark:text-gray-400">
				{error}
			</p>{/if}
		{#if sideChatAllowed}
			<MessageInput
				chatId={id}
				multipleModels={false}
				{toolApprovalMode}
				onToolApprovalModeChange={(mode: string) => {
					session.params = { ...session.params, tool_approval_mode: mode };
				}}
				{askUser}
				hitlConfirmation={sideHitlConfirmation}
				dropzoneId={`${inputId}-pane`}
				{inputId}
				{messagesContainerId}
				temporary={true}
				embedded
				generating={busy}
				stopResponse={stop}
				createMessagePair={() => {}}
				onSubmit={() => void send()}
			/>
		{:else}
			<p role="status" class="px-4 py-2 text-xs text-gray-500">
				{$i18n.t('You do not have permission to use side chat.')}
			</p>
		{/if}
	</div>
</div>

{#if interaction?.type === 'request:elicitation'}
	{#key interaction.id}
		{@const pending = interaction}
		<ElicitationDialog
			data={pending.data}
			onResponse={(value) => resolveInteraction(pending, value)}
		/>
	{/key}
{/if}

<Modal
	bind:show={showA2UIModal}
	size="2xl"
	ariaLabel={expandedA2UI?.title || $i18n.t('Interactive View')}
	className="bg-white dark:bg-gray-900 rounded-2xl overflow-hidden"
>
	<div class="flex max-h-[85dvh] flex-col">
		<div
			class="flex items-center justify-between border-b border-gray-200/80 px-4 py-3 shrink-0 dark:border-white/[0.08]"
		>
			<h2 class="truncate text-sm font-medium text-gray-800 dark:text-gray-100">
				{expandedA2UI?.title || $i18n.t('Interactive View')}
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
		{#if expandedA2UI}
			<div class="flex-1 min-h-0 overflow-y-auto p-4">
				<A2UISurface
					surfaceId={expandedA2UI.surfaceId}
					title={expandedA2UI.title}
					expanded={true}
				/>
			</div>
		{/if}
	</div>
</Modal>
