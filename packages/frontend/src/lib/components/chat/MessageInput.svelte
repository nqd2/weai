<script lang="ts">
	import { estimateContextUsage } from '$lib/utils/contextUsage';
	import DOMPurify from 'dompurify';
	import { toast } from 'svelte-sonner';
	import { marked } from 'marked';
	import { DOMParser } from 'prosemirror-model';
	import { Selection, TextSelection } from 'prosemirror-state';
	import { v4 as uuidv4 } from 'uuid';
	import dayjs from '$lib/dayjs';
	import duration from 'dayjs/plugin/duration';
	import relativeTime from 'dayjs/plugin/relativeTime';
	import { onMount, tick, getContext } from 'svelte';
	import { goto } from '$app/navigation';

	dayjs.extend(duration);
	dayjs.extend(relativeTime);

	import {
		pickDriveFiles,
		GoogleDriveConnectionError,
		type PickedDriveFile
	} from '$lib/utils/google-drive-picker';
	import { getDrivePickerSession } from '$lib/apis/google-drive';
	import {
		mobile,
		settings,
		models,
		config,
		tools,
		skills,
		toolServers,
		user as _user,
		showTabs,
		showSettings,
		temporaryChatEnabled,
		sideChatRequest
	} from '$lib/stores';
	import { convertHeicToJpeg, isHeicImage, normalizeImageFile, compressImage, isRasterImageContentType } from '$lib/utils/image';
	import { createMessagesList } from '$lib/utils/history';
	import { extractContentFromFile } from '$lib/utils/fileExtraction';
	import { extractCurlyBraceWords, extractInputVariables } from '$lib/utils/promptVariables';
	import { getAge, getCurrentDateTime, getFormattedDate, getFormattedTime, getUserTimezone, getWeekday } from '$lib/utils/dateTime';
	import { getUsageTokenCount } from '$lib/utils/tokens';
	import { getUserPosition } from '$lib/utils/geolocation';
	import { uploadFile } from '$lib/apis/files';
	import { generateAutoCompletion } from '$lib/apis/generators';
	import { getChatById } from '$lib/apis/chats/crud';
	import { getFolderById } from '$lib/apis/folders';
	import { getSessionUser } from '$lib/apis/auths';
	import { PASTED_TEXT_CHARACTER_LIMIT } from '$lib/constants';
	import { matchKeybinding, Shortcut } from '$lib/shortcuts';
	import { getSuggestionRenderer } from '../common/RichTextInput/suggestions';
	import RichTextInput from '../common/RichTextInput.svelte';
	import Skeleton from './Messages/Skeleton.svelte';
	import Expand from '../icons/Expand.svelte';
	import CommandSuggestionList from './MessageInput/CommandSuggestionList.svelte';
	import ComposerDock, { type AskUserPrompt } from './MessageInput/ComposerDock.svelte';
	import ChatStatusPopover from './MessageInput/ChatStatusPopover.svelte';
	import AttachmentStrip from './MessageInput/AttachmentStrip.svelte';
	import ComposerToolbar from './MessageInput/ComposerToolbar.svelte';
	import ComposerModals from './MessageInput/ComposerModals.svelte';
	import { createFileInputLifecycle } from './fileInputLifecycle';
	import { createPromptVariableController } from './MessageInput/promptVariableController';
	import { createPromptComparisonController } from './MessageInput/promptComparisonController';
	import { createCompositionGuard } from './MessageInput/compositionGuard';
	import { createPromptInsertionController } from './MessageInput/promptInsertionController';
	import { createSlashPromptInsertionController } from './MessageInput/slashPromptInsertionController';
	import { createResourceDropController } from './MessageInput/resourceDropController';
	import { createChatFileUploadController } from './MessageInput/chatFileUploadController';
	import { createChatInputKeyboardController } from './MessageInput/chatInputKeyboardController';
	import { isChatInputSendShortcut } from './MessageInput/chatInputSendShortcut';
	import {
		createChatInputPasteController,
		type ChatInputClipboardData
	} from './MessageInput/chatInputPasteController';
	import { processComposerFile } from './MessageInput/fileProcessing';
	import { createAttachmentCollection } from './MessageInput/attachmentCollection';
	import { createSuggestionAttachmentHandler } from './MessageInput/suggestionAttachmentHandler';
	import { deriveComposerCapabilities } from './MessageInput/modelCapabilities';
	import {
		buildPickedDriveAttachments,
		resolveDriveConnectTool
	} from './MessageInput/driveAttachmentController';
	import { captureBrowserScreen } from './MessageInput/screenCapture';
	import { getChatSessionContext } from './chatSessionState.svelte';
	import type { HITLConfirmationItem } from './hitlDock';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface MessageInputProps {
		chatId?: string;
		inputId?: string;
		messagesContainerId?: string;
		dropzoneId?: string;
		temporary?: boolean;
		embedded?: boolean;
		multipleModels?: boolean;
		placeholder?: string;
		contextUsage?: any;
		contextCompactionEnabled?: boolean;
		generating?: boolean;
		taskIds?: string[] | null;
		chatTasks?: any[];
		typingUsers?: { id: string; name: string }[];
		toolApprovalMode?: string;
		pendingOAuthTools?: {
			id: string;
			name?: string;
			serverId: string;
			authType?: string | null;
		}[];
		messageQueue?: { id: string; prompt: string; files: any[]; error?: string }[];
		askUser?: AskUserPrompt;
		hitlConfirmation?: HITLConfirmationItem | null;
		onUpload?: (event: any) => void;
		onChange?: (draft: any) => void;
		onUpdate?: (data?: { file?: any }) => void;
		onSubmit?: (prompt: string) => void;
		onTyping?: (typing: boolean) => void;
		onChatVariables?: () => void;
		onWebSearchToggle?: (enabled: boolean) => void;
		onModelSelect?: (models: string[]) => void;
		onParamChange?: (key: string, value: unknown) => void;
		onToolApprovalModeChange?: (mode: string) => void;
		oauthRedirectHandler?: (tool: any, draft?: any) => void;
		createMessagePair?: (prompt: string) => void;
		stopResponse?: () => void;
		compactHandler?: () => void;
		statusHandler?: () => void;
		forkHandler?: () => void;
		onQueueSendNow?: (id: string) => void;
		onQueueEdit?: (id: string) => void;
		onQueueDelete?: (id: string) => void;
	}

	let {
		chatId = '',
		inputId = 'chat-input',
		messagesContainerId = 'messages-container',
		dropzoneId = 'chat-pane',
		temporary = undefined,
		embedded = false,
		multipleModels = true,
		placeholder = '',
		contextUsage = null,
		contextCompactionEnabled = false,
		generating = false,
		taskIds = null,
		chatTasks = [],
		typingUsers = [],
		toolApprovalMode = 'full',
		pendingOAuthTools = [],
		messageQueue = [],
		askUser = {
			show: false,
			questions: [],
			allowOther: true,
			timeoutMs: null,
			onConfirm: () => {},
			onCancel: () => {}
		},
		hitlConfirmation = null,
		onUpload = () => {},
		onChange = () => {},
		onUpdate = () => {},
		onSubmit = () => {},
		onTyping = () => {},
		onChatVariables = () => {},
		onWebSearchToggle = () => {},
		onModelSelect = () => {},
		onParamChange = () => {},
		onToolApprovalModeChange = () => {},
		oauthRedirectHandler = () => {},
		createMessagePair = () => {},
		stopResponse = () => {},
		compactHandler = () => {},
		statusHandler = () => {},
		forkHandler = () => {},
		onQueueSendNow = () => {},
		onQueueEdit = () => {},
		onQueueDelete = () => {}
	}: MessageInputProps = $props();

	let loaded = $state(false);
	let command = $state('');
	let suggestions = $state<any[] | null>(null);
	let shiftKey = $state(false);
	let pendingInputFileCount = $state(0);
	let inputContent = $state<any>(null);
	let inputFiles = $state<FileList | null>(null);

	let showTools = $state(false);
	let showSkills = $state(false);
	let showDrivePickerModal = $state(false);
	let showInputVariablesModal = $state(false);
	let inputVariables = $state<Record<string, any>>({});
	let inputVariableValues = $state<Record<string, any>>({});
	let showValvesModal = $state(false);
	let showStatusPanel = $state(false);
	let selectedValvesType = $state('tool');
	let selectedValvesItemId = $state<string | null>(null);
	let integrationsMenuCloseOnOutsideClick = $state(true);
	let showInputModal = $state(false);
	let showComparison = $state(false);
	let comparisonLoading = $state(false);
	let ComparisonModal = $state<typeof import('../common/DiffEditorModal.svelte').default | null>(
		null
	);
	let comparisonTarget = $state<{ content: string } | null>(null);

	let chatInputElement = $state<RichTextInput | null>(null);
	let toolbarElement = $state<ComposerToolbar | null>(null);
	let filesInputElement = $state<HTMLInputElement | null>(null);

	const isTemporary = $derived(temporary ?? $temporaryChatEnabled);
	const isProcessingInputFiles = $derived(pendingInputFileCount > 0);
	const isActive = $derived(
		Boolean(
			!askUser?.show &&
				!hitlConfirmation &&
				((taskIds && taskIds.length > 0) ||
					(session.history.currentId &&
						session.history.messages[session.history.currentId]?.done != true) ||
					generating)
		)
	);
	const canSide = $derived(
		($_user?.role === 'admin' ||
			($_user?.role === 'user' &&
				($_user.permissions?.chat?.temporary ?? true) &&
				($_user.permissions?.chat?.side_chat ?? false))) &&
			!embedded &&
			session.selectedModels.length === 1 &&
			!!session.selectedModelIds[0] &&
			!!chatId &&
			!!session.history?.currentId
	);
	const hasChatContent = $derived(
		session.history?.currentId
			? createMessagesList(session.history, session.history.currentId).some(
					(message) =>
						!!message?.content || !!message?.tool_calls || !!message?.files || !!message?.models
				)
			: false
	);
	const canToggleTemporary = $derived(
		!embedded &&
			!chatId &&
			($_user?.role === 'admin' ||
				($_user?.role === 'user' &&
					($_user.permissions?.chat?.temporary ?? true) &&
					!($_user?.permissions?.chat?.temporary_enforced ?? false)))
	);

	const capabilities = $derived(
		deriveComposerCapabilities({
			selectedModelIds: session.selectedModelIds,
			models: $models ?? [],
			user: $_user,
			config: $config,
			tools: $tools ?? [],
			toolServers: $toolServers ?? [],
			skills: $skills ?? []
		})
	);

	const chatInputDraft = $derived({
		prompt: session.prompt,
		files: session.files
			.filter((file) => file.type !== 'image' && !(file.file instanceof File))
			.map((file) => ({
				...file,
				user: undefined,
				access_grants: undefined
			})),
		selectedToolIds: session.selectedToolIds,
		selectedSkillIds: session.selectedSkillIds,
		webSearchEnabled: session.webSearchEnabled,
		codeInterpreterEnabled: session.codeInterpreterEnabled
	});

	$effect(() => {
		onChange(chatInputDraft);
	});
	$effect(() => {
		if (!showValvesModal) {
			integrationsMenuCloseOnOutsideClick = true;
		}
	});
	$effect(() => {
		session.showCommands =
			['/', '#', '@', '$', ':'].includes(command?.charAt(0)) || '\\#' === command?.slice(0, 2);
	});
	$effect(() => {
		if (capabilities.webSearchCapableModels.length < session.selectedModelIds.length) {
			session.webSearchEnabled = false;
		}
	});
	$effect(() => {
		if (capabilities.codeInterpreterCapableModels.length < session.selectedModelIds.length) {
			session.codeInterpreterEnabled = false;
		}
	});

	const formatTokenCount = (value: number) => {
		const trim = (n: number) => (n >= 10 ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, ''));
		if (value >= 1_000_000) return `${trim(value / 1_000_000)}m`;
		if (value >= 1_000) return `${trim(value / 1_000)}k`;
		return String(value ?? 0);
	};

	const statusContextUsage = $derived.by(() => {
		if (contextUsage) return contextUsage;
		if (!session.history?.currentId) return null;
		const msgs = createMessagesList(session.history, session.history.currentId);
		if (!msgs.length) return null;
		return estimateContextUsage(msgs, $settings?.system ?? '', null, getUsageTokenCount);
	});
	const contextHasThreshold = $derived(Number(statusContextUsage?.threshold) > 0);
	const contextPercent = $derived(
		contextHasThreshold ? Math.max(0, Math.round(statusContextUsage?.percent ?? 0)) : null
	);
	const contextTokens = $derived(
		formatTokenCount(statusContextUsage?.estimated_tokens || statusContextUsage?.tokens || 0)
	);
	const contextValue = $derived(
		statusContextUsage
			? contextHasThreshold
				? `${contextPercent}% ${contextTokens}/${formatTokenCount(statusContextUsage.threshold)}`
				: `${contextTokens} ${$i18n.t('tokens')}`
			: $i18n.t('unknown')
	);
	const contextBarPercent = $derived(contextHasThreshold ? Math.min(contextPercent ?? 0, 100) : 0);

	const attachmentCollection = createAttachmentCollection<any>(
		() => session.files,
		(nextFiles) => {
			session.files = nextFiles;
		}
	);
	const handleSuggestionUpload = createSuggestionAttachmentHandler({
		readFiles: () => session.files,
		collection: attachmentCollection,
		onUpload: (event) => onUpload(event)
	});
	const handleSuggestionUploadWithFilesystem = createSuggestionAttachmentHandler({
		readFiles: () => session.files,
		collection: attachmentCollection,
		includeFilesystem: true,
		onUpload: (event) => onUpload(event)
	});
	const fileInputLifecycle = createFileInputLifecycle((count) => {
		pendingInputFileCount = count;
	});

	const promptGoogleDriveConnect = () => {
		const targetTool = resolveDriveConnectTool($config, $tools ?? []);
		toast.info($i18n.t('Connect Google Drive before choosing a file.'), {
			action: {
				label: $i18n.t('Connect'),
				onClick: () => oauthRedirectHandler(targetTool, chatInputDraft)
			}
		});
	};

	const attachPickedDriveFiles = (pickedFiles: PickedDriveFile[]) => {
		const { newDriveItems, nextFiles, nextSelectedToolIds, driveMcpTool } =
			buildPickedDriveAttachments({
				pickedFiles,
				existingFiles: session.files,
				availableTools: $tools ?? [],
				selectedToolIds: session.selectedToolIds
			});
		session.files = nextFiles;
		session.selectedToolIds = nextSelectedToolIds;

		if (driveMcpTool && driveMcpTool.authenticated === false) {
			toast.info(
				$i18n.t(
					'Drive file attached. Connect Google Drive MCP to let the assistant read or edit it.'
				),
				{
					action: {
						label: $i18n.t('Connect'),
						onClick: () =>
							oauthRedirectHandler(
								{
									id: driveMcpTool.id,
									serverId: driveMcpTool.id.split(':').at(-1),
									authType: 'mcp'
								},
								chatInputDraft
							)
					}
				}
			);
			return;
		}

		if (pickedFiles.length > 0) {
			toast.success(
				newDriveItems.length === 1
					? $i18n.t('Attached "{{name}}" from Google Drive.', {
							name: newDriveItems[0].name
						})
					: $i18n.t('Attached {{count}} files from Google Drive.', {
							count: pickedFiles.length
						})
			);
		}
	};

	const handleTypingInput = (event: Event) => {
		const input = event.target as HTMLElement;
		if (input.isContentEditable) onTyping(Boolean(input.textContent?.trim()));
	};

	const submitPrompt = (message = session.prompt) => {
		if (isProcessingInputFiles) return false;
		onSubmit(message);
		return true;
	};

	export const focus = (options: FocusOptions = {}) => {
		chatInputElement?.focus(options);
	};
	export const setText = (text = '') => {
		chatInputElement?.setText(text);
		focus();
	};
	export const uploadPendingFiles = async (_sessionId: string) => true;

	const replaceVariables = (variables: Record<string, any>) => {
		if (document.getElementById(inputId)) {
			chatInputElement?.replaceVariables(variables);
			focus();
		}
	};

	const promptVariableController = createPromptVariableController({
		extractInputVariables,
		onVariablesDetected: (variables) => {
			inputVariables = variables;
		},
		onInputModalOpened: () => {
			showInputVariablesModal = true;
		},
		onInputValuesResolved: (values) => {
			inputVariableValues = { ...inputVariableValues, ...values };
			replaceVariables(inputVariableValues);
			showInputVariablesModal = false;
		},
		readClipboardText: () => navigator.clipboard.readText(),
		readClipboardItems: async () => Array.from(await navigator.clipboard.read()),
		onClipboardTextError: () => toast.error($i18n.t('Failed to read clipboard contents')),
		onClipboardItemsError: (error) => console.error('Failed to read clipboard items:', error),
		createClipboardImageFile: (blob, name, type) => new File([blob], name, { type }),
		onClipboardImage: (file) => inputFilesHandler([file]),
		getUserPosition,
		onLocationError: () => toast.error($i18n.t('Location access not allowed')),
		getSessionUser: (token) => getSessionUser(token),
		getToken: () => localStorage.token,
		getLanguage: () => localStorage.getItem('locale'),
		getAge,
		getFormattedDate,
		getFormattedTime,
		getCurrentDateTime,
		getUserTimezone,
		getWeekday
	});

	export const setTextHandler = async (text?: string, cb?: (text: string) => void) => {
		if (document.getElementById(inputId)) {
			if (text !== '') {
				text = await promptVariableController.replaceTextVariables(text || '');
			}
			setText(text);
			if (text !== '') {
				text = await promptVariableController.resolveInputVariables(text);
			}
			await tick();
			if (cb) await cb(text ?? '');
		}
	};

	export const showStatus = async () => {
		showStatusPanel = true;
		await tick();
		focus({ preventScroll: true });
	};

	const getCommand = () =>
		document.getElementById(inputId) ? (chatInputElement?.getWordAtDocPos() ?? '') : '';

	const temporaryHandler = async () => {
		if (!canToggleTemporary) return;
		if (($settings?.temporaryChatByDefault ?? false) && isTemporary) {
			await temporaryChatEnabled.set(null);
		} else {
			await temporaryChatEnabled.set(!isTemporary);
		}
		if (location.pathname !== '/' && !location.pathname.startsWith('/folders/')) {
			await goto('/');
		}
		if (isTemporary) {
			window.history.replaceState(window.history.state, '', '?temporary-chat=true');
		} else {
			window.history.replaceState(window.history.state, '', location.pathname);
		}
	};

	const createSkillHandler = async () => {
		session.prompt = '/skills:create';
		await tick();
		submitPrompt(session.prompt);
	};

	const promptInsertionController = createPromptInsertionController({
		getInputElement: () => document.getElementById(inputId),
		resolveTextVariables: promptVariableController.replaceTextVariables,
		getCommand: () => command,
		replaceCommandWithText: (text: string) => {
			if (document.getElementById(inputId)) chatInputElement?.replaceCommandWithText(text);
		},
		insertContent: (text: string) => {
			chatInputElement?.insertContent(text);
		},
		tick,
		resolveInputVariables: promptVariableController.resolveInputVariables,
		getInputContainer: () => document.getElementById(`${inputId}-container`),
		focus,
		getPrompt: () => session.prompt,
		extractCurlyBraceWords
	});

	const slashPromptInsertionController = createSlashPromptInsertionController({
		resolveTextVariables: promptVariableController.replaceTextVariables,
		getRichTextMode: () => $settings?.insertPromptAsRichText ?? false,
		renderMarkdown: (text) =>
			DOMPurify.sanitize((marked.parse(text, { breaks: true, gfm: true }) as string).trim()),
		parseRichText: (html, schema) => {
			const tempDiv = document.createElement('div');
			tempDiv.innerHTML = html;
			return DOMParser.fromSchema(schema).parse(tempDiv);
		},
		createRichTextSelection: (state, position) => Selection.near(state.doc.resolve(position)),
		createMultilineSelection: (state, position) => TextSelection.near(state.doc.resolve(position)),
		createSingleLineSelection: (state, position) =>
			(state.selection.constructor as typeof Selection).near(state.doc.resolve(position)),
		tick,
		resolveInputVariables: promptVariableController.resolveInputVariables,
		focus
	});

	const isSafari = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
	const compositionGuard = createCompositionGuard(isSafari);

	const promptComparisonController = createPromptComparisonController({
		getCurrentContext: () => ({
			chatId,
			input: chatInputElement,
			prompt: session.prompt
		}),
		loadModal: async () => (await import('../common/DiffEditorModal.svelte')).default,
		onLoadingChange: (isLoading) => (comparisonLoading = isLoading),
		onOpen: ({ modal, target }) => {
			ComparisonModal = modal;
			comparisonTarget = target;
			showComparison = true;
		},
		onError: () => toast.error($i18n.t('Could not open comparison. Please try again.')),
		onApplied: () => void tick().then(() => focus()),
		getStaleTargetError: () =>
			new Error($i18n.t('The prompt has changed. Reopen the comparison before applying.'))
	});

	const chatFileUploadController = createChatFileUploadController({
		canUpload: () => $_user?.role === 'admin' || ($_user?.permissions?.chat?.file_upload ?? true),
		canUploadWithSelectedModels: () =>
			capabilities.fileUploadCapableModels.length === session.selectedModelIds.length,
		getFilesystemTerminal: () => null,
		getSelectedTerminalId: () => null,
		getChatId: () => chatId || null,
		isTemporaryChat: () => isTemporary,
		getDefaultUploadContext: () => $settings?.defaultUploadContext === 'full',
		getToken: () => localStorage.token,
		getAudioLanguage: () => undefined,
		createId: uuidv4,
		translate: (message, values) => $i18n.t(message, values),
		showError: (message) => toast.error(message),
		showWarning: (message) => toast.warning(message),
		addAttachment: (fileItem) => attachmentCollection.add(fileItem),
		touchAttachments: () => attachmentCollection.touch(),
		removeAttachment: (predicate) => attachmentCollection.remove(predicate),
		uploadFilesystem: async () => false,
		uploadToServer: uploadFile,
		extractContent: extractContentFromFile,
		onUpdate: (data) => onUpdate(data)
	});

	const uploadFileHandler = async (file: File, process = true, itemData = {}) =>
		fileInputLifecycle.track(() => chatFileUploadController.upload(file, process, itemData));

	const inputFilesHandler = async (filesToUpload: File[]) => {
		if (
			($config?.file?.max_count ?? null) !== null &&
			session.files.length + filesToUpload.length > ($config?.file?.max_count ?? 0)
		) {
			toast.error(
				$i18n.t(`You can only chat with a maximum of {{maxCount}} file(s) at a time.`, {
					maxCount: $config?.file?.max_count
				})
			);
			return;
		}

		const results = await fileInputLifecycle.process(filesToUpload, async (inputFile) => {
			await processComposerFile(inputFile, {
				maximumFileSizeBytes:
					$config?.file?.max_size == null ? null : $config.file.max_size * 1024 * 1024,
				normalizeImageFile,
				isImage: (file) => isRasterImageContentType(file.type),
				isHeicImage,
				convertHeicToJpeg,
				compressImage: async (url, width, height) =>
					(await compressImage(url, width, height)) as string,
				settings: $settings,
				fileConfig: $config?.file,
				visionEnabled: capabilities.visionCapableModels.length > 0,
				temporary: isTemporary,
				readImageAsDataUrl: (file) =>
					new Promise<string>((resolve, reject) => {
						const reader = new FileReader();
						reader.onload = (event) => resolve(event.target?.result as string);
						reader.onerror = () => reject(reader.error ?? new Error('Failed to read image file.'));
						reader.onabort = () => reject(new Error('Reading the image file was aborted.'));
						reader.readAsDataURL(file);
					}),
				fetchImageBlob: async (url) => (await fetch(url)).blob(),
				createImageFile: (blob, name, type) => new File([blob], name, { type }),
				appendTemporaryImage: (url) => {
					attachmentCollection.add({ type: 'image', url });
				},
				uploadFile: (file, process) => uploadFileHandler(file, process),
				onFileTooLarge: () => {
					toast.error(
						$i18n.t(`File size should not exceed {{maxSize}} MB.`, {
							maxSize: $config?.file?.max_size
						})
					);
				},
				onVisionUnsupported: () =>
					toast.error($i18n.t('Selected model(s) do not support image inputs'))
			});
		});

		for (const result of results) {
			if (result.status === 'rejected') {
				console.error('File input processing failed:', result.reason);
				toast.error(`${result.reason}`);
			}
		}
	};

	const chatInputPasteController = createChatInputPasteController({
		isLargeTextAsFileEnabled: () => $settings?.largeTextAsFile ?? false,
		isShiftPressed: () => shiftKey,
		maximumTextLength: PASTED_TEXT_CHARACTER_LIMIT,
		createTextFile: (text) =>
			new File([new Blob([text], { type: 'text/plain' })], `Pasted_Text_${Date.now()}.txt`, {
				type: 'text/plain'
			}),
		uploadTextFile: (file) => uploadFileHandler(file, true, { context: 'full' }),
		processInputFiles: (files) => inputFilesHandler(files)
	});

	const resourceDropController = createResourceDropController({
		getToken: () => localStorage.token,
		getChat: getChatById,
		getFolder: getFolderById,
		findModel: (id) => $models.find((model) => model.id === id),
		addAttachmentIfMissing: (item, isDuplicate) =>
			attachmentCollection.addIfMissing(item, isDuplicate),
		selectModel: (model) => {
			session.atSelectedModel = model;
		},
		handleFiles: (files) => inputFilesHandler(files),
		setDragging: (value) => {
			session.dragged = value;
		},
		logDrop: (event) => console.log(event),
		logFiles: (files) => console.log(files)
	});

	const keyboardController = createChatInputKeyboardController({
		areShortcutsEnabled: () => $settings?.keyboardShortcuts !== false,
		isRecording: () => false,
		getInputId: () => inputId,
		getActiveComposerId: () =>
			document.activeElement?.closest('[data-composer-id]')?.getAttribute('data-composer-id') ??
			'chat-input',
		matchKeybinding,
		dictationKeybinding: Shortcut.TOGGLE_DICTATION,
		setShiftKey: (value) => (shiftKey = value),
		clickElementById: (id) => document.getElementById(id)?.click(),
		setDragged: (value) => (session.dragged = value),
		logEscape: () => console.log('Escape')
	});

	const screenCaptureHandler = async () => {
		const file = await captureBrowserScreen();
		if (file) await inputFilesHandler([file]);
	};

	const scrollToBottom = () => {
		const element = document.getElementById(messagesContainerId);
		element?.scrollTo({ top: element.scrollHeight, behavior: 'smooth' });
	};

	const handleEditorKeydown = async ({ event: keyEvent }: { event: KeyboardEvent }) => {
		const suggestionsContainerElement = document.getElementById('suggestions-container');
		if (keyEvent.key === 'Escape') stopResponse();

		if (session.prompt === '' && keyEvent.key === 'ArrowUp') {
			keyEvent.preventDefault();
			const userMessageElement = [
				...(document
					.getElementById(messagesContainerId)
					?.getElementsByClassName('user-message') ?? [])
			]?.at(-1);
			if (userMessageElement) {
				userMessageElement.scrollIntoView({ block: 'center' });
				const editButton = [
					...userMessageElement.getElementsByClassName('edit-user-message-button')
				]?.at(-1) as HTMLElement | undefined;
				editButton?.click();
			}
		}

		if (!suggestionsContainerElement) {
			const hasTouch =
				'ontouchstart' in window ||
				navigator.maxTouchPoints > 0 ||
				(navigator as any).msMaxTouchPoints > 0;
			if (!$mobile || !hasTouch) {
				if (compositionGuard.shouldIgnore(keyEvent)) return;
				if (isChatInputSendShortcut(keyEvent, $settings?.ctrlEnterToSend ?? false)) {
					keyEvent.preventDefault();
					if (!isProcessingInputFiles && (session.prompt !== '' || session.files.length > 0)) {
						submitPrompt(session.prompt);
					}
				}
			}
		}

		if (
			$settings?.keyboardShortcuts !== false &&
			matchKeybinding(keyEvent) === Shortcut.CLEAR_INPUT_SELECTIONS
		) {
			session.atSelectedModel = undefined;
			session.selectedToolIds = [];
			session.webSearchEnabled = false;
			session.codeInterpreterEnabled = false;
		}
	};

	const handleEditorPaste = async ({ event: pasteEvent }: { event: ClipboardEvent }) => {
		const clipboardData = (pasteEvent.clipboardData || (window as any).clipboardData) as
			| ChatInputClipboardData
			| null;
		await chatInputPasteController.onPaste({
			clipboardData,
			preventDefault: () => pasteEvent.preventDefault()
		});
	};

	onMount(() => {
		const unregisterComposer = session.composer.register({
			focus,
			setText,
			setTextHandler,
			showStatus,
			uploadPendingFiles
		});

		suggestions = [
			{
				char: '@',
				render: getSuggestionRenderer(CommandSuggestionList, {
					i18n,
					fileUploadEnabled: () => capabilities.fileUploadEnabled,
					onSelect: (e: any) => {
						if (e.type === 'model') session.atSelectedModel = e.data;
						focus({ preventScroll: true });
					},
					insertTextHandler: promptInsertionController.insertTextAtCursor,
					onUpload: handleSuggestionUploadWithFilesystem
				})
			},
			{
				char: '/',
				command: ({ editor, range, props }: any) => {
					if (props?.type === 'prompt') {
						void slashPromptInsertionController.replaceSlashRangeWithPrompt(
							editor,
							range,
							props.content ?? ''
						);
						return;
					}
					if (
						[
							'compact',
							'fork',
							'status',
							'comments',
							'side',
							'model',
							'compare',
							'settings',
							'files',
							'temporary',
							'skills:create'
						].includes(props?.id)
					) {
						editor.chain().focus().deleteRange(range).run();
						return;
					}
					editor
						.chain()
						.focus()
						.insertContentAt(range, [
							{ type: 'mention', attrs: { ...props, mentionSuggestionChar: '/' } },
							{ type: 'text', text: ' ' }
						])
						.run();
				},
				render: getSuggestionRenderer(CommandSuggestionList, {
					i18n,
					canCompact: () => !!session.history?.currentId && contextCompactionEnabled,
					compactDisabled: () => isActive,
					canStatus: () => !!session.history?.currentId,
					canSide: () => canSide,
					canFork: () =>
						!!session.history?.currentId &&
						!isTemporary &&
						($_user?.role === 'admin' || ($_user?.permissions?.chat?.import ?? true)),
					forkDisabled: () => isActive,
					canTemporary: () => canToggleTemporary,
					hasChatContent,
					canCreateSkill: () => capabilities.canCreateSkill,
					temporaryEnabled: () => isTemporary === true,
					contextUsage: () => statusContextUsage,
					onCompact: compactHandler,
					onStatus: statusHandler,
					onSide: () => {
						if (!canSide) return;
						sideChatRequest.set({ parentId: chatId, prompt: '' });
						showTabs.set('side');
					},
					onFork: forkHandler,
					onModel: () => toolbarElement?.openModelSelector(),
					onCompare: promptComparisonController.open,
					onFiles: () => toolbarElement?.openPersonalFiles(),
					onSettings: () => showSettings.set(true),
					onTemporary: temporaryHandler,
					onCreateSkill: createSkillHandler,
					onSelect: (e: any) => {
						if (e.type === 'model') session.atSelectedModel = e.data;
						focus({ preventScroll: true });
					},
					insertTextHandler: promptInsertionController.insertTextAtCursor,
					onUpload: handleSuggestionUpload
				})
			},
			{
				char: '#',
				render: getSuggestionRenderer(CommandSuggestionList, {
					i18n,
					fileUploadEnabled: () => capabilities.fileUploadEnabled,
					onSelect: (e: any) => {
						if (e.type === 'model') session.atSelectedModel = e.data;
						focus({ preventScroll: true });
					},
					insertTextHandler: promptInsertionController.insertTextAtCursor,
					onUpload: handleSuggestionUpload
				})
			},
			{
				char: '$',
				render: getSuggestionRenderer(CommandSuggestionList, {
					i18n,
					onSelect: () => focus({ preventScroll: true }),
					insertTextHandler: promptInsertionController.insertTextAtCursor,
					onUpload: () => {}
				})
			},
			{
				char: ':',
				allowSpaces: false,
				command: ({ editor, range, props }: any) => {
					const emoji = String(props.id)
						.split('-')
						.map((cp) => String.fromCodePoint(parseInt(cp, 16)))
						.join('');
					editor.chain().focus().deleteRange(range).insertContent(emoji).run();
				},
				render: getSuggestionRenderer(CommandSuggestionList, {
					i18n,
					onSelect: () => focus({ preventScroll: true }),
					insertTextHandler: promptInsertionController.insertTextAtCursor,
					onUpload: () => {}
				})
			}
		];
		loaded = true;

		window.setTimeout(() => {
			document.getElementById(inputId)?.focus();
		}, 0);

		window.addEventListener('keydown', keyboardController.onKeyDown);
		window.addEventListener('keyup', keyboardController.onKeyUp);
		window.addEventListener('blur', keyboardController.onBlur);

		let isDestroyed = false;
		let dropzoneElement: HTMLElement | null = null;
		const initialize = async () => {
			await tick();
			if (isDestroyed) return;
			dropzoneElement = document.getElementById(dropzoneId);
			if (dropzoneElement) {
				dropzoneElement.addEventListener('dragover', resourceDropController.handleDragOver, true);
				dropzoneElement.addEventListener('drop', resourceDropController.handleDrop, true);
				dropzoneElement.addEventListener('dragleave', resourceDropController.handleDragLeave);
			}
		};
		void initialize();

		return () => {
			isDestroyed = true;
			unregisterComposer();
			window.removeEventListener('keydown', keyboardController.onKeyDown);
			window.removeEventListener('keyup', keyboardController.onKeyUp);
			window.removeEventListener('blur', keyboardController.onBlur);
			if (dropzoneElement) {
				dropzoneElement.removeEventListener('dragover', resourceDropController.handleDragOver, true);
				dropzoneElement.removeEventListener('drop', resourceDropController.handleDrop, true);
				dropzoneElement.removeEventListener('dragleave', resourceDropController.handleDragLeave);
			}
		};
	});
</script>

<ComposerModals
	bind:showComparison
	{ComparisonModal}
	{comparisonTarget}
	applyComparisonToPrompt={promptComparisonController.apply}
	bind:showTools
	bind:showSkills
	bind:showInputVariablesModal
	{inputVariables}
	onSaveInputVariables={promptVariableController.completeInputVariables}
	bind:showValvesModal
	{selectedValvesType}
	{selectedValvesItemId}
	onValvesClosed={() => {
		integrationsMenuCloseOnOutsideClick = true;
	}}
	bind:showInputModal
	bind:inputContent
	onInputModalTyping={handleTypingInput}
	onInputModalChange={(content) => {
		chatInputElement?.setContent(content?.json ?? null);
	}}
	onInputModalClose={async () => {
		await tick();
		focus();
	}}
	bind:showDrivePickerModal
	onSelectDriveFiles={attachPickedDriveFiles}
	onDriveAuthError={promptGoogleDriveConnect}
	{oauthRedirectHandler}
	{chatInputDraft}
/>

{#if loaded}
	<div class="w-full">
		<div class=" mx-auto inset-x-0 bg-transparent flex justify-center">
			<div
				class="flex flex-col px-3 {($settings?.widescreenMode ?? null)
					? 'max-w-full'
					: 'max-w-[58rem]'} w-full"
			>
				<div class="relative">
					{#if typingUsers.length > 0}
						<div
							class="absolute -top-7 inset-x-0 pointer-events-none select-none bg-linear-to-t from-white dark:from-gray-900 to-transparent pb-2.5"
						>
							<div class="text-xs px-1 mt-1.5 flex items-center gap-1.5">
								<Skeleton size="xs" />
								<div class="min-w-0 truncate">
									<span class="font-normal text-black dark:text-white">
										{typingUsers.map((user) => user.name).join(', ')}
									</span>
									{typingUsers.length === 1 ? $i18n.t('is typing...') : $i18n.t('are typing...')}
								</div>
							</div>
						</div>
					{/if}
					{#if session.autoScroll === false && session.history?.currentId}
						<div
							class=" absolute -top-12 left-0 right-0 flex justify-center z-30 pointer-events-none"
						>
							<button
								type="button"
								aria-label={$i18n.t('Scroll to bottom')}
								class=" bg-white border border-gray-100 dark:border-none dark:bg-white/20 p-1.5 rounded-full pointer-events-auto"
								onclick={() => {
									session.autoScroll = true;
									scrollToBottom();
								}}
							>
								<svg
									xmlns="http://www.w3.org/2000/svg"
									viewBox="0 0 20 20"
									fill="currentColor"
									class="w-5 h-5"
								>
									<path
										fill-rule="evenodd"
										d="M10 3a.75.75 0 01.75.75v10.638l3.96-4.158a.75.75 0 111.08 1.04l-5.25 5.5a.75.75 0 01-1.08 0l-5.25-5.5a.75.75 0 111.08-1.04l3.96 4.158V3.75A.75.75 0 0110 3z"
										clip-rule="evenodd"
									/>
								</svg>
							</button>
						</div>
					{/if}
				</div>
			</div>
		</div>

		<div class="bg-transparent">
			<div
				class="{($settings?.widescreenMode ?? null)
					? 'max-w-full'
					: 'max-w-[58rem]'} px-2 mx-auto inset-x-0"
			>
				<div>
					<input
						bind:this={filesInputElement}
						bind:files={inputFiles}
						type="file"
						hidden
						multiple
						onchange={async () => {
							if (inputFiles && inputFiles.length > 0) {
								await inputFilesHandler(Array.from(inputFiles));
							} else {
								toast.error($i18n.t(`File not found.`));
							}
							if (filesInputElement) filesInputElement.value = '';
						}}
					/>

					<form
						class="w-full flex flex-col gap-1.5"
						onsubmit={(e) => {
							e.preventDefault();
							submitPrompt(session.prompt);
						}}
					>
						<button
							id={inputId === 'chat-input'
								? 'generate-message-pair-button'
								: `${inputId}-generate-message-pair-button`}
							type="button"
							aria-label={$i18n.t('Generate message pair')}
							class="hidden"
							onclick={() => !isProcessingInputFiles && createMessagePair(session.prompt)}
						></button>

						<ComposerDock
							{askUser}
							{hitlConfirmation}
							{isActive}
							{chatTasks}
							{messageQueue}
							{onQueueSendNow}
							{onQueueEdit}
							{onQueueDelete}
						/>

						<ChatStatusPopover
							bind:show={showStatusPanel}
							{chatId}
							{contextValue}
							{contextHasThreshold}
							{contextBarPercent}
							messageQueueCount={messageQueue.length}
							chatTasksCount={chatTasks.length}
						/>

						<div
							id={inputId === 'chat-input' ? 'message-input-container' : `${inputId}-wrapper`}
							class="flex-1 flex flex-col relative w-full shadow-lg rounded-3xl border {isTemporary
								? 'border-dashed border-gray-100 dark:border-gray-800 hover:border-gray-200 focus-within:border-gray-200 hover:dark:border-gray-700 focus-within:dark:border-gray-700'
								: ' border-gray-100/50 dark:border-gray-850/50 hover:border-gray-200 focus-within:border-gray-100 hover:dark:border-gray-800 focus-within:dark:border-gray-800'} {($settings?.highContrastMode ??
							false)
								? 'focus-within:outline focus-within:outline-2 focus-within:-outline-offset-2 focus-within:outline-blue-500 [&_.ProseMirror:focus-visible]:outline-none!'
								: ''}  transition px-0.5 bg-white/5 dark:bg-gray-500/5 backdrop-blur-sm dark:text-gray-100"
							dir={($settings?.chatDirection ?? 'auto') as any}
						>
							<AttachmentStrip
								visionCapableModels={capabilities.visionCapableModels}
								onRemoveFileAt={(idx) => attachmentCollection.removeAt(idx)}
							/>

							<div class="px-2 relative">
								{#if session.prompt.split('\n').length > 2}
									<button
										type="button"
										class="absolute top-2.5 right-3 z-20 p-1 rounded-lg hover:bg-gray-100/50 dark:hover:bg-gray-800/50"
										aria-label={$i18n.t('Expand input')}
										onclick={() => {
											showInputModal = true;
										}}
									>
										<Expand />
									</button>
								{/if}

								<div
									class="scrollbar-hidden rtl:text-right ltr:text-left bg-transparent dark:text-gray-100 outline-hidden w-full pb-0.5 px-1 resize-none h-fit max-h-96 overflow-auto {session
										.files.length === 0
										? session.atSelectedModel !== undefined
											? 'pt-1'
											: 'pt-2'
										: ''}"
									id={`${inputId}-container`}
									data-composer-id={inputId}
									oninput={handleTypingInput}
								>
									{#if suggestions}
										{#key $settings?.richTextInput ?? true}
											{#key $settings?.showFormattingToolbar ?? false}
												<RichTextInput
													bind:this={chatInputElement}
													id={inputId}
													editable={!showInputModal}
													onChange={(content) => {
														if (session.prompt !== content.md) {
															session.prompt = content.md;
														}
														inputContent = content;
														command = getCommand();
													}}
													json={true}
													richText={$settings?.richTextInput ?? true}
													messageInput={true}
													followUpSuggestion={!generating &&
													session.history?.messages?.[session.history?.currentId ?? '']?.role ===
														'assistant' &&
													session.history?.messages?.[session.history?.currentId ?? '']?.done
														? (session.history.messages[session.history.currentId ?? '']
																.followUps?.[0] ?? '')
														: ''}
													showFormattingToolbar={$settings?.showFormattingToolbar ?? false}
													floatingMenuPlacement={'top-start'}
													insertPromptAsRichText={$settings?.insertPromptAsRichText ?? false}
													shiftEnter={!($settings?.ctrlEnterToSend ?? false) &&
														!$mobile &&
														!(
															'ontouchstart' in window ||
															navigator.maxTouchPoints > 0 ||
															(navigator as any).msMaxTouchPoints > 0
														)}
													placeholder={placeholder ? placeholder : $i18n.t('Send a Message')}
													largeTextAsFile={($settings?.largeTextAsFile ?? false) && !shiftKey}
													autocomplete={Boolean(
														$config?.features?.enable_autocomplete_generation &&
															($settings?.promptAutocomplete ?? false)
													)}
													generateAutoCompletion={async (text) => {
														if (
															session.selectedModelIds.length === 0 ||
															!session.selectedModelIds.at(0)
														) {
															return null;
														}
														return await generateAutoCompletion(
															localStorage.token,
															session.selectedModelIds.at(0) ?? '',
															text,
															session.history?.currentId
																? createMessagesList(session.history, session.history.currentId)
																: null,
															'general'
														).catch(() => null);
													}}
													{suggestions}
													oncompositionstart={compositionGuard.onCompositionStart}
													oncompositionend={compositionGuard.onCompositionEnd}
													onKeydown={handleEditorKeydown}
													onPaste={handleEditorPaste}
												/>
											{/key}
										{/key}
									{/if}
								</div>
							</div>

							<ComposerToolbar
								bind:this={toolbarElement}
								{chatId}
								{inputId}
								{multipleModels}
								{toolApprovalMode}
								{isActive}
								{isProcessingInputFiles}
								fileUploadCapableModels={capabilities.fileUploadCapableModels}
								visionCapableModels={capabilities.visionCapableModels}
								showWebSearchButton={capabilities.showWebSearchButton}
								showCodeInterpreterButton={capabilities.showCodeInterpreterButton}
								showToolsButton={capabilities.showToolsButton}
								showSkillsButton={capabilities.showSkillsButton}
								hasChatVariables={capabilities.hasChatVariables}
								{pendingOAuthTools}
								{chatInputDraft}
								{integrationsMenuCloseOnOutsideClick}
								onCompare={promptComparisonController.open}
								{onModelSelect}
								{onParamChange}
								{onToolApprovalModeChange}
								{screenCaptureHandler}
								{inputFilesHandler}
								uploadFilesHandler={() => {
									filesInputElement?.click();
								}}
								uploadGoogleDriveHandler={async () => {
									try {
										const driveSession = await getDrivePickerSession(localStorage.token);
										if (driveSession.scope_profile === 'drive_file') {
											const pickedFiles = await pickDriveFiles({ multiselect: true });
											if (pickedFiles && pickedFiles.length > 0) {
												attachPickedDriveFiles(pickedFiles);
											}
											return;
										}
										showDrivePickerModal = true;
									} catch (error) {
										if (error instanceof GoogleDriveConnectionError) {
											promptGoogleDriveConnect();
											return;
										}
										console.error('Google Drive Error:', error);
										toast.error(
											$i18n.t('Error accessing Google Drive: {{error}}', {
												error: error instanceof Error ? error.message : String(error)
											})
										);
									}
								}}
								{onUpload}
								{onWebSearchToggle}
								{oauthRedirectHandler}
								onShowValves={({ type, id }) => {
									selectedValvesType = type;
									selectedValvesItemId = id;
									showValvesModal = true;
									integrationsMenuCloseOnOutsideClick = false;
								}}
								onToggleToolsModal={() => {
									showTools = !showTools;
								}}
								onToggleSkillsModal={() => {
									showSkills = !showSkills;
								}}
								{onChatVariables}
								{stopResponse}
							/>
						</div>

						<div class="mb-0.5"></div>
					</form>
				</div>
			</div>
		</div>
	</div>
{/if}

<style>
	.call-active {
		box-shadow:
			0 0 8px 2px rgb(0 0 0 / 0.25),
			0 0 20px 4px rgb(0 0 0 / 0.15);
	}

	:global(.dark) .call-active {
		box-shadow:
			0 0 8px 2px rgb(255 255 255 / 0.4),
			0 0 20px 4px rgb(255 255 255 / 0.25);
	}
</style>
