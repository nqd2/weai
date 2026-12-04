<script lang="ts">
	import { untrack } from 'svelte';
	import { hasSettingPath, settingPathByState } from './InterfaceSettings/interfaceSettingsState';
	import AppearanceSection from './InterfaceSettings/AppearanceSection.svelte';
	import ChatDisplaySection from './InterfaceSettings/ChatDisplaySection.svelte';
	import InputSettingsSection from './InterfaceSettings/InputSettingsSection.svelte';
	import ArtifactsVoiceFileSections from './InterfaceSettings/ArtifactsVoiceFileSections.svelte';

	import { config, settings } from '$lib/stores';
	import { onMount, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { updateUserInfo } from '$lib/apis/users';
	import { getUserPosition } from '$lib/utils/geolocation';
	import { normalizeAppFontFamily, setAppFontFamily, setTextScale } from '$lib/utils/text-scale';

	import ManageFloatingActionButtonsModal from '$lib/components/chat/Settings/Interface/ManageFloatingActionButtonsModal.svelte';
	import ManageImageCompressionModal from '$lib/components/chat/Settings/Interface/ManageImageCompressionModal.svelte';
	const i18n: any = getContext('i18n');
	interface Props {
		saveSettings: Function;
		settingsValue?: Record<string, any> | null;
		personalSettingsValue?: Record<string, any>;
	}
	let { saveSettings, settingsValue = null, personalSettingsValue = {} }: Props = $props();
	let currentSettings = $derived((settingsValue ?? $settings ?? {}) as Record<string, any>);
	let externalSettings = $derived(settingsValue !== null);
	let defaultSettings = $derived(
		($config?.ui?.default_interface_settings ?? {}) as Record<string, any>
	);
	let backgroundImageUrl: string | null = $state(null);
	let inputFiles: FileList | null = $state(null);
	let filesInputElement: HTMLInputElement | null = $state(null);
	// Addons
	let titleAutoGenerate = $state(true);
	let autoFollowUps = $state(true);
	let autoTags = $state(true);
	let responseAutoCopy = $state(false);
	let widescreenMode = $state(false);
	let splitLargeChunks = false;
	let scrollOnBranchChange = $state(true);
	let scrollOnResponseGeneration = $state(true);
	let showFilesOnTerminalSelect = true;
	let terminalFileDisplay: 'sidebar' | 'inline' = 'sidebar';
	let userLocation = $state(false);
	// Interface
	let showUsername = $state(false);
	let highContrastMode = $state(false);
	let detectArtifacts = $state(true);
	let displayMultiModelResponsesInTabs = $state(false);
	let richTextInput = $state(true);
	let showFormattingToolbar = $state(false);
	let insertPromptAsRichText = $state(false);
	let promptAutocomplete = $state(false);
	let largeTextAsFile = $state(false);
	let insertSuggestionPrompt = $state(false);
	let keepFollowUpPrompts = $state(false);
	let insertFollowUpPrompt = $state(false);
	let regenerateMenu = $state(true);
	let enableMessageQueue = $state(true);
	let landingPageMode = $state('');
	let chatBubble = $state(true);
	let chatDirection: 'LTR' | 'RTL' | 'auto' = $state('auto');
	let ctrlEnterToSend = $state(false);
	let copyFormatted = $state(false);
	let temporaryChatByDefault = $state(false);
	let chatFadeStreamingText = $state(true);
	let collapseCodeBlocks = $state(false);
	let renderMarkdownInUserMessages = $state(true);
	let renderMarkdownInAssistantMessages = $state(true);
	let expandDetails = $state(false);
	let chatHoverPreview = $state(true);
	let renderMarkdownInPreviews = $state(true);
	let showChatTitleInTab = $state(true);
	let showFloatingActionButtons = $state(true);
	let floatingActionButtons: any = $state(null);
	let imageCompression = $state(false);
	let imageCompressionSize: any = $state({
		width: '',
		height: ''
	});
	// chat export
	let stylizedPdfExport = $state(true);
	// Admin - Show Update Available Toast
	let showChangelog = $state(true);
	// File
	let defaultUploadContext: 'full' | 'focused' = $state('focused');
	let showEmojiInCall = $state(false);
	let voiceInterruption = $state(false);
	let hapticFeedback = $state(false);
	let webSearch: string | null = $state(null);
	let iframeSandboxAllowScripts = $state(true);
	let iframeSandboxAllowSameOrigin = $state(false);
	let iframeSandboxAllowForms = $state(true);
	let iframeSandboxAllowDownloads = $state(true);
	let terminalPreviewAllowSameOrigin = false;
	let showManageFloatingActionButtonsModal = $state(false);
	let showManageImageCompressionModal = $state(false);
	let textScale: number | null = $state(null);
	let fontFamily: string | null = $state(null);
	let fontFamilyInput = $state('');
	let showTextScaleSlider = $state(false);
	let showFontFamilyInput = $state(false);

	const isDefaultSetting = (stateKey: string) => {
		const path = settingPathByState[stateKey] ?? stateKey;
		return (
			!externalSettings &&
			hasSettingPath(defaultSettings, path) &&
			!hasSettingPath(personalSettingsValue, path)
		);
	};
	const toggleLandingPageMode = async () => {
		landingPageMode = landingPageMode === '' ? 'chat' : '';
		saveSettings({ landingPageMode: landingPageMode });
	};
	const toggleUserLocation = async () => {
		if (externalSettings) {
			saveSettings({ userLocation });
			return;
		}
		if (userLocation) {
			const position = await getUserPosition().catch((error) => {
				toast.error(error.message);
				return null;
			});
			if (position) {
				await updateUserInfo(localStorage.token, { location: position });
				toast.success($i18n.t('User location successfully retrieved.'));
			} else {
				userLocation = false;
			}
		}
		saveSettings({ userLocation });
	};
	const toggleTitleAutoGenerate = async () => {
		saveSettings({
			title: {
				...(currentSettings.title ?? {}),
				auto: titleAutoGenerate
			}
		});
	};
	const toggleResponseAutoCopy = async () => {
		if (externalSettings) {
			saveSettings({ responseAutoCopy: responseAutoCopy });
			return;
		}
		const permission = await navigator.clipboard
			.readText()
			.then(() => {
				return 'granted';
			})
			.catch(() => {
				return '';
			});
		if (permission === 'granted') {
			saveSettings({ responseAutoCopy: responseAutoCopy });
		} else {
			responseAutoCopy = false;
			toast.error(
				$i18n.t(
					'Clipboard write permission denied. Please check your browser settings to grant the necessary access.'
				)
			);
		}
	};
	const toggleChangeChatDirection = async () => {
		if (chatDirection === 'auto') {
			chatDirection = 'LTR';
		} else if (chatDirection === 'LTR') {
			chatDirection = 'RTL';
		} else if (chatDirection === 'RTL') {
			chatDirection = 'auto';
		}
		saveSettings({ chatDirection });
	};
	const togglectrlEnterToSend = async () => {
		ctrlEnterToSend = !ctrlEnterToSend;
		saveSettings({ ctrlEnterToSend });
	};
	export const save = async () => {
		const normalizedFontFamily = normalizeAppFontFamily(fontFamilyInput) || null;
		fontFamily = normalizedFontFamily;
		fontFamilyInput = normalizedFontFamily ?? '';
		if (!externalSettings) {
			setAppFontFamily(fontFamily || defaultFontFamily());
		}
		saveSettings({
			...(isDefaultSetting('imageCompressionSize') ? {} : { imageCompressionSize }),
			...(isDefaultSetting('fontFamily') && fontFamily === defaultFontFamily()
				? {}
				: { fontFamily })
		});
	};
	const toggleWebSearch = async () => {
		webSearch = webSearch === null ? 'always' : null;
		saveSettings({ webSearch: webSearch });
	};
	const setTextScaleHandler = (scale: number) => {
		textScale = scale;
		if (!externalSettings) {
			setTextScale(textScale);
		}
		saveSettings({ textScale });
	};
	const defaultFontFamily = () => normalizeAppFontFamily(defaultSettings.fontFamily) || null;
	const previewFontFamily = (value: string) => {
		fontFamilyInput = value;
		fontFamily = normalizeAppFontFamily(value) || null;
		if (!externalSettings) {
			setAppFontFamily(fontFamily || defaultFontFamily());
		}
	};
	const setFontFamilyHandler = (value: string | null) => {
		const normalized = normalizeAppFontFamily(value);
		fontFamily = normalized || null;
		fontFamilyInput = normalized;
		if (!externalSettings) {
			setAppFontFamily(fontFamily || defaultFontFamily());
		}
		saveSettings({ fontFamily });
	};
	const toggleFontFamilyInput = () => {
		if (!showFontFamilyInput && (fontFamily === null || isDefaultSetting('fontFamily'))) {
			fontFamily = fontFamily ?? defaultFontFamily();
			fontFamilyInput = fontFamily ?? '';
			showFontFamilyInput = true;
			if (!externalSettings) {
				setAppFontFamily(fontFamily);
			}
		} else {
			showFontFamilyInput = false;
			fontFamily = null;
			fontFamilyInput = '';
			if (!externalSettings) {
				setAppFontFamily(defaultFontFamily());
			}
			saveSettings({ fontFamily });
		}
	};
	const init = () => {
		titleAutoGenerate = currentSettings?.title?.auto ?? true;
		autoTags = currentSettings?.autoTags ?? true;
		autoFollowUps = currentSettings?.autoFollowUps ?? true;
		highContrastMode = currentSettings?.highContrastMode ?? false;
		detectArtifacts = currentSettings?.detectArtifacts ?? true;
		responseAutoCopy = currentSettings?.responseAutoCopy ?? false;
		showUsername = currentSettings?.showUsername ?? false;
		showChangelog = currentSettings?.showChangelog ?? true;
		showEmojiInCall = currentSettings?.showEmojiInCall ?? false;
		voiceInterruption = currentSettings?.voiceInterruption ?? false;
		displayMultiModelResponsesInTabs = currentSettings?.displayMultiModelResponsesInTabs ?? false;
		chatFadeStreamingText = currentSettings?.chatFadeStreamingText ?? true;
		richTextInput = currentSettings?.richTextInput ?? true;
		showFormattingToolbar = currentSettings?.showFormattingToolbar ?? false;
		insertPromptAsRichText = currentSettings?.insertPromptAsRichText ?? false;
		promptAutocomplete = currentSettings?.promptAutocomplete ?? false;
		insertSuggestionPrompt = currentSettings?.insertSuggestionPrompt ?? false;
		keepFollowUpPrompts = currentSettings?.keepFollowUpPrompts ?? false;
		insertFollowUpPrompt = currentSettings?.insertFollowUpPrompt ?? false;
		regenerateMenu = currentSettings?.regenerateMenu ?? true;
		enableMessageQueue = currentSettings?.enableMessageQueue ?? true;
		largeTextAsFile = currentSettings?.largeTextAsFile ?? false;
		copyFormatted = currentSettings?.copyFormatted ?? false;
		collapseCodeBlocks = currentSettings?.collapseCodeBlocks ?? false;
		renderMarkdownInUserMessages = currentSettings?.renderMarkdownInUserMessages ?? true;
		renderMarkdownInAssistantMessages = currentSettings?.renderMarkdownInAssistantMessages ?? true;
		expandDetails = currentSettings?.expandDetails ?? false;
		chatHoverPreview = currentSettings?.chatHoverPreview ?? true;
		renderMarkdownInPreviews = currentSettings?.renderMarkdownInPreviews ?? true;
		landingPageMode = currentSettings?.landingPageMode ?? '';
		chatBubble = currentSettings?.chatBubble ?? true;
		widescreenMode = currentSettings?.widescreenMode ?? false;
		splitLargeChunks = currentSettings?.splitLargeChunks ?? false;
		scrollOnBranchChange = currentSettings?.scrollOnBranchChange ?? true;
		scrollOnResponseGeneration = currentSettings?.scrollOnResponseGeneration ?? true;
		showFilesOnTerminalSelect = currentSettings?.showFilesOnTerminalSelect ?? true;
		terminalFileDisplay = currentSettings?.terminalFileDisplay === 'inline' ? 'inline' : 'sidebar';
		temporaryChatByDefault = currentSettings?.temporaryChatByDefault ?? false;
		chatDirection = currentSettings?.chatDirection ?? 'auto';
		userLocation = currentSettings?.userLocation ?? false;
		showChatTitleInTab = currentSettings?.showChatTitleInTab ?? true;
		iframeSandboxAllowScripts = currentSettings?.iframeSandboxAllowScripts ?? true;
		iframeSandboxAllowSameOrigin = currentSettings?.iframeSandboxAllowSameOrigin ?? false;
		iframeSandboxAllowForms = currentSettings?.iframeSandboxAllowForms ?? true;
		iframeSandboxAllowDownloads = currentSettings?.iframeSandboxAllowDownloads ?? true;
		terminalPreviewAllowSameOrigin = currentSettings?.terminalPreviewAllowSameOrigin ?? false;
		stylizedPdfExport = currentSettings?.stylizedPdfExport ?? true;
		hapticFeedback = currentSettings?.hapticFeedback ?? false;
		ctrlEnterToSend = currentSettings?.ctrlEnterToSend ?? false;
		showFloatingActionButtons = currentSettings?.showFloatingActionButtons ?? true;
		floatingActionButtons = currentSettings?.floatingActionButtons ?? null;
		imageCompression = currentSettings?.imageCompression ?? false;
		imageCompressionSize = currentSettings?.imageCompressionSize ?? { width: '', height: '' };
		backgroundImageUrl = currentSettings?.backgroundImageUrl ?? null;
		webSearch = currentSettings?.webSearch ?? null;
		textScale = currentSettings?.textScale ?? null;
		fontFamily = normalizeAppFontFamily(currentSettings?.fontFamily) || null;
		fontFamilyInput = fontFamily ?? '';
		showTextScaleSlider = false;
		showFontFamilyInput = false;
		defaultUploadContext = currentSettings?.defaultUploadContext ?? 'focused';
	};
	let lastSettingsValue = untrack(() => settingsValue);
	$effect(() => {
		if (settingsValue !== lastSettingsValue) {
			lastSettingsValue = settingsValue;
			untrack(init);
		}
	});
	onMount(async () => {
		init();
	});
</script>

<ManageFloatingActionButtonsModal
	bind:show={showManageFloatingActionButtonsModal}
	bind:floatingActionButtons
	onSave={() => {
		saveSettings({ floatingActionButtons });
	}}
/>
<ManageImageCompressionModal
	bind:show={showManageImageCompressionModal}
	bind:size={imageCompressionSize}
	onSave={() => {
		saveSettings({ imageCompressionSize });
	}}
/>
<input
	bind:this={filesInputElement}
	bind:files={inputFiles}
	type="file"
	hidden
	accept="image/*"
	onchange={() => {
		let reader = new FileReader();
		reader.onload = (event) => {
			let originalImageUrl = `${(event.target as FileReader).result}`;
			backgroundImageUrl = originalImageUrl;
			saveSettings({ backgroundImageUrl });
		};
		if (
			inputFiles &&
			inputFiles.length > 0 &&
			['image/gif', 'image/webp', 'image/jpeg', 'image/png'].includes(inputFiles[0]['type'])
		) {
			reader.readAsDataURL(inputFiles[0]);
		} else {
			console.log(`Unsupported File Type '${inputFiles?.[0]?.type}'.`);
			inputFiles = null;
		}
	}}
/>
<div class="flex flex-col gap-2.5">
	<AppearanceSection
		{saveSettings}
		{externalSettings}
		{defaultSettings}
		bind:userLocation
		bind:highContrastMode
		bind:copyFormatted
		bind:showChatTitleInTab
		bind:showChangelog
		bind:hapticFeedback
		bind:textScale
		{fontFamily}
		bind:fontFamilyInput
		bind:showTextScaleSlider
		{showFontFamilyInput}
		{isDefaultSetting}
		{toggleUserLocation}
		{setTextScaleHandler}
		{previewFontFamily}
		{setFontFamilyHandler}
		{toggleFontFamilyInput}
	/>
	<ChatDisplaySection
		{saveSettings}
		bind:backgroundImageUrl
		{filesInputElement}
		bind:titleAutoGenerate
		bind:autoFollowUps
		bind:autoTags
		bind:responseAutoCopy
		bind:widescreenMode
		bind:scrollOnBranchChange
		bind:scrollOnResponseGeneration
		bind:showUsername
		bind:displayMultiModelResponsesInTabs
		bind:insertSuggestionPrompt
		bind:keepFollowUpPrompts
		bind:insertFollowUpPrompt
		bind:regenerateMenu
		bind:enableMessageQueue
		{landingPageMode}
		bind:chatBubble
		{chatDirection}
		bind:temporaryChatByDefault
		bind:chatFadeStreamingText
		bind:collapseCodeBlocks
		bind:renderMarkdownInUserMessages
		bind:renderMarkdownInAssistantMessages
		bind:expandDetails
		bind:chatHoverPreview
		bind:renderMarkdownInPreviews
		bind:showFloatingActionButtons
		bind:stylizedPdfExport
		{webSearch}
		bind:showManageFloatingActionButtonsModal
		{isDefaultSetting}
		{toggleLandingPageMode}
		{toggleTitleAutoGenerate}
		{toggleResponseAutoCopy}
		{toggleChangeChatDirection}
		{toggleWebSearch}
	/>
	<InputSettingsSection
		{saveSettings}
		bind:richTextInput
		bind:showFormattingToolbar
		bind:insertPromptAsRichText
		bind:promptAutocomplete
		bind:largeTextAsFile
		{ctrlEnterToSend}
		{isDefaultSetting}
		{togglectrlEnterToSend}
	/>
	<ArtifactsVoiceFileSections
		{saveSettings}
		bind:detectArtifacts
		bind:imageCompression
		bind:defaultUploadContext
		bind:showEmojiInCall
		bind:voiceInterruption
		bind:iframeSandboxAllowScripts
		bind:iframeSandboxAllowSameOrigin
		bind:iframeSandboxAllowForms
		bind:iframeSandboxAllowDownloads
		bind:showManageImageCompressionModal
		{isDefaultSetting}
	/>
</div>
