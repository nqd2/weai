<script lang="ts">
	import { estimateContextUsage, captureUsageCheckpoint } from '$lib/utils/contextUsage';
	import { cloneSnapshot } from '$lib/utils/clone.svelte';
	import { v4 as uuidv4 } from 'uuid';
	import { toast } from 'svelte-sonner';
	import { getContext, setContext, onDestroy, onMount, tick, untrack, type Snippet } from 'svelte';
	import { fade } from 'svelte/transition';
	import { afterNavigate, goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { get, writable, type Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import equal from 'fast-deep-equal';

	import { createChatRequestLifecycle } from './chatRequestLifecycle';
	import { applyChatCompletionEvent } from './chatCompletionEventReducer';
	import { evaluateChatSubmission } from './chatSubmissionGate';
	import { executeChatSubmission } from './chatSubmissionExecutor';
	import { createChatRequestQueueController } from './chatRequestQueueController';
	import { buildChatRequestFiles, hasDriveFileAttachment } from './chatResourceManifest';
	import { buildChatRequestMessages } from './chatRequestMessages';
	import { workspaceToolIds, restoredOAuthToolIds } from '$lib/utils/google-workspace-tools';
	import { buildChatRequestToolRouting } from './chatRequestToolRouting';
	import {
		buildChatRequestFeatures,
		buildChatRequestPayload,
		normalizeStopTokens
	} from './chatRequestPayload';
	import { applyChatRequestFailure, applyOpenAIResponseError } from './chatRequestFailure';
	import {
		handleChatCompletionResponse,
		shouldReloadChatAfterCompletion
	} from './chatCompletionResponseHandler';
	import { adoptChatResponse } from './chatResponseAdoption';
	import { handleChatMessageAuxiliaryEvent } from './chatMessageAuxiliaryEvents';
	import { handleChatMessageError, handleChatTaskCancellation } from './chatStreamTaskEvents';
	import { mergeChatHistoryMessages } from './chatHistoryMerge';
	import { recoverChatSnapshot } from './chatSnapshotRecovery';
	import { reconcileLoadedChatTasks } from './chatLoadTaskReconciliation';
	import { reduceChatMessageEvent } from './chatMessageEventReducer';
	import { createChatInteractionQueue, type ChatInteraction } from './chatInteractionQueue';
	import { handleChatToolInteractionEvent } from './chatInteractionEventHandler';
	import { findPendingAskUser, messageHasPendingAskUser } from './chatPendingInteraction';
	import { findPendingToolApproval, findPendingToolApprovalDetails } from './chatToolApproval';
	import { isMandatoryConfirmToolCall } from './hitlDock';
	import { createToolApprovalModeHandler } from './chatToolApprovalMode';
	import { createChatTaskLifecycle } from './chatTaskLifecycle';
	import {
		createChatDraftController,
		prepareChatInputDraft,
		prepareOAuthChatInputDraft
	} from './chatDraftController';
	import { fetchAndUploadDriveFile } from './chatDriveUpload';
	import { createManualContextCompactionController } from './chatManualCompaction';
	import { syncChatRoom as syncChatRoomWithController } from './chatSocketRoomSynchronizer';
	import { insertSubmittedUserMessage } from './chatMessageSubmission';
	import { createChatCommandController } from './chatCommandController';
	import { handleChatInteractionDialogEvent } from './chatInteractionDialogHandler';

	import {
		ChatSessionState,
		setChatSessionContext,
		type ChatHistory
	} from './chatSessionState.svelte';
	import { getChatVariablesForm } from './chatVariablesHelper';
	import {
		createA2UIActionHandler,
		extractChronologicalA2UIPayloads,
		ingestA2UISurfaceEvent
	} from './chatA2UIController';
	import {
		buildSavedAskUserPrompt,
		buildSocketAskUserPrompt,
		createGenericConfirmController,
		normalizeGenericInputOptions,
		selectActiveHitlConfirmation,
		type GenericConfirmEntry
	} from './chatHitlController';
	import {
		createTypingPresenceController,
		createWindowPromptMessageHandler,
		type TypingUser
	} from './chatSocketController';
	import {
		computeModelBaseDefaults,
		mergeTrackedFiles,
		normalizeChatSelectedModels,
		parseRestoredChatInput,
		partitionPendingOAuthTools,
		type PendingOAuthTool
	} from './chatLoaderController';
	import {
		buildAssistantResponseEntries,
		collectTrackedChatFiles
	} from './chatSubmissionOrchestrator';

	import { WEAI_BASE_URL } from '$lib/constants';
	import {
		chatId,
		config,
		type Model,
		models,
		tags as allTags,
		settings,
		showSidebar,
		WEAI_NAME,
		user,
		socket,
		showTabs,
		sideChatRequest,
		temporaryChatEnabled,
		mobile,
		chatTitle,
		showArtifacts,
		artifactContents,
		tools,
		skills,
		toolServers,
		selectedFolder,
		chatRequestQueues
	} from '$lib/stores';
	import { refreshChatList, refreshFolderChatLists } from '$lib/stores/chatList';
	import { documentViewerOpen } from '$lib/stores/documentViewerDock';
	import { convertMessagesToHistory, createMessagesList, getDeepestChildId, sanitizeHistory } from '$lib/utils/history';
	import { copyToClipboard } from '$lib/utils/clipboard';
	import { getPromptVariables } from '$lib/utils/promptVariables';
	import { processDetails, removeAllDetails, getCodeBlockContents } from '$lib/utils/markdown';
	import { getUsageTokenCount } from '$lib/utils/tokens';
	import { isRasterImageContentType } from '$lib/utils/image';
	import { createTemporaryChatId, isTemporaryChatId } from '$lib/utils/chatId';
	import { resumeTemporaryChat, stopTask, stopTasksByChatId, getTaskIdsByChatId } from '$lib/apis/tasks';
	import { generateMoACompletion } from '$lib/apis/generators';
	import { applyResponseStreamEvent, getOutputText } from './Messages/structuredOutput';
	import {
		archiveChatById,
		compactChatById,
		createNewChat,
		deleteChatById,
		forkChatById,
		getChatById,
		importChats,
		resolveChatMessageToolCall,
		updateChatById,
		updateChatParams,
		updateChatFolderIdById
	} from '$lib/apis/chats/crud';
	import { getAllTags, getTagsById } from '$lib/apis/chats/tags';
	import { generateOpenAIChatCompletion, getErrorMessage } from '$lib/apis/openai';
	import { processUrl } from '$lib/apis/retrieval';
	import { getAndUpdateUserLocation, getUserInfoById, updateUserSettings } from '$lib/apis/users';
	import { getTools } from '$lib/apis/tools';
	import { getSkills } from '$lib/apis/skills';
	import { uploadFile } from '$lib/apis/files';
	import { createOpenAITextStream } from '$lib/apis/streaming';
	import { initiateOAuthRedirect } from '$lib/apis/configs';

	import Messages from '$lib/components/chat/Messages.svelte';
	import DocumentChangeReview from '$lib/components/chat/DocumentChangeReview.svelte';
	import Navbar from '$lib/components/chat/Navbar.svelte';
	import ChatTabs from './ChatTabs.svelte';
	import FilesOverlay from './MessageInput/FilesOverlay.svelte';
	import Spinner from '../common/Spinner.svelte';
	import { isEmbedWindow } from '../common/FullHeightIframe.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import XMark from '../icons/XMark.svelte';
	import EmbeddedChatHistoryDropdown from './EmbeddedChatHistoryDropdown.svelte';
	import ChatModals from './ChatModals.svelte';
	import ChatComposerHost from './ChatComposerHost.svelte';
	import { createA2UISurfaceRegistry, expandedA2UISurface } from './A2UI/surfaceStore';
	import { A2UI_CONTEXT_KEY, type A2UIContextValue } from './A2UI/types';

	const i18n: Writable<i18nType> = getContext('i18n');

	interface ChatProps {
		chatIdProp?: string;
		embedded?: boolean;
		embeddedTitle?: string;
		embeddedChats?: any[];
		embeddedDraftKey?: string;
		suggestedPrompts?: string[];
		selectedText?: string;
		notePageId?: string;
		noteFiles?: any[];
		onBeforeNoteSubmit?: (() => Promise<void>) | null;
		onCloseEmbedded?: (() => void) | null;
		onNewEmbeddedChat?: (() => void | Promise<void>) | null;
		onCreateEmbeddedChat?: (() => any | Promise<any>) | null;
		onSelectEmbeddedChat?: ((chatId: string) => void | Promise<void>) | null;
		onDeleteEmbeddedChat?: ((chatId: string) => void | Promise<void>) | null;
		onEmbeddedChatTitle?: ((chatId: string, title: string) => void | Promise<void>) | null;
	}

	let {
		chatIdProp = '',
		embedded = false,
		embeddedTitle = '',
		embeddedChats = [],
		embeddedDraftKey = '',
		suggestedPrompts = [],
		selectedText = '',
		notePageId = '',
		noteFiles = [],
		onBeforeNoteSubmit = null,
		onCloseEmbedded = null,
		onNewEmbeddedChat = null,
		onCreateEmbeddedChat = null,
		onSelectEmbeddedChat = null,
		onDeleteEmbeddedChat = null,
		onEmbeddedChatTitle = null
	}: ChatProps = $props();

	const session = setChatSessionContext(new ChatSessionState());

	let loading = $state(true);
	let lastScrollTop = 0;
	let isNearTop = $state(true);
	let processing = $state('');
	let messagesContainerElement = $state<HTMLDivElement | null>(null);
	let messagesRef = $state<Messages | undefined>(undefined);
	let navbarElement = $state<Navbar | undefined>(undefined);

	let pendingUrlActions = $state<{ urls: string[] } | null>(null);
	let genericConfirmQueue = $state<GenericConfirmEntry[]>([]);
	const genericConfirmController = createGenericConfirmController((queue) => {
		genericConfirmQueue = queue;
	});

	let browserInteractions = $state<ChatInteraction[]>([]);
	const browserInteractionQueue = createChatInteractionQueue<ChatInteraction>((interactions) => {
		browserInteractions = interactions;
	});
	let browserApprovalMode: string | null = null;
	const browserInteraction = $derived(browserInteractions[0]);

	const resolveBrowserInteraction = (interaction: ChatInteraction, value: any) => {
		browserInteractionQueue.resolve(interaction, value);
	};
	const cancelBrowserInteractions = () => {
		browserApprovalMode = null;
		browserInteractionQueue.resolveAll({ status: 'cancelled', answers: {} });
		genericConfirmController.cancelAll();
	};

	let serverContextUsage = $state<any>(null);
	let pendingOAuthTools = $state<PendingOAuthTool[]>([]);
	let webSearchConfirmed = false;
	let pendingWebSearchPrompt: string | null = null;
	let showWebSearchConfirm = $state(false);
	let showDeleteConfirm = $state(false);
	let generating = $state(false);
	let generationController: AbortController | null = null;
	let chat = $state<any>(null);
	let tags = $state<any[]>([]);
	let cloning = $state(false);
	let chatOwner = $state<any>(null);
	let resolvingSavedToolCallId = $state<string | null>(null);

	let liveParticipants = $state<TypingUser[]>([]);
	let typingUsers = $state<TypingUser[]>([]);
	let joinedChatId = '';
	let loadedChatIdProp = '';
	let currentDraftKey = '';
	let autoEnabledDriveMcpForChatId = '';
	let defaultsModelIds: string[] = [];
	let modelDefaults: Record<string, any> | null = null;
	let settingDefaults: Promise<void> | null = null;
	let compactionChatId = '';
	let a2uiChatId = '';
	let lastA2UIEmbedSignature = '';
	let revealedSearchMessage = '';
	let saveControlsTimer: ReturnType<typeof setTimeout> | undefined;
	let scrollRAF: number | null = null;
	let contentsRAF: ReturnType<typeof setTimeout> | null = null;
	let chatRefresh: {
		id: string;
		connectionId: string | undefined;
		signal: AbortSignal;
		promise: Promise<void>;
	} | null = null;

	let fullWidthTabs = $state(false);
	let mainChatActive = $state(false);
	let tabTitleEditor = $state<Snippet | undefined>(undefined);
	let tabActions = $state<Snippet | undefined>(undefined);

	const contextCompactions = writable<Record<string, 'in_progress' | { error: string }>>({});
	setContext('contextCompactions', contextCompactions);

	const chatTaskLifecycle = createChatTaskLifecycle<any>();
	let chatTaskState = $state(chatTaskLifecycle.state);
	const chatTasks = $derived(chatTaskState.tasks);
	const taskIds = $derived(chatTaskState.taskIds);
	const unsubscribeChatTaskLifecycle = chatTaskLifecycle.subscribe((state) => {
		chatTaskState = state;
	});
	onDestroy(unsubscribeChatTaskLifecycle);

	const a2uiRegistry = createA2UISurfaceRegistry();
	let showA2UIModal = $state(false);
	let expandedEmbeddedA2UI = $state<{ surfaceId: string; title?: string } | null>(null);

	const resetA2UISurfaces = () => {
		a2uiRegistry.reset();
		lastA2UIEmbedSignature = '';
		showA2UIModal = false;
		expandedEmbeddedA2UI = null;
	};
	const clearExpandedA2UIForChat = (targetChatId: string | null | undefined) => {
		const current = get(expandedA2UISurface);
		if (current && (current.chatId ?? '') === (targetChatId ?? '')) {
			expandedA2UISurface.set(null);
		}
	};

	const chatContainerId = $derived(embedded ? 'note-chat-container' : 'chat-container');
	const messageInputDropzoneId = $derived(embedded ? 'note-chat-input-dropzone' : 'chat-pane');
	const embeddedHeaderTitle = $derived(embeddedTitle || $chatTitle || $i18n.t('Chat'));
	const isShared = $derived(chat != null && chat.user_id !== $user?.id);
	const canClone = $derived(
		isShared && ($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true))
	);
	const sideChatAllowed = $derived(
		$user?.role === 'admin' ||
			($user?.role === 'user' &&
				($user.permissions?.chat?.temporary ?? true) &&
				($user.permissions?.chat?.side_chat ?? false))
	);
	const backgroundImage = $derived(
		embedded
			? null
			: ($selectedFolder as { meta?: { background_image_url?: string } } | null)?.meta
					?.background_image_url ||
					session.atSelectedModel?.info?.meta?.background_image_url ||
					$models.find((model) => model.id === session.selectedModels[session.selectedModelIdx])
						?.info?.meta?.background_image_url ||
					$settings?.backgroundImageUrl
	);
	const contextCompactionEnabled = $derived(Boolean($config?.features?.enable_context_compaction));
	const contextThreshold = $derived.by(() => {
		if (!contextCompactionEnabled) return null;
		const modelId = session.atSelectedModel?.id ?? session.selectedModels.find((id) => id);
		const model = $models.find((item) => item.id === modelId);
		const threshold = Number(
			(model?.info as any)?.params?.compact_token_threshold ??
				(session.params as any)?.compact_token_threshold
		);
		if (Number.isFinite(threshold) && threshold > 0) return threshold;
		return serverContextUsage?.threshold ?? null;
	});
	const contextUsage = $derived.by(() => {
		if (session.history?.currentId) {
			const messages = createMessagesList(session.history, session.history.currentId);
			return estimateContextUsage(
				messages,
				($settings as any)?.system ?? '',
				contextThreshold,
				getUsageTokenCount
			);
		}
		return contextCompactionEnabled ? serverContextUsage : null;
	});
	const webSearchActive = $derived.by(() => {
		const currentModels = session.atSelectedModel?.id
			? [session.atSelectedModel.id]
			: session.selectedModels;
		const allModelsSupportWebSearch =
			currentModels.filter(
				(modelId) =>
					($models.find((m) => m.id === modelId)?.info?.meta?.capabilities as any)?.web_search ??
					true
			).length === currentModels.length;

		return Boolean(
			$config?.features?.enable_web_search &&
				($user?.role === 'admin' || $user?.permissions?.features?.web_search) &&
				(session.webSearchEnabled ||
					(allModelsSupportWebSearch && ($settings?.webSearch ?? false) === 'always'))
		);
	});
	const toolApprovalMode = $derived(
		((session.params as any)?.tool_approval_mode ??
			($settings?.params as any)?.tool_approval_mode) === 'ask'
			? 'ask'
			: 'full'
	);
	const orderedMessagesNewestFirst = $derived(
		session.history?.messages
			? (session.history.currentId
					? createMessagesList(session.history, session.history.currentId)
					: Object.values(session.history.messages)
				)
					.slice()
					.reverse()
			: []
	);
	const pendingAskUser = $derived(
		findPendingAskUser(
			session.history?.messages
				? session.history.currentId
					? createMessagesList(session.history, session.history.currentId)
					: Object.values(session.history.messages)
				: null,
			$user?.id,
			chat?.user_id
		)
	);
	const savedAskUserPrompt = $derived(
		buildSavedAskUserPrompt(
			pendingAskUser,
			(messageId, callId, answers) => void answerPendingAskUser(messageId, callId, answers, false),
			(messageId, callId) => void rejectPendingAskUser(messageId, callId)
		)
	);
	const socketAskUserPrompt = $derived(
		buildSocketAskUserPrompt(browserInteraction, resolveBrowserInteraction)
	);
	const pendingSavedToolApprovalDetails = $derived(
		$chatId && !isTemporaryChatId($chatId)
			? findPendingToolApprovalDetails(orderedMessagesNewestFirst, $user?.id, chat?.user_id)
			: null
	);
	const activeHitlConfirmation = $derived(
		selectActiveHitlConfirmation({
			pendingSavedToolApprovalDetails,
			resolvingSavedToolCallId,
			browserInteraction,
			browserInteractions,
			genericConfirmQueue,
			enableToolPermissions: Boolean($config?.features?.enable_tool_permissions),
			translate: (key) => $i18n.t(key),
			resolveSavedToolApproval: (mId, cId, action, reason) =>
				resolveSavedToolApproval(mId, cId, action, reason),
			approveAlwaysInThisChat: (target) => approveAlwaysInThisChat(target),
			resolveBrowserInteraction,
			resolveGenericConfirm: (entry, value) => genericConfirmController.resolve(entry, value)
		})
	);
	const liveStatus = $derived.by(() => {
		if (loading || !session.history.currentId) return '';
		if (
			Object.values(session.history.messages).some(
				(message) => message.role === 'assistant' && message.done === false
			)
		) {
			return $i18n.t('Generating...');
		}
		return $i18n.t('Response complete');
	});
	const composerHostMode = $derived<'active' | 'embedded-empty' | 'placeholder'>(
		($settings?.landingPageMode === 'chat' && !$selectedFolder) ||
			createMessagesList(session.history, session.history.currentId).length > 0
			? 'active'
			: embedded
				? 'embedded-empty'
				: 'placeholder'
	);

	const normalizeSelectedModels = (modelIds: string[] = []) =>
		normalizeChatSelectedModels(
			$models,
			modelIds,
			$settings?.models,
			$config?.default_models
		);

	const getChatDriveWorkspaceToolIds = (): string[] => {
		if (!($tools?.length ?? 0) || !hasDriveFileAttachment(session.chatFiles, session.history?.messages)) {
			return [];
		}
		return workspaceToolIds($tools, [
			...session.chatFiles,
			...Object.values(session.history?.messages ?? {}).flatMap(
				(message: any) => message.files ?? []
			)
		]);
	};

	const restoreOAuthSelection = () => {
		const pending = sessionStorage.getItem('pendingOAuthToolId');
		if (!pending) return;
		session.selectedToolIds = restoredOAuthToolIds(session.selectedToolIds, pending, $tools ?? []);
		sessionStorage.removeItem('pendingOAuthToolId');
		sessionStorage.removeItem('oauthRedirectInProgressToolId');
	};

	const openWebSearchConfirm = () => {
		window.setTimeout(() => {
			showWebSearchConfirm = true;
		}, 0);
	};

	const handleWebSearchToggle = (enabled: boolean) => {
		if (enabled && $config?.features?.enable_web_search_confirmation && !webSearchConfirmed) {
			session.webSearchEnabled = false;
			pendingWebSearchPrompt = null;
			openWebSearchConfirm();
		}
	};

	const resetWebSearchConfirmation = () => {
		webSearchConfirmed = false;
		pendingWebSearchPrompt = null;
		showWebSearchConfirm = false;
	};

	const handleA2UIAction = createA2UIActionHandler({
		isReadOnly: () => Boolean(isShared && chat?.chat?.share_mode !== 'continue'),
		getSelectedModels: () => session.selectedModels,
		setSelectedModels: (next) => {
			session.selectedModels = next;
		},
		getAvailableModelIds: () => $models.map((m) => m.id),
		getHistory: () => session.history,
		isMessageQueueEnabled: () => $settings?.enableMessageQueue ?? true,
		getChatId: () => $chatId,
		enqueueMessage: (targetChatId, text) => {
			chatRequestQueues.update((q) => ({
				...q,
				[targetChatId]: [...(q[targetChatId] ?? []), { id: uuidv4(), prompt: text, files: [] }]
			}));
		},
		stopResponse: () => stopResponse(),
		waitForRender: tick,
		submitPrompt: (text, submittedFiles) => submitPrompt(text, submittedFiles),
		showError: (message) => toast.error(message),
		translate: (key) => $i18n.t(key)
	});

	setContext<A2UIContextValue>(A2UI_CONTEXT_KEY, {
		get chatId() {
			return $chatId;
		},
		registry: a2uiRegistry,
		get readOnly() {
			return Boolean(isShared && chat?.chat?.share_mode !== 'continue');
		},
		onAction: handleA2UIAction,
		expandSurface: (surfaceId: string, title?: string) => {
			if (embedded) {
				expandedEmbeddedA2UI = { surfaceId, title };
				showA2UIModal = true;
			} else {
				expandedA2UISurface.set({ chatId: $chatId ?? '', surfaceId, title });
				showTabs.set(true);
			}
		}
	});

	const cloneSharedChat = async () => {
		if (!canClone || cloning) return;
		cloning = true;
		try {
			const [copy] = await importChats(localStorage.token, [
				{
					chat: {
						...chat.chat,
						title: $i18n.t('Clone of {{TITLE}}', { TITLE: chat.title }),
						originalChatId: chat.id,
						branchPointMessageId: session.history.currentId
					}
				}
			]);
			if (copy) {
				await goto(`/c/${copy.id}`);
				await refreshChatList(localStorage.token);
			}
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			cloning = false;
		}
	};

	const resolveChatOwner = async (userId: string) => {
		if (chatOwner?.id === userId) return;
		chatOwner = await getUserInfoById(localStorage.token, userId).catch((err) => {
			console.error(err);
			return null;
		});
	};

	const onToolCallResolved = (res: any) => {
		const newTaskIds = res?.task_ids ?? (res?.task_id ? [res.task_id] : []);
		if (newTaskIds.length > 0) {
			chatTaskLifecycle.appendTaskIds(newTaskIds);
		}
	};

	const handleToolApprovalModeChange = createToolApprovalModeHandler({
		setMode: (tool_approval_mode) => {
			browserApprovalMode = tool_approval_mode;
			session.params = { ...session.params, tool_approval_mode };
			settings.set({
				...$settings,
				params: { ...($settings?.params ?? {}), tool_approval_mode }
			});
		},
		persistChatMode: (tool_approval_mode) => saveParam('tool_approval_mode', tool_approval_mode),
		persistUserSettings: () =>
			updateUserSettings(localStorage.token, { ui: { params: $settings.params } }),
		onSettingsError: (err) => console.error('[tool permissions settings]', err),
		onEnableFullMode: async () => {
			if (isTemporaryChatId($chatId)) {
				for (const interaction of [...browserInteractions]) {
					if (
						interaction.data?.tool_call &&
						!isMandatoryConfirmToolCall(interaction.data.tool_call)
					) {
						resolveBrowserInteraction(interaction, true);
					}
				}
				return;
			}
			const pendingToolApproval = findPendingToolApproval(
				[...Object.values(session.history?.messages ?? {})].reverse(),
				$user?.id,
				chat?.user_id
			);
			if (!pendingToolApproval) return;
			const res = await resolveChatMessageToolCall(
				localStorage.token,
				$chatId,
				pendingToolApproval.message.id,
				pendingToolApproval.callId,
				'approve'
			).catch(async (err) => {
				toast.error(`${err}`);
				await loadChat();
				return null;
			});
			if (res) onToolCallResolved(res);
		}
	});

	const answerPendingAskUser = async (
		messageId: string,
		callId: string,
		answers: Record<string, any>,
		timedOut = false
	) => {
		if (!$chatId || !messageId || !callId) return;
		const res = await resolveChatMessageToolCall(
			localStorage.token,
			$chatId,
			messageId,
			callId,
			'answer',
			{ answers, timed_out: timedOut }
		).catch(async (err) => {
			toast.error(`${err}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	const rejectPendingAskUser = async (messageId: string, callId: string) => {
		if (!$chatId || !messageId || !callId) return;
		const res = await resolveChatMessageToolCall(
			localStorage.token,
			$chatId,
			messageId,
			callId,
			'reject'
		).catch(async (err) => {
			toast.error(`${err}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	const resolveSavedToolApproval = async (
		messageId: string,
		callId: string,
		action: 'approve' | 'reject',
		reason?: string
	) => {
		if (!$chatId || !messageId || !callId) return;
		resolvingSavedToolCallId = callId;
		try {
			const res = await resolveChatMessageToolCall(
				localStorage.token,
				$chatId,
				messageId,
				callId,
				action,
				{},
				reason
			).catch(async (err) => {
				toast.error(`${err}`);
				await loadChat();
				return null;
			});
			if (res) onToolCallResolved(res);
		} finally {
			if (resolvingSavedToolCallId === callId) resolvingSavedToolCallId = null;
		}
	};

	const approveAlwaysInThisChat = async (
		target:
			| { source: 'saved'; messageId: string; callId: string }
			| { source: 'socket'; interaction: ChatInteraction }
	) => {
		browserApprovalMode = 'full';
		session.params = { ...session.params, tool_approval_mode: 'full' };
		if (!isShared && $chatId && !$temporaryChatEnabled && !isTemporaryChatId($chatId)) {
			await saveParam('tool_approval_mode', 'full');
		}
		if (target.source === 'saved') {
			await resolveSavedToolApproval(target.messageId, target.callId, 'approve');
		} else {
			resolveBrowserInteraction(target.interaction, true);
		}
		for (const interaction of [...browserInteractions]) {
			const tc = interaction.data?.tool_call;
			if (tc && !isMandatoryConfirmToolCall(tc)) {
				resolveBrowserInteraction(interaction, true);
			}
		}
	};

	const saveChatVariables = async (values: Record<string, any>) => {
		session.chatVariables = { ...session.chatVariables, ...values };
		if (isShared) return;
		if ($chatId && !$temporaryChatEnabled && !isTemporaryChatId($chatId)) {
			const res = await updateChatById(
				localStorage.token,
				$chatId,
				{},
				session.chatVariables
			).catch((err) => {
				console.error('[chat variables save]', err);
				toast.error($i18n.t('Failed to save chat variables'));
				return null;
			});
			if (res) chat = res;
		}
	};

	const restoreChatInput = async (storageChatInput: string | null) => {
		const restored = parseRestoredChatInput(storageChatInput, Boolean($temporaryChatEnabled));
		if (!restored) return false;
		session.prompt = restored.prompt;
		session.composer.setText(restored.prompt);
		session.files = restored.files;
		session.selectedToolIds = restored.selectedToolIds;
		session.selectedSkillIds = restored.selectedSkillIds;
		session.webSearchEnabled = restored.webSearchEnabled;
		session.codeInterpreterEnabled = restored.codeInterpreterEnabled;
		return true;
	};

	const withSelectedText = (text: string) => {
		if (!embedded) return text;
		return (
			text +
			(notePageId ? `\n\nActive note page_id: ${notePageId}` : '') +
			(selectedText?.trim()
				? `\n\nSelected note text for replace_note_content operations:\n${selectedText.trim()}`
				: '')
		);
	};

	const noteChatDebug = (message: string, data: Record<string, unknown> = {}) => {
		if (!embedded) return;
		console.info('[note-chat]', message, {
			chatIdProp,
			activeChatId: $chatId,
			loading,
			...data
		});
	};

	const chatLoadLifecycle = createChatRequestLifecycle();
	const startChatLoad = () => chatLoadLifecycle.start();
	onDestroy(() => chatLoadLifecycle.abort());

	const updateLastReadAt = (id: string) => {
		$socket?.emit('events:chat', { chat_id: id, data: { type: 'last_read_at' } });
	};

	const clearContextCompaction = (messageId: string) => {
		const next = { ...$contextCompactions };
		delete next[messageId];
		contextCompactions.set(next);
	};

	const handleContextCompactionStatus = (status: any, messageId: string) => {
		if (status?.action !== 'context_compaction') return;
		if (status.done && !status.error) {
			clearContextCompaction(messageId);
		} else {
			$contextCompactions = {
				...$contextCompactions,
				[messageId]: status.error ? { error: $i18n.t('Context compaction failed') } : 'in_progress'
			};
		}
	};

	const typingPresence = createTypingPresenceController({
		getSocket: () => $socket,
		getJoinedChatId: () => joinedChatId,
		getCurrentChatId: () => $chatId,
		isReadOnly: () => Boolean(isShared && chat?.chat?.share_mode !== 'continue'),
		getCurrentUserId: () => $user?.id,
		onTypingUsersChange: (users) => {
			typingUsers = users;
		},
		onLiveParticipantsChange: (users) => {
			liveParticipants = users;
		}
	});

	const mergeChatMessages = (
		incoming: ChatHistory,
		baseline: Record<string, any> | null = null
	) => {
		const result = mergeChatHistoryMessages(
			session.history,
			incoming,
			{
				generating,
				taskIds,
				currentUserId: $user?.id,
				fallbackOwnerId: chat?.user_id
			},
			baseline
		);
		session.history = result.history;
		if (result.followedIncoming) autoScrollToBottom();
	};

	const refreshChat = () => {
		const id = $chatId;
		if (!id || $temporaryChatEnabled) return Promise.resolve();
		const connectionSocket = $socket;
		const connectionId = connectionSocket?.id;
		const signal = chatLoadLifecycle.signal;
		if (
			chatRefresh?.id === id &&
			chatRefresh.connectionId === connectionId &&
			chatRefresh.signal === signal
		) {
			return chatRefresh.promise;
		}
		const baseline = { ...session.history.messages };
		const taskState = chatTaskState;
		const wasGenerating = generating;
		const isCurrent = () =>
			$chatId === id &&
			joinedChatId === id &&
			!signal.aborted &&
			$socket === connectionSocket &&
			connectionSocket?.id === connectionId &&
			connectionSocket?.connected;
		const promise = (async () => {
			try {
				const pendingTaskIds = await getTaskIdsByChatId(localStorage.token, id, signal)
					.then((result) => result?.task_ids ?? null)
					.catch(() => null);
				if (!isCurrent()) return;
				const fresh = await getChatById(localStorage.token, id, signal);
				if (!isCurrent() || !fresh) return;
				chat = fresh;
				const recovered = recoverChatSnapshot(
					session.history,
					fresh.chat.history,
					baseline,
					{
						generating,
						taskIds: chatTaskState.taskIds,
						currentUserId: $user?.id,
						fallbackOwnerId: fresh.user_id,
						recoverActive: !wasGenerating && chatTaskState === taskState
					},
					pendingTaskIds
				);
				session.history = recovered.history;
				if (recovered.taskIds !== undefined) chatTaskLifecycle.setTaskIds(recovered.taskIds);
				autoScrollToBottom();
				if (recovered.processQueue) {
					await tick();
					if (isCurrent() && !generating) await processNextInQueue(id);
				}
			} catch {
				if (isCurrent()) {
					typingPresence.clearPresence();
					chat = null;
					session.history = { messages: {}, currentId: null };
					if (!embedded) await goto('/');
				}
			} finally {
				if (chatRefresh?.promise === promise) chatRefresh = null;
			}
		})();
		chatRefresh = { id, connectionId, signal, promise };
		return promise;
	};

	const syncChatRoom = (activeSocket: typeof $socket, id: string, temporary: boolean) => {
		syncChatRoomWithController(activeSocket, id, temporary, {
			getJoinedChatId: () => joinedChatId,
			setJoinedChatId: (value) => (joinedChatId = value),
			getCurrentChatId: () => $chatId,
			isTemporaryChatId,
			clearTyping: typingPresence.clearTyping,
			clearPresence: typingPresence.clearPresence,
			refreshChat
		});
	};

	const hasPendingAssistantLeaf = (messageId: string | null = null) =>
		(messageId
			? [session.history.messages[messageId]]
			: Object.values(session.history.messages)
		).some(
			(message: any) =>
				message?.role === 'assistant' && !message.done && (message.childrenIds?.length ?? 0) === 0
		);

	const chatEventHandler = async (event: any, cb: any) => {
		if (isTemporaryChatId(event.chat_id) && event.chat_id !== $chatId) return;
		if (event?.data?.type === 'chat:presence') {
			typingPresence.handlePresenceEvent(event);
			return;
		}
		console.log(event);
		if (event.shared && event.user_id === $user?.id && event.data?.type !== 'chat:messages') return;
		if (!$chatId && event.chat_id && session.history.messages[event.message_id]) {
			chatId.set(event.chat_id);
		}
		if (
			handleChatToolInteractionEvent(event, cb, {
				currentChatId: $chatId,
				approvalMode: browserApprovalMode,
				isTemporaryChat: isTemporaryChatId,
				queue: browserInteractionQueue,
				createId: uuidv4,
				onInteractionDone: (interactionId) => {
					genericConfirmController.removeByInteractionId(interactionId);
				}
			})
		) {
			return;
		}

		if (event.chat_id === $chatId) {
			await tick();
			const type = event?.data?.type ?? null;
			if (type === 'typing') {
				typingPresence.handleTypingEvent(event);
				return;
			}
			if (event.shared) {
				if (type === 'chat:messages') {
					typingPresence.removeTypingUser(event.user_id);
					mergeChatMessages(event.data.data);
					return;
				}
				if (type === 'chat:access' || type === 'chat:active') {
					if (type === 'chat:access') typingPresence.clearTyping();
					if (type === 'chat:access' || event.data.data?.active === false) await refreshChat();
					return;
				}
				if (!session.history.messages[event.message_id]) await refreshChat();
				if ($chatId !== event.chat_id) return;
			}
			if (type === 'chat:reload') {
				await loadChat();
				return;
			}
			if (type === 'chat:list') return;
			if (type === 'ui/a2ui_surface') {
				ingestA2UISurfaceEvent(a2uiRegistry, event?.data?.data ?? event?.data);
				return;
			}

			let message = session.history.messages[event.message_id];
			if (message) message = { ...message };

			if (message || type === 'confirmation' || type === 'input') {
				const data = event?.data?.data ?? null;
				const reduced = reduceChatMessageEvent(message, type, data, {
					temporaryChat: isTemporaryChatId(event.chat_id)
				});
				if (reduced.handled) {
					message = reduced.message;
					if (reduced.tasksUpdated) chatTaskLifecycle.setTasks(reduced.tasks);
					if (reduced.scrollToEmbeds) {
						await tick();
						setTimeout(() => {
							document
								.getElementById(`${event.message_id}-embeds-container`)
								?.scrollIntoView({ behavior: 'smooth', block: 'center' });
						}, 100);
					}
				} else if (type === 'context_compaction') {
					if (
						data?.checkpoint_message_id &&
						session.history.messages[data.checkpoint_message_id]
					) {
						session.history.messages[data.checkpoint_message_id].contextSummary =
							data.context_summary;
					}
					handleContextCompactionStatus(data, event.message_id);
					autoScrollToBottom();
				} else if (type === 'chat:active') {
					if (!data?.active) {
						chatTaskLifecycle.setTaskIds(null);
						if ($chatId && !$temporaryChatEnabled && hasPendingAssistantLeaf(event?.message_id ?? null)) {
							await loadChat();
						}
						if ($chatId && !$temporaryChatEnabled) updateLastReadAt($chatId);
					}
				} else if (type === 'chat:document-analysis') {
					if (data?.analysis) {
						message.meta = { ...(message.meta ?? {}), document_analysis: data.analysis };
					}
					if (typeof data?.content === 'string') message.content = data.content;
					message.done = true;
					session.history = {
						...session.history,
						messages: { ...session.history.messages, [event.message_id]: message }
					};
					autoScrollToBottom();
				} else if (type === 'response:completion' || type === 'chat:completion') {
					if (type === 'response:completion') {
						responseCompletionEventHandler(data, message);
					} else {
						await chatCompletionEventHandler(data, message, event.chat_id, event.shared);
					}
					autoScrollToBottom();
				} else if (type === 'chat:tasks:cancel') {
					await handleChatTaskCancellation({
						chatId: $chatId,
						messageId: event.message_id,
						shared: Boolean(event.shared),
						currentMessageId: () => session.history.currentId,
						message,
						output: data?.output,
						resolvePendingInteractions: (messageId) =>
							browserInteractionQueue.resolveForMessage(messageId, {
								status: 'cancelled',
								answers: {}
							}),
						cancelBridge: () => {},
						clearContextCompaction,
						getParentChildren: (parentId) =>
							(parentId && session.history.messages[parentId]?.childrenIds) ?? [],
						markMessageDone: (messageId) => {
							if (session.history.messages[messageId]) {
								session.history.messages[messageId].done = true;
							}
						},
						setTaskIds: (ids) => chatTaskLifecycle.setTaskIds(ids),
						processNextInQueue: (id) => processNextInQueue(id)
					});
				} else if (type === 'chat:message:error') {
					await handleChatMessageError({
						chatId: event.chat_id,
						messageId: event.message_id,
						shared: Boolean(event.shared),
						error: data.error,
						message,
						currentMessageId: () => session.history.currentId,
						handleOpenAIError,
						clearContextCompaction,
						processNextInQueue: (id) => processNextInQueue(id)
					});
				} else if (type === 'chat:message:follow_ups') {
					message.followUps = data.follow_ups;
					if (shouldAutoScrollResponse()) void scrollToBottom('smooth');
				} else if (type === 'chat:title') {
					chatTitle.set(data);
					if (embedded && $chatId) await onEmbeddedChatTitle?.($chatId, data);
					await refreshChatList(localStorage.token);
					return;
				} else if (type === 'chat:tags') {
					chat = await getChatById(localStorage.token, $chatId);
					allTags.set(await getAllTags(localStorage.token));
					return;
				} else if (
					type === 'chat:outlet' ||
					type === 'chat:message:favorite' ||
					type === 'source' ||
					type === 'citation' ||
					type === 'notification'
				) {
					const result = handleChatMessageAuxiliaryEvent(
						type,
						data,
						message,
						session.history.messages,
						{
							success: toast.success,
							error: toast.error,
							warning: toast.warning,
							info: toast.info
						}
					);
					if (result === 'history-patched') {
						session.touchHistory();
						return;
					}
				} else if (type === 'confirmation' || type === 'execute' || type === 'input') {
					const dialogResult = handleChatInteractionDialogEvent(type, data, cb, {
						showConfirmation: (callback, payload) => {
							genericConfirmController.enqueue({
								interactionId: payload?.interaction_id ?? null,
								kind: 'confirmation',
								title: payload?.title ?? $i18n.t('Confirm'),
								message: payload?.message ?? '',
								callback: callback ?? (() => {})
							});
						},
						showInput: (callback, payload) => {
							genericConfirmController.enqueue({
								interactionId: payload?.interaction_id ?? null,
								kind: 'input',
								title: payload?.title ?? $i18n.t('Input'),
								message: payload?.message ?? '',
								placeholder: payload?.placeholder ?? '',
								value: payload?.value ?? '',
								inputType: payload?.input?.type ?? payload?.type ?? '',
								options: normalizeGenericInputOptions(
									payload?.input?.options ?? payload?.options
								),
								callback: callback ?? (() => {})
							});
						},
						executeCode: async (code) => {
							const asyncFunction = new Function(`return (async () => { ${code} })()`);
							return await asyncFunction();
						},
						logExecutionError: (err) => console.error('Error executing code:', err)
					});
					if (dialogResult instanceof Promise) await dialogResult;
				} else {
					console.log('Unknown message type', data);
				}

				if (message) {
					session.history.messages[event.message_id] = message;
					session.touchHistory();
				}
			}
		}
	};

	const onMessageHandler = createWindowPromptMessageHandler({
		getOrigin: () => window.location.origin,
		isOwnEmbed: isEmbedWindow,
		allowSandboxSameOrigin: () => Boolean($settings?.iframeSandboxAllowSameOrigin ?? false),
		getCurrentPrompt: () => session.prompt,
		submitPrompt: (text) => submitHandler(text),
		setComposerTextAndFocus: (text) => {
			void session.composer.setTextHandler(text);
			session.composer.focus({ preventScroll: true });
		},
		hasChatInputElement: () => Boolean(document.getElementById('chat-input')),
		confirmEmbedPrompt: (embedPrompt, onConfirm) => {
			genericConfirmController.enqueue({
				interactionId: null,
				kind: 'confirmation',
				title: $i18n.t('Confirm Prompt from Embed'),
				message: embedPrompt,
				callback: async (confirmed: boolean) => {
					if (confirmed) await onConfirm();
				}
			});
		},
		waitForRender: tick
	});

	const handleSocketConnect = async () => {
		typingPresence.clearTyping();
		if (!$chatId || !$socket?.id) return;
		if (isTemporaryChatId($chatId)) {
			const id = $chatId;
			const taskTicket = chatTaskLifecycle.begin(id);
			try {
				const result = await resumeTemporaryChat(localStorage.token, id, $socket.id);
				if ($chatId !== id || !chatTaskLifecycle.isCurrent(taskTicket)) return;
				chatTaskLifecycle.setTaskIds(result.task_ids, taskTicket);
				for (const stream of result.streams) {
					const message = session.history.messages[stream.message_id];
					if (message && !message.done) message.output = stream.output;
				}
				if (!taskIds) {
					for (const message of Object.values(session.history.messages) as any[]) {
						if (message.role === 'assistant' && !message.done) {
							message.done = true;
							message.error = { content: $i18n.t('Connection lost. Please retry.') };
						}
					}
				}
				session.touchHistory();
			} catch (err) {
				toast.error(getErrorMessage(err));
			}
			return;
		}
		joinedChatId = '';
		syncChatRoom($socket, $chatId, Boolean($temporaryChatEnabled));
	};

	const navigateHandler = async () => {
		const signal = startChatLoad();
		modelDefaults = null;
		cancelBrowserInteractions();
		resetA2UISurfaces();
		clearExpandedA2UIForChat($chatId);
		noteChatDebug('navigateHandler start');
		if ($chatId && $chatId !== chatIdProp && !$temporaryChatEnabled) {
			noteChatDebug('marking outgoing chat read', { outgoingChatId: $chatId });
			updateLastReadAt($chatId);
		}
		clearTimeout(saveControlsTimer);
		await saveControls();
		if (signal.aborted) return;
		loading = true;
		session.prompt = '';
		session.composer.setText('');
		session.files = [];
		session.selectedToolIds = [];
		session.selectedSkillIds = [];
		session.webSearchEnabled = false;
		session.codeInterpreterEnabled = false;

		if (chatIdProp) {
			await loadChat(signal);
		} else if (!embedded) {
			await goto('/');
		} else {
			loading = false;
		}
	};

	const initEmbeddedDraft = async () => {
		startChatLoad();
		modelDefaults = null;
		cancelBrowserInteractions();
		resetA2UISurfaces();
		clearExpandedA2UIForChat($chatId);
		clearTimeout(saveControlsTimer);
		await saveControls();
		if ($chatId && !$temporaryChatEnabled) updateLastReadAt($chatId);

		loading = true;
		loadedChatIdProp = '';
		chat = null;
		tags = [];
		chatTaskLifecycle.clear();
		serverContextUsage = null;
		session.history = { messages: {}, currentId: null };
		session.params = {};
		session.chatVariables = {};
		session.chatFiles = [];
		session.files = [];
		session.selectedToolIds = [];
		session.selectedSkillIds = [];
		session.webSearchEnabled = false;
		session.codeInterpreterEnabled = false;
		session.prompt = '';
		session.composer.setText('');
		chatId.set('');
		chatTitle.set('');

		await setDefaults();
		loading = false;
		await tick();
		session.composer.focus({ preventScroll: true });
	};

	const onSelect = async (e: any) => {
		if (e.type === 'prompt') {
			void session.composer.setTextHandler(e.data, async () => {
				if (!($settings?.insertSuggestionPrompt ?? false)) {
					await tick();
					void submitHandler(session.prompt);
				}
			});
		}
	};

	const saveSessionSelectedModels = () => {
		const selectedModelsString = JSON.stringify(session.selectedModels);
		if (
			session.selectedModels.length === 0 ||
			(session.selectedModels.length === 1 && session.selectedModels[0] === '') ||
			sessionStorage.selectedModels === selectedModelsString
		) {
			return;
		}
		sessionStorage.selectedModels = selectedModelsString;
	};

	const continueOAuthRedirect = async () => {
		if (pendingOAuthTools.length === 0) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}
		if (chatIdProp) return;
		const nextTool = pendingOAuthTools[0];
		if (sessionStorage.getItem('oauthRedirectInProgressToolId') === nextTool.id) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}
		await oauthRedirectHandler(nextTool);
	};

	const resetInput = async () => {
		await tick();
		session.selectedToolIds = [];
		session.selectedSkillIds = [];
		pendingOAuthTools = [];
		session.webSearchEnabled = false;
		session.codeInterpreterEnabled = false;
		if (session.selectedModelIds.filter((id) => id).length > 0) {
			await setDefaults();
		}
	};

	const setDefaults = async (preserveSelections = false) => {
		const modelIds = session.atSelectedModel
			? [session.atSelectedModel.id]
			: [...session.selectedModels];
		const id = $chatId;
		while (settingDefaults) await settingDefaults;
		let resolveDefaults = () => {};
		settingDefaults = new Promise<void>((resolve) => (resolveDefaults = resolve));

		try {
			if (!$tools) tools.set(await getTools(localStorage.token).catch(() => []));
			if (!$skills) skills.set(await getSkills(localStorage.token).catch(() => []));
			if ($tools === null || $skills === null) return;
			if (
				id !== $chatId ||
				!equal(
					modelIds,
					session.atSelectedModel ? [session.atSelectedModel.id] : session.selectedModels
				)
			) {
				return;
			}

			const currentModels: any[] = modelIds.map((mid) => $models.find((model) => model.id === mid));
			if (!currentModels.length || currentModels.some((model) => !model)) return;

			const { featureAvailable, defaults } = computeModelBaseDefaults({
				currentModels,
				availableTools: ($tools as any[]) ?? [],
				availableSkills: ($skills as any[]) ?? [],
				selectedToolIds: session.selectedToolIds,
				selectedSkillIds: session.selectedSkillIds,
				settingsTools: ($settings as any)?.tools ?? [],
				configFeatures: $config?.features,
				userRole: $user?.role,
				userFeaturePermissions: $user?.permissions?.features
			});

			const nextDefaults: Record<string, any> = { ...defaults };
			if (preserveSelections) {
				const current: Record<string, any> = {
					selectedToolIds: [
						...session.selectedToolIds,
						...pendingOAuthTools.map((tool) => tool.id)
					],
					selectedSkillIds: session.selectedSkillIds,
					webSearchEnabled: session.webSearchEnabled,
					codeInterpreterEnabled: session.codeInterpreterEnabled
				};
				modelDefaults ??= cloneSnapshot(nextDefaults);
				for (const key of Object.keys(nextDefaults)) {
					const previous = modelDefaults[key];
					if (Array.isArray(previous)) {
						const added = current[key].filter((tid: string) => !previous.includes(tid));
						const removed = previous.filter((tid: string) => !current[key].includes(tid));
						modelDefaults[key] = [
							...new Set([
								...removed,
								...nextDefaults[key].filter((tid: string) => !added.includes(tid))
							])
						];
						nextDefaults[key] = [
							...new Set([
								...nextDefaults[key].filter((tid: string) => !removed.includes(tid)),
								...added
							])
						];
					} else if (current[key] !== previous) {
						nextDefaults[key] = current[key];
					} else {
						modelDefaults[key] = nextDefaults[key];
					}
				}
			} else {
				modelDefaults = cloneSnapshot(nextDefaults);
			}

			nextDefaults.webSearchEnabled &&= !!featureAvailable('web_search');
			nextDefaults.codeInterpreterEnabled &&= !!featureAvailable('code_interpreter');
			defaultsModelIds = modelIds;
			const driveWorkspaceToolIds = !preserveSelections ? getChatDriveWorkspaceToolIds() : [];
			if (driveWorkspaceToolIds.length > 0) {
				nextDefaults.selectedToolIds = [
					...new Set([...(nextDefaults.selectedToolIds ?? []), ...driveWorkspaceToolIds])
				];
				autoEnabledDriveMcpForChatId = $chatId;
			}

			session.selectedSkillIds = nextDefaults.selectedSkillIds;
			session.webSearchEnabled = nextDefaults.webSearchEnabled;
			session.codeInterpreterEnabled = nextDefaults.codeInterpreterEnabled;

			const partitioned = partitionPendingOAuthTools(
				nextDefaults.selectedToolIds,
				($tools as any[]) ?? []
			);
			session.selectedToolIds = partitioned.selectedToolIds;
			pendingOAuthTools = partitioned.pendingOAuthTools;
			await continueOAuthRedirect();
		} finally {
			settingDefaults = null;
			resolveDefaults();
		}
	};

	const showMessage = async (message: any, scroll = true, save = true) => {
		const _chatId = JSON.parse(JSON.stringify($chatId));
		const _messageId = JSON.parse(JSON.stringify(message.id));
		session.history.currentId = getDeepestChildId(session.history, _messageId);
		session.touchHistory();
		await tick();

		if (($settings?.scrollOnBranchChange ?? true) && scroll) {
			document
				.getElementById(`message-${message.id}`)
				?.scrollIntoView({ behavior: 'smooth', block: 'start' });
		}
		await tick();
		await tick();
		await tick();
		if (save) void saveChatHandler(_chatId, session.history);
	};

	const uploadGoogleDriveFile = async (fileData: any) => {
		if (!fileData?.id || !fileData?.name || !fileData?.url || !fileData?.headers?.Authorization) {
			throw new Error('Invalid file data provided');
		}
		const tempItemId = uuidv4();
		const fileItem: any = {
			type: 'file',
			file: '',
			id: null,
			url: fileData.url,
			name: fileData.name,
			collection_name: '',
			status: 'uploading',
			error: '',
			itemId: tempItemId,
			size: 0
		};
		try {
			session.files = [...session.files, fileItem];
			const { file, uploadedFile } = await fetchAndUploadDriveFile(
				fileData,
				localStorage.token,
				$settings?.audio?.stt?.language,
				uploadFile
			);
			fileItem.status = 'uploaded';
			fileItem.file = uploadedFile;
			fileItem.id = uploadedFile.id;
			fileItem.size = file.size;
			fileItem.collection_name = uploadedFile?.meta?.collection_name;
			fileItem.url = `${uploadedFile.id}`;
			session.files = [...session.files];
			toast.success($i18n.t('File uploaded successfully'));
		} catch (e: any) {
			fileItem.status = 'error';
			fileItem.error = e.message || `${e}`;
			session.files = session.files.filter((f) => f.itemId !== tempItemId);
			toast.error(
				$i18n.t('Error uploading file: {{error}}', { error: e.message || 'Unknown error' })
			);
		}
	};

	const uploadWeb = async (urls: string | string[]) => {
		if ($user?.role !== 'admin' && !($user?.permissions?.chat?.web_upload ?? true)) {
			toast.error($i18n.t('You do not have permission to upload web content.'));
			return;
		}
		const urlList = Array.isArray(urls) ? urls : [urls];
		const fileItems = urlList.map((url) => ({
			type: 'text',
			name: url,
			collection_name: '',
			status: 'uploading',
			context: 'full',
			url,
			error: '',
			file: null as any,
			id: null as any,
			content_type: undefined as any,
			size: 0
		}));
		session.files = [...session.files, ...fileItems];

		for (const fileItem of fileItems) {
			try {
				const res: any = await processUrl(localStorage.token, fileItem.url);
				if (res) {
					const uploadedFile = res.file;
					fileItem.status = 'uploaded';
					fileItem.name = res.name ?? fileItem.name;
					fileItem.collection_name = res.collection_name;
					if (res.type === 'image' && uploadedFile) {
						fileItem.type = 'image';
						fileItem.file = uploadedFile;
						fileItem.id = uploadedFile.id;
						fileItem.url = `${uploadedFile.id}`;
						fileItem.content_type = uploadedFile.meta?.content_type;
						fileItem.size = uploadedFile.meta?.size;
					} else if (res.type === 'file' && uploadedFile) {
						fileItem.type = 'file';
						fileItem.file = uploadedFile;
						fileItem.id = uploadedFile.id;
						fileItem.url = `${uploadedFile.id}`;
						fileItem.content_type = uploadedFile.meta?.content_type;
						fileItem.size = uploadedFile.meta?.size;
						fileItem.collection_name =
							res.collection_name ??
							uploadedFile.meta?.collection_name ??
							uploadedFile.collection_name;
					} else {
						fileItem.type = 'text';
						fileItem.file = {
							data: { content: res.content },
							meta: { name: res.name ?? fileItem.name, source: res.url ?? fileItem.url }
						};
					}
				}
				session.files = [...session.files];
			} catch (e) {
				fileItem.status = 'error';
				fileItem.error = `${e}`;
				session.files = session.files.filter((f) => f.name !== fileItem.name);
				toast.error(`${e}`);
			}
		}
		await onUpdate();
	};

	const onUpdate = async ({ file }: { file?: any } = {}) => {
		if (file?.itemId) {
			chatRequestQueues.update((q) => ({
				...q,
				[$chatId]: (q[$chatId] ?? []).map((message) =>
					(message.files ?? []).some((item: any) => item.itemId === file.itemId)
						? {
								...message,
								files: message.files.map((item: any) =>
									item.itemId === file.itemId ? file : item
								)
							}
						: message
				)
			}));
		}
		await processNextInQueue($chatId);
	};

	const onUpload = async (event: any) => {
		if (event.type === 'google-drive') await uploadGoogleDriveFile(event.data);
		else if (event.type === 'web') await uploadWeb(event.data);
	};

	const getContents = () => {
		const messages = session.history
			? createMessagesList(session.history, session.history.currentId)
			: [];
		const contents: Array<{ type: string; content: string }> = [];
		messages.forEach((message) => {
			if (message?.role !== 'user') {
				const messageContent =
					getOutputText(message?.output) || removeAllDetails(message?.content ?? '');
				if (!messageContent.trim()) return;
				const { codeBlocks, htmlGroups } = getCodeBlockContents(messageContent) as {
					codeBlocks: any[];
					htmlGroups: any[];
				};
				if (htmlGroups && htmlGroups.length > 0) {
					htmlGroups.forEach((group) => {
						const renderedContent = `
                        <!DOCTYPE html>
                        <html lang="en">
                        <head>
                            <meta charset="UTF-8">
                            <meta name="viewport" content="width=device-width, initial-scale=1.0">
							<${''}style>
								body { background-color: white; }
								${group.css}
							</${''}style>
                        </head>
                        <body>
                            ${group.html}
							<${''}script>
                            	${group.js}
							</${''}script>
                        </body>
                        </html>`;
						contents.push({ type: 'iframe', content: renderedContent });
					});
				} else {
					for (const block of codeBlocks) {
						if (block.lang === 'svg' || (block.lang === 'xml' && block.code.includes('<svg'))) {
							contents.push({ type: 'svg', content: block.code });
						}
					}
				}
			}
		});
		artifactContents.set(contents);
	};

	const onHistoryChange = (currentHistory: ChatHistory | null) => {
		if (currentHistory) {
			if (contentsRAF) clearTimeout(contentsRAF);
			contentsRAF = setTimeout(() => {
				getContents();
				contentsRAF = null;
			}, 0);
		} else {
			artifactContents.set([]);
		}
	};

	const initNewChat = async () => {
		loading = true;
		if (!embedded) {
			showTabs.set(false);
			sideChatRequest.set(null);
		}
		const signal = startChatLoad();
		modelDefaults = null;
		clearTimeout(saveControlsTimer);
		await saveControls();
		if (signal.aborted) return;
		cancelBrowserInteractions();
		resetA2UISurfaces();
		clearExpandedA2UIForChat($chatId);
		resetWebSearchConfirmation();

		if ($chatId && !$temporaryChatEnabled) updateLastReadAt($chatId);
		if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
			temporaryChatEnabled.set(true);
		}
		if ($settings?.temporaryChatByDefault ?? false) {
			if ($temporaryChatEnabled === false) temporaryChatEnabled.set(true);
			else if ($temporaryChatEnabled === null) temporaryChatEnabled.set(false);
		}
		if ($page.url.searchParams.get('temporary-chat') === 'true') temporaryChatEnabled.set(true);
		if ($user?.role !== 'admin' && !$user?.permissions?.chat?.temporary) {
			temporaryChatEnabled.set(false);
		}

		const availableModels = $models
			.filter((m) => !(m?.info?.meta?.hidden ?? false))
			.map((m) => m.id);
		const defaultModels = normalizeSelectedModels();
		let modelSearch = '';

		const openModelSelectorWithSearch = async (modelId: string) => {
			document.getElementById('model-selector-model-button')?.click();
			await tick();
			const modelSelectorInput = document.getElementById(
				'model-search-input'
			) as HTMLInputElement | null;
			if (modelSelectorInput) {
				modelSelectorInput.focus();
				modelSelectorInput.value = modelId;
				modelSelectorInput.dispatchEvent(new Event('input', { bubbles: true }));
			}
		};

		if ($page.url.searchParams.get('models') || $page.url.searchParams.get('model')) {
			const urlModels = (
				$page.url.searchParams.get('models') ||
				$page.url.searchParams.get('model') ||
				''
			).split(',');
			if (urlModels.length === 1 && !$models.find((m) => m.id === urlModels[0])) {
				modelSearch = urlModels[0];
			} else {
				session.selectedModels = urlModels;
			}
			session.selectedModels = session.selectedModels.filter((modelId) =>
				$models.map((m) => m.id).includes(modelId)
			);
		} else {
			if ($selectedFolder) {
				session.selectedModels = normalizeSelectedModels(
					$selectedFolder.data?.model_ids ?? []
				);
			} else if (sessionStorage.selectedModels) {
				session.selectedModels = JSON.parse(sessionStorage.selectedModels);
				sessionStorage.removeItem('selectedModels');
			} else if ($settings?.models) {
				session.selectedModels = $settings.models;
			} else if (defaultModels.length > 0) {
				session.selectedModels = defaultModels;
			}
			session.selectedModels = normalizeSelectedModels(session.selectedModels);
		}

		if (
			session.selectedModels.length === 0 ||
			(session.selectedModels.length === 1 && session.selectedModels[0] === '')
		) {
			if (availableModels.length > 0) {
				const resolved = defaultModels.filter((modelId) => availableModels.includes(modelId));
				session.selectedModels =
					resolved.length > 0 ? resolved : [availableModels.at(0) ?? ''];
			} else {
				session.selectedModels = [''];
			}
		}

		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
			session.selectedModels =
				session.selectedModels.length > 0 ? [session.selectedModels[0]] : [''];
		}

		if ($mobile) showTabs.set(false);
		showArtifacts.set(false);
		if (!embedded && $page.url.pathname.includes('/c/')) {
			window.history.replaceState(window.history.state, '', '/');
		}
		session.autoScroll = true;

		const chatInputPrompt = (await restoreChatInput(sessionStorage.getItem('chat-input')))
			? session.prompt
			: null;
		const previousChatId = $chatId;
		const previousMessageId = session.history.currentId;
		await resetInput();
		if (signal.aborted) return;
		if (($chatId && $chatId !== previousChatId) || session.history.currentId !== previousMessageId) {
			loading = false;
			return;
		}
		chatId.set('');
		chatTitle.set('');
		session.history = { messages: {}, currentId: null };
		session.chatFiles = [];
		session.params = {};
		session.chatVariables = {};
		chatTaskLifecycle.clear();

		const youtube = $page.url.searchParams.get('youtube');
		const loadUrl = $page.url.searchParams.get('load-url');
		const urls = [
			...(youtube ? [`https://www.youtube.com/watch?v=${youtube}`] : []),
			...(loadUrl ? [loadUrl] : [])
		];
		pendingUrlActions = urls.length ? { urls } : null;

		if ($page.url.searchParams.get('web-search') === 'true') session.webSearchEnabled = true;
		if ($page.url.searchParams.get('code-interpreter') === 'true') {
			session.codeInterpreterEnabled = true;
		}
		const toolsParam =
			$page.url.searchParams.get('tools') ?? $page.url.searchParams.get('tool-ids');
		if (toolsParam) {
			session.selectedToolIds = toolsParam
				.split(',')
				.map((id) => id.trim())
				.filter((id) => id && ($tools ?? []).find((t: any) => t.id === id));
		}
		restoreOAuthSelection();

		loading = false;
		await tick();
		if (chatInputPrompt !== null) session.composer.setText(chatInputPrompt);
		if (modelSearch) await openModelSelectorWithSearch(modelSearch);
		if ($page.url.searchParams.get('q')) {
			void session.composer.setTextHandler($page.url.searchParams.get('q') ?? '');
		}

		session.selectedModels = session.selectedModels.map((modelId) =>
			$models.map((m) => m.id).includes(modelId) ? modelId : ''
		);
		await tick();
		session.composer.focus({ preventScroll: true });
	};

	const loadChat = async (signal = startChatLoad()) => {
		if (chatIdProp && chatIdProp !== $chatId) {
			session.history = { messages: {}, currentId: null };
		}
		const initialHistory = {
			...session.history,
			messages: { ...session.history.messages }
		};
		noteChatDebug('loadChat start');
		chatId.set(chatIdProp || $chatId);
		if ($temporaryChatEnabled) temporaryChatEnabled.set(false);

		const id = $chatId;
		const taskTicket = chatTaskLifecycle.begin(id);
		const loadedChat = await getChatById(localStorage.token, id, signal).catch((err) => {
			console.error('[note-chat] getChatById failed', { chatIdProp, activeChatId: $chatId, err });
			return null;
		});
		if (signal.aborted) return false;

		if (loadedChat) {
			try {
				const loadedTags = await getTagsById(localStorage.token, id, signal).catch(() => []);
			if (signal.aborted) return false;
			chat = loadedChat;
			tags = loadedTags;

			const chatContent = chat.chat;
			session.chatVariables = chat?.variables ?? {};

			if (chatContent) {
				let nextModels =
					(chatContent?.models ?? undefined) !== undefined
						? chatContent.models
						: [chatContent.models ?? ''];
				if ($models.length > 0) {
					nextModels = nextModels.filter((modelId: string) =>
						$models.map((m) => m.id).includes(modelId)
					);
				}
				if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
					nextModels = nextModels.length > 0 ? [nextModels[0]] : [''];
				}
				if (nextModels.length === 0 || (nextModels.length === 1 && nextModels[0] === '')) {
					nextModels = normalizeSelectedModels(nextModels);
				}
				session.selectedModels = nextModels;

				chatContent.history ??= convertMessagesToHistory(chatContent.messages);
				for (const [mid, message] of Object.entries(session.history.messages)) {
					if (initialHistory.messages[mid] !== message) {
						chatContent.history.messages[mid] = {
							...chatContent.history.messages[mid],
							...message
						};
					}
				}
				if (session.history.currentId !== initialHistory.currentId) {
					chat.current_message_id = session.history.currentId;
				}
				const nextHistory = chatContent.history;
				if (chat?.current_message_id && nextHistory?.messages?.[chat.current_message_id]) {
					nextHistory.currentId = chat.current_message_id;
				}
				sanitizeHistory(nextHistory);
				session.history = nextHistory;
				chatTitle.set(chatContent.title);

				const nextParams = cloneSnapshot(chatContent?.params ?? {});
				delete nextParams.note_id;
				session.params = nextParams;
				session.chatFiles = cloneSnapshot(chatContent?.files ?? []);

				chatTaskLifecycle.setTasks(chat?.tasks ?? [], taskTicket);
				serverContextUsage = chat?.context_usage ?? null;
				session.autoScroll = true;
				await tick();
				if (signal.aborted) return false;

				if (session.history.currentId) {
					for (const message of Object.values(session.history.messages)) {
						if (
							message &&
							message.role === 'assistant' &&
							message.id !== session.history.currentId &&
							message.done !== false
						) {
							message.done = true;
						}
					}
				}

				const activeTaskIds = taskIds;
				const currentMessage = session.history.currentId
					? session.history.messages[session.history.currentId]
					: null;
				const pendingTaskIds = await getTaskIdsByChatId(localStorage.token, id, signal)
					.then((res) => res?.task_ids ?? [])
					.catch(() => []);
				if (signal.aborted) return false;
				const canReconcileTasks = chatTaskLifecycle.isCurrent(taskTicket);
				reconcileLoadedChatTasks({
					pendingTaskIds,
					currentMessage,
					snapshotTaskIds: activeTaskIds,
					getCurrentTaskIds: () => taskIds,
					canReconcile: () => canReconcileTasks,
					messages: session.history.messages,
					currentUserId: $user?.id,
					fallbackOwnerId: chat?.user_id,
					messageHasPendingAskUser,
					setTaskIds: (ids) => chatTaskLifecycle.setTaskIds(ids, taskTicket),
					markHistoryChanged: () => session.touchHistory()
				});

				await tick();
				if (signal.aborted) return false;
				if (loading) {
					let restoredPrompt: string | null = null;
					try {
						if (chatIdProp && !$temporaryChatEnabled) updateLastReadAt(chatIdProp);
						const lastMessage = session.history.currentId
							? session.history.messages[session.history.currentId]
							: null;
						if (!lastMessage || lastMessage.role !== 'assistant' || lastMessage.done) {
							await processNextInQueue(chatIdProp);
						}
						if (signal.aborted) return false;
						const restored = await restoreChatInput(
							sessionStorage.getItem(`chat-input${chatIdProp ? `-${chatIdProp}` : ''}`)
						);
						if (restored) restoredPrompt = session.prompt;
						if (signal.aborted) return false;
						await setDefaults(restored);
						if (signal.aborted) return false;
						restoreOAuthSelection();
					} finally {
						if (!signal.aborted) loading = false;
					}
					await tick();
					if (signal.aborted) return false;
					if (restoredPrompt !== null) session.composer.setText(restoredPrompt);
					if (!$page.url.searchParams.has('message')) void scrollToBottom();
					session.composer.focus({ preventScroll: true });
				}
				return true;
			}
		} finally {
			if (!signal.aborted && loading) loading = false;
		}
	}
	chat = null;
		if (!embedded) await goto('/');
		else loading = false;
		return false;
	};

	const scrollToBottom = async (behavior: ScrollBehavior = 'auto') => {
		await tick();
		if (messagesContainerElement) {
			messagesContainerElement.scrollTo({ top: messagesContainerElement.scrollHeight, behavior });
			lastScrollTop = messagesContainerElement.scrollTop;
			requestAnimationFrame(() => {
				if (messagesContainerElement && session.autoScroll) {
					messagesContainerElement.scrollTo({
						top: messagesContainerElement.scrollHeight,
						behavior
					});
					lastScrollTop = messagesContainerElement.scrollTop;
					requestAnimationFrame(() => {
						if (messagesContainerElement && session.autoScroll) {
							messagesContainerElement.scrollTo({
								top: messagesContainerElement.scrollHeight,
								behavior
							});
							lastScrollTop = messagesContainerElement.scrollTop;
						}
					});
				}
			});
		}
	};

	const scrollToTop = async () => {
		await messagesRef?.scrollToTop();
	};
	const shouldAutoScrollResponse = () =>
		session.autoScroll && ($settings?.scrollOnResponseGeneration ?? true);
	const autoScrollToBottom = () => {
		if (!shouldAutoScrollResponse()) return;
		if (!scrollRAF) {
			scrollRAF = requestAnimationFrame(async () => {
				scrollRAF = null;
				if (shouldAutoScrollResponse()) await scrollToBottom();
			});
		}
	};

	const requestQueueController = createChatRequestQueueController({
		getQueue: (targetChatId) => $chatRequestQueues[targetChatId] ?? [],
		getCurrentChatId: () => $chatId,
		getLastMessage: () =>
			session.history.currentId ? session.history.messages[session.history.currentId] : null,
		isEmbedded: () => embedded,
		updateQueues: (update) => chatRequestQueues.update(update),
		submit: (queuedPrompt, queuedFiles) => submitPrompt(queuedPrompt, queuedFiles),
		stopResponse: (processQueue) => stopResponse(processQueue),
		waitForRender: () => tick(),
		setInputFiles: (queuedFiles) => {
			session.files = queuedFiles;
		},
		setInputText: (queuedPrompt) => session.composer.setText(queuedPrompt),
		showSendError: (err) => toast.error(String(err)),
		logProcessingError: (err) => console.error(err)
	});
	const processNextInQueue = (targetChatId: string) => requestQueueController.processNext(targetChatId);

	const chatCompletedHandler = async (_chatId: string) => {
		if ($chatId == _chatId && !$temporaryChatEnabled) {
			await refreshChatList(localStorage.token);
		}
	};

	const getChatEventEmitter = async (modelId: string, activeChatId = '') =>
		setInterval(() => {
			$socket?.emit('usage', { action: 'chat', model: modelId, chat_id: activeChatId });
		}, 1000);

	const createMessagePair = async (userPrompt: string) => {
		if (isShared) return;
		session.composer.setText('');
		if (session.selectedModels.length === 0) {
			toast.error($i18n.t('Model not selected'));
			return;
		}
		const userMessageId = uuidv4();
		const responseMessages: any[] = [];
		for (const [modelIdx, modelId] of session.selectedModels.entries()) {
			const model = $models.find((m) => m.id === modelId);
			if (model) {
				const responseMessageId = uuidv4();
				responseMessages.push({
					id: responseMessageId,
					parentId: userMessageId,
					childrenIds: [],
					role: 'assistant',
					user_id: $user?.id,
					content: `[RESPONSE] ${responseMessageId}`,
					done: true,
					model: modelId,
					modelName: model.name ?? model.id,
					modelIdx,
					timestamp: Math.floor(Date.now() / 1000)
				});
			}
		}
		if (responseMessages.length === 0) {
			toast.error($i18n.t('Model not found'));
			return;
		}
		const msgs = createMessagesList(session.history, session.history.currentId);
		const parentMessage = msgs.length !== 0 ? msgs.at(-1) : null;
		const userMessage = {
			id: userMessageId,
			parentId: parentMessage ? parentMessage.id : null,
			childrenIds: responseMessages.map((m) => m.id),
			role: 'user',
			user_id: $user?.id,
			user: { id: $user?.id, name: $user?.name },
			content: userPrompt ? userPrompt : `[PROMPT] ${userMessageId}`,
			timestamp: Math.floor(Date.now() / 1000),
			models: session.selectedModels
		};
		if (parentMessage) {
			parentMessage.childrenIds.push(userMessageId);
			session.history.messages[parentMessage.id] = parentMessage;
		}
		session.history.messages[userMessageId] = userMessage;
		for (const responseMessage of responseMessages) {
			session.history.messages[responseMessage.id] = responseMessage;
		}
		session.history.currentId = responseMessages.at(-1).id;
		session.touchHistory();
		await tick();
		if (session.autoScroll) void scrollToBottom();
		if (!$chatId) await initChatHandler(session.history);
		else await saveChatHandler($chatId, session.history);
	};

	const addMessages = async ({
		modelId,
		parentId,
		messages
	}: {
		modelId: string;
		parentId: string;
		messages: any[];
	}) => {
		const model = $models.find((m) => m.id === modelId);
		let parentMessage = session.history.messages[parentId];
		let currentParentId = parentMessage ? parentMessage.id : null;
		for (const message of messages) {
			const messageId = uuidv4();
			const nextMsg =
				message.role === 'user'
					? {
							id: messageId,
							parentId: currentParentId,
							childrenIds: [],
							timestamp: Math.floor(Date.now() / 1000),
							...message
						}
					: {
							id: messageId,
							parentId: currentParentId,
							childrenIds: [],
							done: true,
							model: model?.id,
							modelName: model?.name ?? model?.id,
							modelIdx: 0,
							timestamp: Math.floor(Date.now() / 1000),
							...message
						};
			if (parentMessage) {
				parentMessage.childrenIds.push(messageId);
				session.history.messages[parentMessage.id] = parentMessage;
			}
			session.history.messages[messageId] = nextMsg;
			parentMessage = nextMsg;
			currentParentId = messageId;
		}
		session.history.currentId = currentParentId;
		session.touchHistory();
		await tick();
		if (session.autoScroll) void scrollToBottom();
		if (!$chatId) await initChatHandler(session.history);
		else await saveChatHandler($chatId, session.history);
	};

	const responseCompletionEventHandler = (data: any, message: any) => {
		message.output = applyResponseStreamEvent(message.output ?? [], data);
		if (data?.type === 'response.output_text.delta') {
			const value = data.delta ?? '';
			if (!(message.content == '' && value == '\n')) {
				message.content += value;
				if (navigator.vibrate && ($settings?.hapticFeedback ?? false)) navigator.vibrate(5);
			}
		} else if (data?.type === 'response.completed' || data?.type?.endsWith('.done')) {
			message.content = getOutputText(message.output) || message.content;
		}
		session.history.messages[message.id] = message;
		session.touchHistory();
	};

	const chatCompletionEventHandler = async (
		data: any,
		message: any,
		activeChatId: string,
		shared = false
	) => {
		const { done } = applyChatCompletionEvent(data, message, shared, {
			getOutputText,
			hapticFeedback: Boolean(navigator.vibrate && ($settings?.hapticFeedback ?? false)),
			handleError: (err, targetMessage) => handleOpenAIError(err, targetMessage),
			vibrate: (duration) => navigator.vibrate(duration),
			captureUsageCheckpoint,
			logEmptyResponse: () => console.log('Empty response')
		});
		session.history.messages[message.id] = message;
		session.touchHistory();

		if (done) {
			message.done = true;
			if ($contextCompactions[message.id] === 'in_progress') clearContextCompaction(message.id);
			if (shared) return;
			if (message.error) {
				clearContextCompaction(message.id);
				await processNextInQueue(activeChatId);
				return;
			}
			const visibleContent =
				getOutputText(message?.output) || removeAllDetails(message?.content ?? '');
			if ($settings.responseAutoCopy) void copyToClipboard(visibleContent);
			session.history.messages[message.id] = message;
			session.touchHistory();
			await tick();
			if (shouldAutoScrollResponse()) void scrollToBottom();
			void chatCompletedHandler(activeChatId);
			await processNextInQueue(activeChatId);
		}
	};

	const submitPrompt = async (inputContent: string, inputFiles: any[]) => {
		const _files = cloneSnapshot(inputFiles);
		session.chatFiles = collectTrackedChatFiles(session.chatFiles, _files);
		const userMessageId = uuidv4();
		insertSubmittedUserMessage(session.history, {
			id: userMessageId,
			content: inputContent,
			files: _files,
			timestamp: Math.floor(Date.now() / 1000),
			models: session.selectedModels,
			userId: $user?.id,
			userName: $user?.name
		});
		session.touchHistory();
		session.composer.focus({ preventScroll: true });
		saveSessionSelectedModels();
		return await sendMessage(session.history, userMessageId);
	};

	const manualContextCompactionController = createManualContextCompactionController({
		isEnabled: () => contextCompactionEnabled,
		getChatId: () => $chatId,
		getCurrentMessage: () => ({
			id: session.history.currentId,
			message: session.history.currentId
				? session.history.messages?.[session.history.currentId]
				: undefined
		}),
		isGenerating: () => generating,
		hasPendingTasks: () => Boolean(taskIds?.length),
		getModelId: () =>
			session.atSelectedModel?.id ?? session.selectedModels.find((modelId) => modelId),
		isInProgress: (messageId) => $contextCompactions[messageId] === 'in_progress',
		markInProgress: (messageId) => {
			$contextCompactions = { ...$contextCompactions, [messageId]: 'in_progress' };
		},
		clearStatus: clearContextCompaction,
		markError: (messageId, err) => {
			$contextCompactions = { ...$contextCompactions, [messageId]: { error: err } };
		},
		getToken: () => localStorage.token,
		translate: (key) => $i18n.t(key),
		notify: (kind, text) => (kind === 'warning' ? toast.warning(text) : toast.message(text)),
		compactChat: compactChatById,
		setServerContextUsage: (usage) => {
			serverContextUsage = usage ?? serverContextUsage;
		},
		loadChat: () => loadChat(),
		getErrorMessage: (err, fallback) =>
			String((err as any)?.detail ?? (err as any)?.message ?? fallback),
		focus: () => session.composer.focus({ preventScroll: true })
	});
	const handleManualCompact = manualContextCompactionController.compact;

	const handleStatusCommand = () => {
		void session.composer.showStatus();
		session.composer.focus({ preventScroll: true });
	};

	const handleModelCommand = (modelId = '') => {
		if (!modelId) {
			const currentModels = (
				session.atSelectedModel?.id ? [session.atSelectedModel.id] : session.selectedModels
			).filter(Boolean);
			toast.message(
				currentModels.length
					? `Current model: ${currentModels.join(', ')}`
					: $i18n.t('Model not selected')
			);
			session.composer.setText('');
			session.prompt = '';
			session.composer.focus({ preventScroll: true });
			return;
		}
		const model = $models.find((m) => m.id === modelId);
		if (!model) {
			toast.error(`Model not found: ${modelId}`);
			session.composer.setText('');
			session.prompt = '';
			session.composer.focus({ preventScroll: true });
			return;
		}
		session.atSelectedModel = undefined;
		session.selectedModels = [model.id];
		void saveControls(session.selectedModels);
		saveSessionSelectedModels();
		toast.success(`Model switched to: ${model.id}`);
		session.composer.setText('');
		session.prompt = '';
		session.composer.focus({ preventScroll: true });
	};

	const handleForkChat = async (messageId: string | null = null) => {
		if (!$chatId || $temporaryChatEnabled || !session.history?.currentId) {
			toast.message($i18n.t('No chat to fork'));
			return;
		}
		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true))) {
			toast.error($i18n.t('Access prohibited'));
			return;
		}
		const forkedMessage = session.history.messages?.[messageId ?? session.history.currentId];
		if (
			generating ||
			taskIds?.length ||
			(forkedMessage?.role === 'assistant' && !forkedMessage.done)
		) {
			toast.warning($i18n.t('Wait for the current response to finish before forking.'));
			return;
		}
		const toastId = toast.loading($i18n.t('Forking chat...'));
		try {
			const result = await forkChatById(
				localStorage.token,
				$chatId,
				messageId ?? session.history.currentId
			);
			if (result?.id) {
				if (!embedded) {
					await goto(`/c/${result.id}`);
					await refreshChatList(localStorage.token, { refreshPinned: true });
				}
				toast.success($i18n.t('Chat forked'), { id: toastId });
			} else {
				toast.error($i18n.t('Failed to fork chat'), { id: toastId });
			}
		} catch (err) {
			toast.error(`${err}`, { id: toastId });
		} finally {
			session.composer.focus({ preventScroll: true });
		}
	};

	const chatCommandController = createChatCommandController({
		clearInput: () => {
			session.composer.setText('');
			session.prompt = '';
		},
		compact: handleManualCompact,
		showStatus: handleStatusCommand,
		isSideChatAllowed: () => sideChatAllowed,
		canStartSideChat: () => !embedded && Boolean($chatId) && Boolean(session.history.currentId),
		hasSingleModelSelected: () =>
			session.selectedModels.length === 1 && Boolean(session.selectedModelIds[0]),
		getParentChatId: () => $chatId,
		openSideChat: (parentId, promptText) => {
			sideChatRequest.set({ parentId, prompt: promptText });
			showTabs.set('side');
		},
		fork: () => handleForkChat(),
		switchModel: handleModelCommand,
		notifyError: (message) => toast.error(message),
		translate: (key) => $i18n.t(key)
	});

	const getChatId = async (_history: ChatHistory) => {
		let _chatId = $chatId;
		if (!_chatId) {
			if (embedded && onCreateEmbeddedChat) {
				const createdChat = await onCreateEmbeddedChat();
				if (!createdChat?.id) {
					toast.error($i18n.t('Failed to create chat'));
					return null;
				}
				if (session.history !== _history) return null;
				chat = createdChat;
				_chatId = createdChat.id;
				loadedChatIdProp = _chatId;
				chatId.set(_chatId);
				chatTitle.set(createdChat?.chat?.title ?? createdChat?.title ?? $i18n.t('Chat'));
				const nextParams = cloneSnapshot(createdChat?.chat?.params ?? {});
				delete nextParams.note_id;
				session.params = nextParams;
				session.chatFiles = mergeTrackedFiles(session.chatFiles, createdChat?.chat?.files ?? []);
				await onSelectEmbeddedChat?.(_chatId);
			} else if ($temporaryChatEnabled) {
				_chatId = createTemporaryChatId($socket?.id);
				chatId.set(_chatId);
			}
			await tick();
		}
		if (session.history !== _history) return null;
		return _chatId;
	};

	const submitHandler = async (userPrompt: string) => {
		if (embedded && onBeforeNoteSubmit) {
			try {
				await onBeforeNoteSubmit();
			} catch (err) {
				toast.error(String(err));
				return { status: 'rejected' };
			}
		}
		if (processing === 'uploading') return { status: 'deferred' };
		typingPresence.emitTyping(false);

		const _selectedModels = session.selectedModels.map((modelId) =>
			$models.map((m) => m.id).includes(modelId) ? modelId : ''
		);
		if (!equal(session.selectedModels, _selectedModels)) {
			session.selectedModels = _selectedModels;
		}

		const commandResult = chatCommandController.handle(userPrompt);
		if (typeof commandResult === 'boolean') {
			if (commandResult) return { status: 'rejected' };
		} else if (await commandResult) {
			return { status: 'rejected' };
		}

		const gate = evaluateChatSubmission({
			pendingOAuthIntegration: pendingOAuthTools.length > 0,
			prompt: userPrompt,
			currentFileCount: session.files.length,
			hasUnselectedModel: session.selectedModels.includes(''),
			getVariables: () => {
				const form = getChatVariablesForm(
					session.selectedModelIds,
					session.chatVariables,
					$models
				);
				return {
					conflicts: form.conflicts.length,
					missing: form.missing,
					empty: form.empty
				};
			},
			maximumFileCount: $config?.file?.max_count ?? null,
			chatFileCount: session.chatFiles.length,
			needsWebSearchConfirmation: Boolean(
				$config?.features?.enable_web_search_confirmation && webSearchActive && !webSearchConfirmed
			)
		});
		if (gate.status === 'rejected') {
			switch (gate.reason) {
				case 'integration-required':
					toast.warning(
						$i18n.t('Please connect all required integrations before sending a message')
					);
					break;
				case 'prompt-required':
					toast.error($i18n.t('Please enter a prompt'));
					break;
				case 'model-not-selected':
					toast.error($i18n.t('Model not selected'));
					break;
				case 'chat-variables-conflict':
					session.showChatVariablesModal = true;
					toast.error($i18n.t('Chat Variables have conflicting model definitions'));
					break;
				case 'file-limit':
					toast.error(
						$i18n.t(`You can only chat with a maximum of {{maxCount}} file(s) at a time.`, {
							maxCount: gate.maximum
						})
					);
					break;
			}
			return { status: 'rejected' };
		}
		if (gate.status === 'deferred') {
			if (gate.reason === 'chat-variables-input') {
				session.showChatVariablesModal = true;
			} else {
				pendingWebSearchPrompt = userPrompt ?? '';
				openWebSearchConfirm();
			}
			return { status: 'deferred' };
		}

		const currentHistory = session.history;
		return await executeChatSubmission({
			prompt: userPrompt,
			history: currentHistory,
			bridgeRequest: null,
			isCurrentHistory: (candidateHistory) => session.history === candidateHistory,
			resolveChatId: getChatId,
			ensureChatId: initChatHandler,
			hasPendingFiles: () =>
				session.files.some((file) => file.status === 'pending' && file.file instanceof File),
			uploadPendingFiles: async (sessionId) => await session.composer.uploadPendingFiles(sessionId),
			setProcessing: (state) => (processing = state),
			notifyPreparationError: (err) => toast.error(`${err}`),
			getQueuedMessages: () => $chatRequestQueues[$chatId] ?? [],
			getCurrentFiles: () => session.files,
			isAssistantGenerating: () => {
				const lastMessage = session.history.currentId
					? session.history.messages[session.history.currentId]
					: null;
				return Boolean(lastMessage && lastMessage.role === 'assistant' && !lastMessage.done);
			},
			isMessageQueueEnabled: () => $settings?.enableMessageQueue ?? true,
			createRequestId: uuidv4,
			enqueueRequest: (request) =>
				chatRequestQueues.update((q) => ({
					...q,
					[$chatId]: [...(q[$chatId] ?? []), request]
				})),
			cloneFiles: (currentFiles) => cloneSnapshot(currentFiles),
			clearQueuedInput: () => {
				session.composer.setText('');
				session.prompt = '';
				session.files = [];
			},
			stopResponse,
			waitForRender: tick,
			prepareFinalInput: () => {
				session.composer.setText('');
				session.prompt = '';
				const submittedFiles = cloneSnapshot(session.files);
				session.files = [];
				session.composer.setText('');
				return submittedFiles;
			},
			submit: submitPrompt
		});
	};

	const sendMessage = async (
		_history: ChatHistory,
		parentId: string,
		{
			messages = null,
			modelId = null,
			modelIdx = null,
			regenerationPrompt = null,
			regenerationMessageId = null
		}: {
			messages?: any[] | null;
			modelId?: string | null;
			modelIdx?: number | null;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
		} = {}
	) => {
		if (session.autoScroll) void scrollToBottom();
		const _chatId = JSON.parse(JSON.stringify($chatId));
		_history = cloneSnapshot(_history);

		if (!modelId && session.atSelectedModel) {
			session.selectedModels = [session.atSelectedModel.id];
			session.atSelectedModel = undefined;
		}
		const targetModelIds = modelId ? [modelId] : session.selectedModels;
		if (!modelId && session.history.messages[parentId]) {
			session.history.messages[parentId].models = [...targetModelIds];
		}

		const { responseMessages, messageIdsList } = buildAssistantResponseEntries({
			selectedModelIds: targetModelIds,
			availableModels: $models,
			parentId,
			userId: $user?.id,
			modelIdxOverride: modelIdx,
			createId: uuidv4,
			timestampSeconds: Math.floor(Date.now() / 1000)
		});
		for (const responseMessage of responseMessages) {
			session.history.messages[responseMessage.id] = responseMessage;
			session.history.currentId = responseMessage.id;
			if (parentId !== null && session.history.messages[parentId]) {
				session.history.messages[parentId].childrenIds = [
					...session.history.messages[parentId].childrenIds,
					responseMessage.id
				];
			}
		}
		session.touchHistory();
		await tick();
		_history = cloneSnapshot(session.history);

		for (const mid of targetModelIds) {
			const model = $models.find((m) => m.id === mid);
			if (model) {
				const hasImages = createMessagesList(_history, parentId).some((message) =>
					message.files?.some(
						(file: any) => file.type === 'image' || isRasterImageContentType(file?.content_type)
					)
				);
				if (hasImages && !((model.info?.meta?.capabilities as any)?.vision ?? true)) {
					toast.error(
						$i18n.t('Model {{modelName}} is not vision capable', {
							modelName: model.name ?? model.id
						})
					);
				}
			}
		}

		const primaryModelId = targetModelIds[0];
		const primaryModel = $models.find((m) => m.id === primaryModelId);
		const primaryResponseMessageId = messageIdsList[0]?.message_id;
		let submittedTaskIds: string[] = [];

		if (primaryModel && primaryResponseMessageId) {
			const chatEventEmitter = await getChatEventEmitter(primaryModel.id, _chatId);
			try {
				void scrollToBottom();
				const completion = await sendMessageSocket(
					primaryModel,
					messages && messages.length > 0
						? messages
						: createMessagesList(_history, primaryResponseMessageId),
					_history,
					primaryResponseMessageId,
					_chatId,
					{
						messageIdsList: messageIdsList.length > 0 ? messageIdsList : undefined,
						regenerationPrompt,
						regenerationMessageId
					}
				);
				submittedTaskIds =
					completion?.task_ids ?? (completion?.task_id ? [completion.task_id] : []);
			} finally {
				if (chatEventEmitter) clearInterval(chatEventEmitter);
			}
		}
		return {
			status: 'submitted' as const,
			chatId: $chatId,
			userMessageId: parentId,
			assistantMessageId: primaryResponseMessageId,
			taskIds: submittedTaskIds
		};
	};

	const getFeatures = () =>
		buildChatRequestFeatures({
			config: $config,
			user: $user,
			codeInterpreterEnabled: session.codeInterpreterEnabled,
			webSearchActive,
			settingsMemory: $settings?.memory
		});

	const sendMessageSocket = async (
		model: any,
		_messages: any[],
		_history: ChatHistory,
		responseMessageId: string,
		_chatId: string,
		{
			messageIdsList,
			regenerationPrompt,
			regenerationMessageId,
			continueResponse = false,
			continuationId
		}: {
			messageIdsList?: Array<{ model_id: string; message_id: string }>;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
			continueResponse?: boolean;
			continuationId?: string;
		} = {}
	) => {
		const responseMessage = _history.messages[responseMessageId];
		const userMessage = _history.messages[responseMessage.parentId];
		const chatRequestFiles = buildChatRequestFiles({
			chatFiles: session.chatFiles,
			messages: _messages,
			userFiles: userMessage?.files ?? [],
			cloneTrackedFiles: (trackedFiles) => cloneSnapshot(trackedFiles),
			isRasterImageContentType,
			equal
		});
		session.chatFiles = chatRequestFiles.chatFiles;
		const reqFiles = chatRequestFiles.files;

		void scrollToBottom();
		await tick();

		let userLocation;
		if ($settings?.userLocation) {
			userLocation = await getAndUpdateUserLocation(localStorage.token).catch((err) => {
				console.error(err);
				return undefined;
			});
		}

		const stream =
			(model?.info as any)?.params?.stream_response ??
			(session.params as any)?.stream_response ??
			($settings?.params as any)?.stream_response ??
			true;
		const messages = buildChatRequestMessages({
			systemPrompt: (session.params as any)?.system || ($settings as any).system,
			isTemporaryChat: Boolean($temporaryChatEnabled),
			historyMessages: _messages,
			processDetails,
			isRasterImageContentType
		});
		const toolRouting = buildChatRequestToolRouting({
			selectedToolIds: session.selectedToolIds,
			selectedSkillIds: session.selectedSkillIds,
			enableToolServers: $config?.features?.enable_tool_servers,
			enableTools: $config?.features?.enable_tools,
			toolServers: $toolServers
		});
		const useChatVariablesFallback =
			!_chatId || $temporaryChatEnabled || isTemporaryChatId(_chatId);

		const requestPayload = buildChatRequestPayload({
			stream,
			modelId: model.id,
			messages,
			settingsParams: $settings?.params,
			modelParams: session.params,
			stop: normalizeStopTokens(
				(session.params as any)?.stop ?? ($settings?.params as any)?.stop
			),
			files: reqFiles,
			embedded,
			noteFiles,
			toolRouting,
			features: getFeatures(),
			variables: getPromptVariables(
				$user?.name,
				$settings?.userLocation ? userLocation : undefined,
				$user?.email
			),
			includeChatVariables: useChatVariablesFallback,
			chatVariables: session.chatVariables,
			modelItem: $models.find((m) => m.id === model.id),
			sessionId: $socket?.id,
			chatId: _chatId,
			folderId: $selectedFolder?.id ?? undefined,
			responseMessageId,
			messageIdsList,
			userMessage,
			regenerationPrompt,
			regenerationMessageId,
			continueResponse,
			continuationId,
			backgroundTasks: {
				...(!$temporaryChatEnabled &&
				(!_chatId ||
					((userMessage?.parentId ?? null) === null &&
						createMessagesList(_history, responseMessageId).length === 2))
					? {
							title_generation: $settings?.title?.auto ?? true,
							tags_generation: $settings?.autoTags ?? true
						}
					: {}),
				follow_up_generation: $settings?.autoFollowUps ?? true
			}
		});

		const res = await generateOpenAIChatCompletion(
			localStorage.token,
			requestPayload,
			`${WEAI_BASE_URL}/api`
		).catch((err) =>
			applyChatRequestFailure({
				error: err,
				responseMessageId,
				responseMessage,
				history: session.history,
				translate: (key) => $i18n.t(key),
				notify: (message) => toast.error(message)
			})
		);

		const responseOutcome = await handleChatCompletionResponse({
			response: res,
			responseMessageId,
			responseMessage,
			messageIdsList,
			messages: session.history.messages,
			onError: handleOpenAIError,
			onToolCallResolved
		});

		if (responseOutcome === 'success') {
			await adoptChatResponse({
				responseChatId: res.chat_id,
				requestChatId: _chatId,
				activeChatId: $chatId,
				hasResponseMessage: !!session.history.messages[responseMessageId],
				userMessage,
				parentMessage: session.history.messages[userMessage?.id],
				queueStore: chatRequestQueues,
				temporaryChatEnabled: Boolean($temporaryChatEnabled),
				embedded,
				token: localStorage.token,
				params: session.params,
				setChatId: (id) => chatId.set(id),
				getDraft: getChatInputDraft,
				saveDraft,
				replaceUrl: (url) => window.history.replaceState(window.history.state, '', url),
				refreshChatList,
				updateChatParams,
				processNextInQueue
			});
		}

		if (
			!$temporaryChatEnabled &&
			$chatId &&
			!isTemporaryChatId($chatId) &&
			shouldReloadChatAfterCompletion({
				response: res,
				responseOutcome,
				hasSocketSession: Boolean(requestPayload.session_id && $socket?.connected),
				responseMessageId,
				messageIdsList,
				messages: session.history.messages
			})
		) {
			await loadChat();
		}

		await tick();
		if (shouldAutoScrollResponse()) void scrollToBottom();
		return res;
	};

	const handleOpenAIError = (err: any, responseMessage: any) => {
		applyOpenAIResponseError({
			error: err,
			responseMessage,
			history: session.history,
			getErrorMessage,
			fallbackMessage: $i18n.t('Server connection failed'),
			notify: (message) => toast.error(message)
		});
	};

	const stopResponse = async (processQueue = true, messageId = session.history.currentId) => {
		const responseMessage = messageId ? session.history.messages[messageId] : null;
		if (responseMessage && (responseMessage.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id) {
			return;
		}
		cancelBrowserInteractions();
		const hasTaskIds = (taskIds?.length ?? 0) > 0;
		const hasPendingAssistantResponse =
			!!$chatId &&
			(hasTaskIds || (responseMessage?.role === 'assistant' && responseMessage?.done !== true));

		if (hasTaskIds || hasPendingAssistantResponse) {
			if ($chatId) {
				await stopTasksByChatId(localStorage.token, $chatId).catch((err) => {
					toast.error(`${err}`);
					return null;
				});
			} else {
				for (const taskId of taskIds ?? []) {
					await stopTask(localStorage.token, taskId).catch((err) => {
						toast.error(`${err}`);
						return null;
					});
				}
			}
			chatTaskLifecycle.setTaskIds(null);
			if (responseMessage?.parentId && session.history.messages[responseMessage.parentId]) {
				for (const childId of session.history.messages[responseMessage.parentId].childrenIds) {
					session.history.messages[childId].done = true;
					clearContextCompaction(childId);
				}
				session.touchHistory();
			}
			if (shouldAutoScrollResponse()) void scrollToBottom();
		}

		if (generating) {
			generating = false;
			generationController?.abort();
			generationController = null;
		}
		if (processQueue) await processNextInQueue($chatId);
	};

	const submitMessage = async (parentId: string | null, userPrompt: string) => {
		const userMessageId = uuidv4();
		const userMessage = {
			id: userMessageId,
			parentId,
			childrenIds: [],
			role: 'user',
			user_id: $user?.id,
			user: { id: $user?.id, name: $user?.name },
			content: userPrompt,
			models: session.selectedModels,
			timestamp: Math.floor(Date.now() / 1000)
		};
		if (parentId !== null) {
			session.history.messages[parentId].childrenIds = [
				...session.history.messages[parentId].childrenIds,
				userMessageId
			];
		}
		session.history.messages[userMessageId] = userMessage;
		session.history.currentId = userMessageId;
		session.touchHistory();
		await tick();
		if (session.autoScroll) void scrollToBottom();
		await sendMessage(session.history, userMessageId);
	};

	const regenerateResponse = async (message: any, suggestionPrompt: string | null = null) => {
		if (!session.history.currentId) return;
		const userMessage = session.history.messages[message.parentId];
		if (!userMessage) {
			toast.error($i18n.t('Parent message not found'));
			return;
		}
		if (session.autoScroll) void scrollToBottom();
		const currentModels = session.atSelectedModel
			? [session.atSelectedModel.id]
			: session.selectedModels;
		const options = {
			...(suggestionPrompt
				? {
						messages: createMessagesList(session.history, message.id),
						regenerationPrompt: suggestionPrompt,
						regenerationMessageId: message.id
					}
				: {}),
			...((userMessage.models ?? currentModels).length > 1 && currentModels.length > 1
				? {
						modelId: currentModels[message.modelIdx ?? 0] ?? message.model,
						modelIdx: message.modelIdx
					}
				: {})
		};
		userMessage.models = [...currentModels];
		await sendMessage(session.history, userMessage.id, options);
	};

	const continueResponse = async (message: any) => {
		const _chatId = JSON.parse(JSON.stringify($chatId));
		if (session.history.messages[message.id]?.done === true) {
			const responseMessage = session.history.messages[message.id];
			responseMessage.done = false;
			session.touchHistory();
			await tick();
			const model = $models.find(
				(m) => m.id === (responseMessage?.selectedModelId ?? responseMessage.model)
			);
			if (model) {
				await sendMessageSocket(
					model,
					createMessagesList(session.history, responseMessage.id),
					session.history,
					responseMessage.id,
					_chatId,
					{ continueResponse: true, continuationId: uuidv4() }
				);
			}
		}
	};

	const mergeResponses = async (messageId: string, responses: any[], _chatId: string) => {
		const message = session.history.messages[messageId];
		const mergedResponse = { status: true, content: '' };
		message.merged = mergedResponse;
		session.history.messages[messageId] = message;
		session.touchHistory();
		try {
			generating = true;
			const [res, controller] = await generateMoACompletion(
				localStorage.token,
				message.model ?? '',
				message.parentId ? session.history.messages[message.parentId].content : '',
				responses
			);
			if (res && res.ok && res.body && generating) {
				generationController = controller as AbortController;
				const textStream = await createOpenAITextStream(
					res.body,
					Boolean($settings?.splitLargeChunks ?? false)
				);
				for await (const update of textStream) {
					const { value, done, error } = update;
					if (error || done) {
						generating = false;
						generationController = null;
						break;
					}
					if (!(mergedResponse.content == '' && value == '\n')) {
						mergedResponse.content += value;
						session.history.messages[messageId] = message;
						session.touchHistory();
					}
					autoScrollToBottom();
				}
				await saveChatHandler(_chatId, session.history);
			}
		} catch (err) {
			console.error(err);
		}
	};

	const initChatHandler = async (_history: ChatHistory) => {
		let _chatId = $chatId;
		const selectedFolderId = $selectedFolder?.id;
		if (!$temporaryChatEnabled) {
			const createdChat = await createNewChat(
				localStorage.token,
				{
					id: _chatId,
					title: $i18n.t('New Chat'),
					models: session.selectedModels,
					system: ($settings as any).system ?? undefined,
					params: session.params,
					history: _history,
					messages: createMessagesList(_history, _history.currentId),
					tags: [],
					timestamp: Date.now()
				},
				$selectedFolder?.id,
				session.chatVariables
			);
			if (!createdChat?.id) throw new Error($i18n.t('Failed to create chat'));
			if (session.history !== _history || $chatId !== _chatId) return '';
			chat = createdChat;
			_chatId = chat.id;
			chatId.set(_chatId);
			if (!embedded) {
				void saveDraft(getChatInputDraft(), _chatId, false);
				window.history.replaceState(window.history.state, '', `/c/${_chatId}`);
			}
			await tick();
			if (!embedded) await refreshChatList(localStorage.token);
			if (selectedFolderId) await refreshFolderChatLists(selectedFolderId, chat);
			selectedFolder.set(null);
		} else {
			_chatId = isTemporaryChatId(_chatId) ? _chatId : createTemporaryChatId($socket?.id);
			chatId.set(_chatId);
		}
		await tick();
		return _chatId;
	};

	const saveChatHandler = async (_chatId: string, currentHistory: ChatHistory) => {
		if (isShared) return;
		if ($chatId == _chatId && !$temporaryChatEnabled) {
			chat = await updateChatById(localStorage.token, _chatId, {
				models: session.selectedModels,
				history: currentHistory,
				messages: createMessagesList(currentHistory, currentHistory.currentId),
				files: session.chatFiles
			});
		}
	};

	const saveParam = async (key: string, value: unknown) => {
		if (isShared || !$chatId || $temporaryChatEnabled || isTemporaryChatId($chatId)) return;
		await updateChatParams(localStorage.token, $chatId, { [key]: value }).catch((err) => {
			toast.error(`${err}`);
		});
	};

	const saveControls = async (modelsToSave: string[] | null = null) => {
		if (isShared) return;
		if (!$chatId || $temporaryChatEnabled || chat?.id !== $chatId) return;
		if (!modelsToSave?.length || !modelsToSave.every(Boolean)) modelsToSave = null;
		if (!modelsToSave && equal(session.chatFiles, chat.chat?.files ?? [])) return;
		const id = $chatId;
		const res = await updateChatById(localStorage.token, id, {
			files: session.chatFiles,
			...(modelsToSave ? { models: modelsToSave } : {})
		}).catch((err) => {
			console.error('[controls autosave]', err);
			return null;
		});
		if (res && $chatId === id) chat = res;
	};

	const draftController = createChatDraftController({
		setItem: (key, value) => sessionStorage.setItem(key, value),
		removeItem: (key) => sessionStorage.removeItem(key)
	});
	const getDraftChatId = () => chatIdProp || $chatId || null;
	const getChatInputDraft = () =>
		prepareChatInputDraft({
			prompt: session.prompt,
			files: session.files,
			selectedToolIds: session.selectedToolIds,
			selectedSkillIds: session.selectedSkillIds,
			webSearchEnabled: session.webSearchEnabled,
			codeInterpreterEnabled: session.codeInterpreterEnabled
		});
	const saveDraft = draftController.save;
	const clearDraft = draftController.clear;

	const oauthRedirectHandler = async (
		tool: { id: string; serverId: string; authType?: string | null },
		draft = getChatInputDraft()
	) => {
		await tick();
		saveSessionSelectedModels();
		try {
			await draftController.saveForOAuth(
				prepareOAuthChatInputDraft({ ...draft, files: session.files }),
				getDraftChatId()
			);
			await initiateOAuthRedirect(tool);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		}
	};

	const moveChatHandler = async (targetChatId: string, folderId: string) => {
		if (targetChatId && folderId) {
			const res = await updateChatFolderIdById(
				localStorage.token,
				targetChatId,
				folderId
			).catch((err) => {
				toast.error(`${err}`);
				return null;
			});
			if (res) {
				await refreshChatList(localStorage.token, { refreshPinned: true });
				await refreshFolderChatLists();
				toast.success($i18n.t('Chat moved successfully'));
			}
		} else {
			toast.error($i18n.t('Failed to move chat'));
		}
	};

	const archiveChatHandler = async (id: string) => {
		try {
			const res = await archiveChatById(localStorage.token, id);
			void initNewChat();
			await goto('/');
			await refreshChatList(localStorage.token, { refreshPinned: true });
			await refreshFolderChatLists();
			toast.success(res?.archived ? $i18n.t('Chat archived.') : $i18n.t('Chat unarchived.'));
		} catch (err) {
			console.error('Error archiving chat:', err);
			toast.error($i18n.t('Failed to archive chat.'));
		}
	};

	const confirmWebSearch = async () => {
		const userPrompt = pendingWebSearchPrompt;
		pendingWebSearchPrompt = null;
		webSearchConfirmed = true;
		if (userPrompt !== null) await submitHandler(userPrompt);
		else session.webSearchEnabled = true;
	};

	const deleteChatHandler = async () => {
		showDeleteConfirm = true;
	};

	const confirmDeleteChat = async () => {
		const id = $chatId;
		if (!id) return;
		try {
			const res = await deleteChatById(localStorage.token, id);
			if (res) {
				void initNewChat();
				await goto('/');
				await refreshChatList(localStorage.token, { refreshPinned: true });
				await refreshFolderChatLists();
				allTags.set(await getAllTags(localStorage.token));
				toast.success($i18n.t('Chat deleted.'));
			}
		} catch (err) {
			console.error('Error deleting chat:', err);
			toast.error(`${err}`);
		}
	};

	// Reactive effects (reading triggers cleanly, invoking actions via untrack)
	$effect(() => {
		const id = chatIdProp;
		if (id && id !== loadedChatIdProp) {
			noteChatDebug('chatIdProp changed; loading linked chat', {
				previousChatIdProp: loadedChatIdProp
			});
			loadedChatIdProp = id;
			untrack(() => void navigateHandler());
		}
	});
	$effect(() => {
		if (embedded && embeddedDraftKey && embeddedDraftKey !== currentDraftKey) {
			noteChatDebug('embedded draft requested', { embeddedDraftKey });
			currentDraftKey = embeddedDraftKey;
			untrack(() => void initEmbeddedDraft());
		}
	});
	$effect(() => {
		const isReady = !loading && !$temporaryChatEnabled && $chatId && session.chatFiles;
		if (isReady) {
			untrack(() => {
				clearTimeout(saveControlsTimer);
				saveControlsTimer = setTimeout(saveControls, 400);
			});
		}
	});
	$effect(() => {
		const modelSearchParam =
			$page.url.searchParams.get('models') || $page.url.searchParams.get('model');
		if (
			chatIdProp === '' &&
			$models.length > 0 &&
			!session.selectedModels?.some((modelId) => modelId) &&
			!modelSearchParam
		) {
			untrack(() => {
				const fallbackModels = normalizeSelectedModels(session.selectedModels);
				if (!equal(fallbackModels, session.selectedModels)) {
					session.selectedModels = fallbackModels;
					if (!loading && !modelDefaults) void setDefaults();
				}
			});
		}
	});
	$effect(() => {
		if (
			!settingDefaults &&
			$chatId &&
			autoEnabledDriveMcpForChatId !== $chatId &&
			($tools?.length ?? 0) > 0 &&
			hasDriveFileAttachment(session.chatFiles, session.history?.messages)
		) {
			untrack(() => {
				const driveMcpToolIds = getChatDriveWorkspaceToolIds();
				if (driveMcpToolIds.length > 0) {
					const missingDriveTools = driveMcpToolIds.filter(
						(id) => !session.selectedToolIds.includes(id)
					);
					if (missingDriveTools.length > 0) {
						session.selectedToolIds = [...session.selectedToolIds, ...missingDriveTools];
					}
					autoEnabledDriveMcpForChatId = $chatId;
				}
			});
		}
	});
	$effect(() => {
		const ids = session.selectedModelIds;
		if (!loading && modelDefaults && !equal(ids, defaultsModelIds)) {
			untrack(() => void setDefaults(true));
		}
	});
	$effect(() => {
		if (!webSearchActive) untrack(() => resetWebSearchConfirmation());
	});
	$effect(() => {
		if (compactionChatId !== $chatId) {
			compactionChatId = $chatId;
			untrack(() => contextCompactions.set({}));
		}
	});
	$effect(() => {
		if (a2uiChatId !== $chatId) {
			const previousChatId = a2uiChatId;
			a2uiChatId = $chatId;
			untrack(() => {
				if (previousChatId && previousChatId !== $chatId) {
					resetA2UISurfaces();
					clearExpandedA2UIForChat(previousChatId);
				}
			});
		}
	});
	$effect(() => {
		const currentHistory = session.history;
		untrack(() => {
			const payloads = extractChronologicalA2UIPayloads(currentHistory);
			let signature = '';
			if (payloads.length > 0) {
				try {
					signature = JSON.stringify(payloads);
				} catch {
					signature = String(payloads.length);
				}
			}
			if (signature !== lastA2UIEmbedSignature) {
				lastA2UIEmbedSignature = signature;
				a2uiRegistry.reconcileFromMessagePayloads(payloads);
			}
		});
	});
	$effect(() => {
		if (isShared && chat?.user_id) {
			const ownerId = chat.user_id;
			untrack(() => void resolveChatOwner(ownerId));
		} else {
			chatOwner = null;
		}
	});
	$effect(() => {
		if (!session.prompt.trim()) {
			untrack(() => typingPresence.emitTyping(false));
		}
	});
	$effect(() => {
		const activeSocket = $socket;
		const id = $chatId;
		const temp = Boolean($temporaryChatEnabled);
		untrack(() => syncChatRoom(activeSocket, id, temp));
	});
	$effect(() => {
		const modelsList = session.selectedModels;
		if (modelsList && chatIdProp !== '') {
			untrack(() => saveSessionSelectedModels());
		}
	});
	$effect(() => {
		if (!embedded && !loading && messagesRef && chat && chat.id === $page.params.id) {
			const target = $page.url.searchParams.get('message');
			const chatKey = `${chat.id}:${target}`;
			untrack(() => {
				if (target && session.history.messages[target] && chatKey !== revealedSearchMessage) {
					revealedSearchMessage = chatKey;
					session.autoScroll = false;
					session.history.currentId = getDeepestChildId(session.history, target);
					session.touchHistory();
					void tick().then(() => messagesRef?.scrollToMessage(target));
				} else if (!target) {
					revealedSearchMessage = '';
				}
			});
		}
	});
	$effect(() => {
		const currentHistory = session.history;
		untrack(() => onHistoryChange(currentHistory));
	});

	afterNavigate(({ to }) => {
		if (!embedded && !chatIdProp && to?.url.pathname === '/' && ($chatId || session.history.currentId)) {
			void initNewChat();
		}
	});

	onMount(() => {
		loading = true;
		window.addEventListener('message', onMessageHandler);
		$socket?.on('events', chatEventHandler);
		$socket?.on('connect', handleSocketConnect);
		$socket?.on('disconnect', typingPresence.clearTyping);
		$socket?.on('disconnect', typingPresence.clearPresence);
		$socket?.on('disconnect', cancelBrowserInteractions);

		if ($page.url.pathname === '/' || $page.url.pathname.startsWith('/folders/')) {
			void tick().then(initNewChat);
		}

		const showArtifactsSubscribe = showArtifacts.subscribe((value) => {
			if (value) getContents();
		});
		const selectedFolderSubscribe = selectedFolder.subscribe(async (folder) => {
			await tick();
			if (!session.history.currentId && folder) {
				const folderModels = normalizeSelectedModels(folder.data?.model_ids ?? []);
				if (!equal(session.selectedModels, folderModels)) {
					session.selectedModels = folderModels;
				}
			}
		});

		const storageChatInput = sessionStorage.getItem(
			`chat-input${chatIdProp ? `-${chatIdProp}` : ''}`
		);
		const init = async () => {
			if (!chatIdProp) {
				loading = false;
				await tick();
			}
			if (storageChatInput) {
				session.prompt = '';
				session.composer.setText('');
				session.files = [];
				session.selectedToolIds = [];
				session.selectedSkillIds = [];
				session.webSearchEnabled = false;
				session.codeInterpreterEnabled = false;
				await restoreChatInput(storageChatInput);
			}
			session.composer.focus({ preventScroll: true });
		};
		void init();

		return () => {
			try {
				cancelBrowserInteractions();
				clearTimeout(saveControlsTimer);
				void saveControls();
				if (chatIdProp && !$temporaryChatEnabled) updateLastReadAt(chatIdProp);
				showArtifactsSubscribe();
				selectedFolderSubscribe();
				typingPresence.clearTyping();
				typingPresence.clearPresence();
				if (joinedChatId && $socket?.connected) {
					$socket.emit('events:chat', { chat_id: joinedChatId, data: { type: 'leave' } });
				}
				joinedChatId = '';
				chatId.set('');
				chatTitle.set('');
				window.removeEventListener('message', onMessageHandler);
				$socket?.off('events', chatEventHandler);
				$socket?.off('connect', handleSocketConnect);
				$socket?.off('disconnect', typingPresence.clearTyping);
				$socket?.off('disconnect', typingPresence.clearPresence);
				$socket?.off('disconnect', cancelBrowserInteractions);
				contextCompactions.set({});
			} catch (e) {
				console.error(e);
			}
		};
	});
</script>

<svelte:head>
	<title>
		{$settings.showChatTitleInTab !== false && $chatTitle
			? `${$chatTitle.length > 30 ? `${$chatTitle.slice(0, 30)}...` : $chatTitle} / ${$WEAI_NAME}`
			: `${$WEAI_NAME}`}
	</title>
</svelte:head>

<ChatModals
	{embedded}
	{pendingUrlActions}
	onConfirmUrlActions={async () => {
		const actions = pendingUrlActions;
		const url = $page.url.href;
		pendingUrlActions = null;
		if (!actions) return;
		for (const source of actions.urls) {
			if ($page.url.href !== url) return;
			await uploadWeb(source);
		}
	}}
	onCancelUrlActions={() => {
		pendingUrlActions = null;
	}}
	bind:showWebSearchConfirm
	onConfirmWebSearch={confirmWebSearch}
	onCancelWebSearch={() => {
		if (pendingWebSearchPrompt === null) session.webSearchEnabled = false;
		pendingWebSearchPrompt = null;
	}}
	bind:showDeleteConfirm
	onConfirmDeleteChat={confirmDeleteChat}
	{browserInteraction}
	onResolveBrowserInteraction={resolveBrowserInteraction}
	bind:showA2UIModal
	{expandedEmbeddedA2UI}
	onSaveChatVariables={saveChatVariables}
/>

<div
	class="{embedded
		? 'h-full'
		: 'h-screen max-h-[100dvh]'} transition-width duration-200 ease-in-out {$showSidebar &&
	!embedded
		? '  md:max-w-[calc(100%-var(--sidebar-width))]'
		: ' '} {$documentViewerOpen && !embedded ? 'md:pr-[50vw]' : ''} w-full max-w-full min-w-0 flex flex-col"
	id={chatContainerId}
>
	<div in:fade={{ duration: 50 }} class="w-full h-full flex flex-col">
		{#if backgroundImage}
			<div
				class="pointer-events-none absolute top-0 left-0 w-full h-full bg-cover bg-center bg-no-repeat"
				style="background-image: url({backgroundImage})"
			></div>
			<div
				class="pointer-events-none absolute top-0 left-0 w-full h-full bg-linear-to-t from-white to-white/85 dark:from-gray-900 dark:to-gray-900/90 z-0"
			></div>
		{/if}

		<div
			class="w-full h-full min-h-0 {fullWidthTabs
				? 'grid grid-cols-1 grid-rows-[auto_minmax(0,1fr)_auto]'
				: 'flex'}"
		>
			<div
				class="h-full flex relative max-w-full min-w-0 min-h-0 flex-1 flex-col col-start-1 row-start-2"
				class:hidden={fullWidthTabs && !mainChatActive}
				id={fullWidthTabs ? 'chat-panel-main-chat-view' : undefined}
				role={fullWidthTabs ? 'tabpanel' : undefined}
				aria-labelledby={fullWidthTabs ? 'chat-panel-main-chat' : undefined}
			>
				{#if loading}
					<div class="flex items-center justify-center h-full w-full">
						<Spinner variant="brand" size="page" />
					</div>
				{:else}
					<FilesOverlay show={session.dragged} />
					{#if embedded}
						<div
							class="h-8 shrink-0 flex items-center justify-between gap-2 border-b border-gray-50/80 px-3 pb-1 text-gray-700 dark:border-gray-850/40 dark:text-gray-200"
						>
							<div class="flex min-w-0 items-center gap-2">
								<EmbeddedChatHistoryDropdown
									title={embeddedHeaderTitle}
									chats={embeddedChats}
									canCreateNew={!!onNewEmbeddedChat &&
										Object.keys(session.history?.messages ?? {}).length > 0}
									{loading}
									onNewChat={onNewEmbeddedChat}
									onSelectChat={onSelectEmbeddedChat}
									onDeleteChat={onDeleteEmbeddedChat}
								/>
							</div>
							{#if onCloseEmbedded}
								<Tooltip content={$i18n.t('Close')} placement="bottom">
									<button
										type="button"
										class="rounded-md py-1 text-gray-500 transition hover:text-gray-900 dark:hover:text-white px-0"
										onclick={() => onCloseEmbedded?.()}
										aria-label={$i18n.t('Close')}
									>
										<XMark className="size-4" strokeWidth="2" />
									</button>
								</Tooltip>
							{/if}
						</div>
					{:else}
						<Navbar
							tabbed={fullWidthTabs}
							bind:tabTitleEditor
							bind:tabActions
							{liveParticipants}
							bind:this={navbarElement}
							readOnly={isShared}
							chat={{
								id: $chatId,
								archived: chat?.archived ?? false,
								folder_id: chat?.folder_id,
								chat: {
									title: $chatTitle,
									models: session.selectedModels,
									system: ($settings as any).system ?? undefined,
									params: session.params,
									history: session.history,
									timestamp: Date.now()
								}
							}}
							history={session.history}
							title={$chatTitle}
							shareEnabled={!!session.history.currentId}
							{initNewChat}
							scrollToTop={!isNearTop ? scrollToTop : null}
							{archiveChatHandler}
							{deleteChatHandler}
							{moveChatHandler}
							onSaveTempChat={async () => {
								try {
									if (!session.history?.currentId || !Object.keys(session.history.messages).length) {
										toast.error($i18n.t('No conversation to save'));
										return;
									}
									const msgs = createMessagesList(session.history, session.history.currentId);
									const title =
										msgs.find((m) => m.role === 'user')?.content ?? $i18n.t('New Chat');
									const savedChat = await createNewChat(
										localStorage.token,
										{
											id: uuidv4(),
											title: title.length > 50 ? `${title.slice(0, 50)}...` : title,
											models: session.selectedModels,
											params: session.params,
											history: session.history,
											messages: msgs,
											timestamp: Date.now()
										},
										null,
										session.chatVariables
									);
									if (savedChat) {
										temporaryChatEnabled.set(false);
										chatId.set(savedChat.id);
										await refreshChatList(localStorage.token);
										await goto(`/c/${savedChat.id}`);
										toast.success($i18n.t('Conversation saved successfully'));
									}
								} catch (err) {
									console.error('Failed to save temporary chat:', err);
									toast.error($i18n.t('Failed to save conversation'));
								}
							}}
						/>
					{/if}

					<div id="chat-pane" class="flex flex-col flex-auto z-10 w-full @container overflow-auto">
						<div class="sr-only" aria-live="polite" aria-atomic="true">{liveStatus}</div>
						{#if composerHostMode === 'active'}
							<div
								class=" pb-2.5 flex flex-col justify-between w-full flex-auto overflow-auto h-0 max-w-full z-10 scrollbar-hidden"
								id="messages-container"
								bind:this={messagesContainerElement}
								onscroll={() => {
									if (!messagesContainerElement) return;
									const { scrollTop, scrollHeight, clientHeight } = messagesContainerElement;
									session.autoScroll =
										scrollHeight - scrollTop <= clientHeight + 5 ||
										(session.autoScroll && scrollTop >= lastScrollTop);
									lastScrollTop = scrollTop;
									isNearTop = scrollTop <= 100;
								}}
							>
								<div class=" h-full w-full flex flex-col">
									<Messages
										bind:this={messagesRef}
										chatId={$chatId}
										user={chatOwner ?? (chat ? { id: chat.user_id } : $user)}
										readOnly={isShared}
										shareMode={chat?.chat?.share_mode ?? null}
										bind:history={session.history}
										bind:autoScroll={session.autoScroll}
										bind:prompt={session.prompt}
										setInputText={(text) => {
											void session.composer.setTextHandler(text);
										}}
										bind:selectedModels={session.selectedModels}
										atSelectedModel={session.atSelectedModel}
										className={embedded || fullWidthTabs ? 'h-full flex pt-4' : 'h-full flex pt-18'}
										{sendMessage}
										{showMessage}
										{submitMessage}
										{continueResponse}
										{regenerateResponse}
										{mergeResponses}
										{addMessages}
										{onToolCallResolved}
										allowDelete={!(generating || taskIds?.length)}
										forkHandler={$temporaryChatEnabled ? null : handleForkChat}
										topPadding={!embedded && !fullWidthTabs}
										bottomPadding={session.files.length > 0}
										{onSelect}
									/>
								</div>
							</div>
						{/if}

						<ChatComposerHost
							mode={composerHostMode}
							chatId={$chatId}
							{embedded}
							dropzoneId={messageInputDropzoneId}
							{isShared}
							shareMode={chat?.chat?.share_mode ?? null}
							{canClone}
							{cloning}
							onCloneSharedChat={cloneSharedChat}
							{suggestedPrompts}
							onSelectSuggestionPrompt={async (suggestion) => {
								await submitHandler(withSelectedText(suggestion));
							}}
							{typingUsers}
							{taskIds}
							{pendingOAuthTools}
							{contextUsage}
							{contextCompactionEnabled}
							{toolApprovalMode}
							{generating}
							messageQueue={$chatRequestQueues[$chatId] ?? []}
							{chatTasks}
							askUser={savedAskUserPrompt ?? socketAskUserPrompt}
							hitlConfirmation={activeHitlConfirmation}
							onModelSelect={saveControls}
							onParamChange={saveParam}
							onToolApprovalModeChange={handleToolApprovalModeChange}
							{oauthRedirectHandler}
							compactHandler={handleManualCompact}
							statusHandler={handleStatusCommand}
							forkHandler={handleForkChat}
							{stopResponse}
							{createMessagePair}
							{onSelect}
							{onUpload}
							{onUpdate}
							onChange={(data: any) => {
								if (!$temporaryChatEnabled) void saveDraft(data, getDraftChatId());
							}}
							onWebSearchToggle={handleWebSearchToggle}
							onQueueSendNow={(id) => requestQueueController.sendNow(id)}
							onQueueEdit={(id) => requestQueueController.edit(id)}
							onQueueDelete={(id) => requestQueueController.remove(id)}
							onTyping={(typing) => typingPresence.emitTyping(typing)}
							onChatVariables={() => {
								session.showChatVariablesModal = true;
							}}
							onSubmit={async (submittedText) => {
								void clearDraft(getDraftChatId());
								if (submittedText || session.files.length > 0) {
									await tick();
									void submitHandler(withSelectedText(submittedText));
								}
							}}
						/>
					</div>
				{/if}
			</div>

			{#if !isShared}
				<DocumentChangeReview chatId={$chatId} />
			{/if}

			{#if !embedded}
				<ChatTabs
					bind:fullWidth={fullWidthTabs}
					bind:mainChatActive
					title={$chatTitle || $i18n.t('New Chat')}
					tabTitleEditor={loading ? undefined : tabTitleEditor}
					tabActions={loading ? undefined : tabActions}
					bind:history={session.history}
					chatId={$chatId}
					chatUser={chatOwner}
					modelId={session.selectedModelIds?.at(0) ?? null}
					canSideChat={sideChatAllowed &&
						session.selectedModels.length === 1 &&
						!!session.selectedModelIds[0]}
					systemPrompt={(session.params as any)?.system || ($settings as any).system || ''}
					{showMessage}
					codeInterpreterEnabled={session.codeInterpreterEnabled}
				/>
			{/if}
		</div>
	</div>
</div>

<style>
	:global(:where(html:not(.native-scrollbars))) ::-webkit-scrollbar {
		height: 0.5rem;
		width: 0.5rem;
	}
</style>
