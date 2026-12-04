<script lang="ts">
	import SettingToggleRow from './SettingToggleRow.svelte';
	import {
		settingRowClass,
		settingLabelClass,
		settingControlClass,
		sectionHeadingClass,
		settingDescriptionClass,
		actionButtonClass
	} from './interfaceSettingsState';
	import {
		canRegenerateResponses,
		canUseTemporaryChats,
		canUseWebSearch
	} from '$lib/utils/settings-access';
	import { config, user, visibleControls } from '$lib/stores';
	import Switch from '$lib/components/common/Switch.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		saveSettings,
		backgroundImageUrl = $bindable(),
		filesInputElement,
		titleAutoGenerate = $bindable(),
		autoFollowUps = $bindable(),
		autoTags = $bindable(),
		responseAutoCopy = $bindable(),
		widescreenMode = $bindable(),
		scrollOnBranchChange = $bindable(),
		scrollOnResponseGeneration = $bindable(),
		showUsername = $bindable(),
		displayMultiModelResponsesInTabs = $bindable(),
		insertSuggestionPrompt = $bindable(),
		keepFollowUpPrompts = $bindable(),
		insertFollowUpPrompt = $bindable(),
		regenerateMenu = $bindable(),
		enableMessageQueue = $bindable(),
		landingPageMode,
		chatBubble = $bindable(),
		chatDirection,
		temporaryChatByDefault = $bindable(),
		chatFadeStreamingText = $bindable(),
		collapseCodeBlocks = $bindable(),
		renderMarkdownInUserMessages = $bindable(),
		renderMarkdownInAssistantMessages = $bindable(),
		expandDetails = $bindable(),
		chatHoverPreview = $bindable(),
		renderMarkdownInPreviews = $bindable(),
		showFloatingActionButtons = $bindable(),
		stylizedPdfExport = $bindable(),
		webSearch,
		showManageFloatingActionButtonsModal = $bindable(),
		isDefaultSetting,
		toggleLandingPageMode,
		toggleTitleAutoGenerate,
		toggleResponseAutoCopy,
		toggleChangeChatDirection,
		toggleWebSearch
	}: {
		saveSettings: any;
		backgroundImageUrl: string | null;
		filesInputElement: any;
		titleAutoGenerate: any;
		autoFollowUps: any;
		autoTags: any;
		responseAutoCopy: any;
		widescreenMode: any;
		scrollOnBranchChange: any;
		scrollOnResponseGeneration: any;
		showUsername: any;
		displayMultiModelResponsesInTabs: any;
		insertSuggestionPrompt: any;
		keepFollowUpPrompts: any;
		insertFollowUpPrompt: any;
		regenerateMenu: any;
		enableMessageQueue: any;
		landingPageMode: any;
		chatBubble: any;
		chatDirection: any;
		temporaryChatByDefault: any;
		chatFadeStreamingText: any;
		collapseCodeBlocks: any;
		renderMarkdownInUserMessages: any;
		renderMarkdownInAssistantMessages: any;
		expandDetails: any;
		chatHoverPreview: any;
		renderMarkdownInPreviews: any;
		showFloatingActionButtons: any;
		stylizedPdfExport: any;
		webSearch: string | null;
		showManageFloatingActionButtonsModal: any;
		isDefaultSetting: any;
		toggleLandingPageMode: any;
		toggleTitleAutoGenerate: any;
		toggleResponseAutoCopy: any;
		toggleChangeChatDirection: any;
		toggleWebSearch: any;
	} = $props();
</script>

<div class={sectionHeadingClass}>
	{$i18n.t('settings.personal.interface.sections.chat.title')}
</div>
<SettingToggleRow
	id="enable-message-queue-label"
	label={$i18n.t('settings.personal.interface.enableMessageQueue.label')}
	description={$i18n.t('settings.personal.interface.enableMessageQueue.description')}
	tooltip={true}
	bind:state={enableMessageQueue}
	inherited={isDefaultSetting('enableMessageQueue')}
	onChange={() => {
		saveSettings({ enableMessageQueue });
	}}
/>
<div>
	<div class={settingRowClass}>
		<label id="chat-direction-label" class={settingLabelClass} for="chat-direction-label-control">
			{$i18n.t('settings.personal.interface.chatDirection.label')}
		</label>
		<button
			id="chat-direction-label-control"
			aria-labelledby="chat-direction-label chat-direction-mode"
			class={actionButtonClass}
			onclick={toggleChangeChatDirection}
			type="button"
		>
			<span id="chat-direction-mode">
				{chatDirection === 'LTR'
					? $i18n.t('LTR')
					: chatDirection === 'RTL'
						? $i18n.t('RTL')
						: $i18n.t('Auto')}
			</span>
		</button>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.chatDirection.description')}
	</p>
</div>
<div>
	<div class={settingRowClass}>
		<label
			id="landing-page-mode-label"
			class={settingLabelClass}
			for="landing-page-mode-label-control"
		>
			{$i18n.t('settings.personal.interface.landingPageMode.label')}
		</label>
		<button
			id="landing-page-mode-label-control"
			aria-labelledby="landing-page-mode-label notification-sound-state"
			class={actionButtonClass}
			onclick={() => {
				toggleLandingPageMode();
			}}
			type="button"
		>
			<span id="notification-sound-state"
				>{landingPageMode === ''
					? $i18n.t('Default')
					: $i18n.t('settings.personal.interface.sections.chat.title')}</span
			>
		</button>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.landingPageMode.description')}
	</p>
</div>
<div>
	<div class={settingRowClass}>
		<label id="chat-background-label" class={settingLabelClass} for="chat-background-label-control">
			{$i18n.t('settings.personal.interface.chatBackgroundImage.label')}
		</label>
		<button
			id="chat-background-label-control"
			aria-labelledby="chat-background-label background-image-url-state"
			class={actionButtonClass}
			onclick={() => {
				if (backgroundImageUrl !== null) {
					backgroundImageUrl = null;
					saveSettings({ backgroundImageUrl });
				} else {
					filesInputElement?.click();
				}
			}}
			type="button"
		>
			<span id="background-image-url-state"
				>{backgroundImageUrl !== null ? $i18n.t('Reset') : $i18n.t('Upload')}</span
			>
		</button>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.chatBackgroundImage.description')}
	</p>
</div>
{#if $visibleControls['settings.chat_bubble']}
	<SettingToggleRow
		id="chat-bubble-ui-label"
		label={$i18n.t('settings.personal.interface.chatBubbleUi.label')}
		description={$i18n.t('settings.personal.interface.chatBubbleUi.description')}
		tooltip={true}
		bind:state={chatBubble}
		inherited={isDefaultSetting('chatBubble')}
		onChange={() => {
			saveSettings({ chatBubble });
		}}
	/>
{/if}
{#if !chatBubble}
	<SettingToggleRow
		id="chat-bubble-username-label"
		label={$i18n.t('settings.personal.interface.displayTheUsernameInsteadOfYouInTheChat.label')}
		description={$i18n.t(
			'settings.personal.interface.displayTheUsernameInsteadOfYouInTheChat.description'
		)}
		tooltip={true}
		bind:state={showUsername}
		inherited={isDefaultSetting('showUsername')}
		onChange={() => {
			saveSettings({ showUsername });
		}}
	/>
{/if}
{#if $visibleControls['settings.widescreen']}
	<SettingToggleRow
		id="widescreen-mode-label"
		label={$i18n.t('settings.personal.interface.widescreenMode.label')}
		description={$i18n.t('settings.personal.interface.widescreenMode.description')}
		tooltip={true}
		bind:state={widescreenMode}
		inherited={isDefaultSetting('widescreenMode')}
		onChange={() => {
			saveSettings({ widescreenMode });
		}}
	/>
{/if}
{#if canUseTemporaryChats({ user: $user, config: $config })}
	<SettingToggleRow
		id="temp-chat-default-label"
		label={$i18n.t('settings.personal.interface.temporaryChatByDefault.label')}
		description={$i18n.t('settings.personal.interface.temporaryChatByDefault.description')}
		tooltip={true}
		bind:state={temporaryChatByDefault}
		inherited={isDefaultSetting('temporaryChatByDefault')}
		onChange={() => {
			saveSettings({ temporaryChatByDefault });
		}}
	/>
{/if}
<SettingToggleRow
	id="fade-streaming-label"
	label={$i18n.t('settings.personal.interface.fadeEffectForStreamingText.label')}
	description={$i18n.t('settings.personal.interface.fadeEffectForStreamingText.description')}
	tooltip={true}
	bind:state={chatFadeStreamingText}
	inherited={isDefaultSetting('chatFadeStreamingText')}
	onChange={() => {
		saveSettings({ chatFadeStreamingText });
	}}
/>
<SettingToggleRow
	id="render-markdown-user-label"
	label={$i18n.t('settings.personal.interface.renderMarkdownInUserMessages.label')}
	description={$i18n.t('settings.personal.interface.renderMarkdownInUserMessages.description')}
	tooltip={true}
	bind:state={renderMarkdownInUserMessages}
	inherited={isDefaultSetting('renderMarkdownInUserMessages')}
	onChange={() => {
		saveSettings({ renderMarkdownInUserMessages });
	}}
/>
<SettingToggleRow
	id="render-markdown-assistant-label"
	label={$i18n.t('settings.personal.interface.renderMarkdownInAssistantMessages.label')}
	description={$i18n.t('settings.personal.interface.renderMarkdownInAssistantMessages.description')}
	tooltip={true}
	bind:state={renderMarkdownInAssistantMessages}
	inherited={isDefaultSetting('renderMarkdownInAssistantMessages')}
	onChange={() => {
		saveSettings({ renderMarkdownInAssistantMessages });
	}}
/>
<SettingToggleRow
	id="render-markdown-in-previews-label"
	label={$i18n.t('settings.personal.interface.renderMarkdownInPreviews.label')}
	description={$i18n.t('settings.personal.interface.renderMarkdownInPreviews.description')}
	tooltip={true}
	bind:state={renderMarkdownInPreviews}
	inherited={isDefaultSetting('renderMarkdownInPreviews')}
	onChange={() => {
		saveSettings({ renderMarkdownInPreviews });
	}}
/>
{#if $config?.features?.enable_title_generation}
	<SettingToggleRow
		id="auto-generation-label"
		label={$i18n.t('settings.personal.interface.titleAutoGeneration.label')}
		description={$i18n.t('settings.personal.interface.titleAutoGeneration.description')}
		tooltip={true}
		bind:state={titleAutoGenerate}
		inherited={isDefaultSetting('titleAutoGenerate')}
		onChange={() => {
			toggleTitleAutoGenerate();
		}}
	/>
{/if}
{#if $config?.features?.enable_follow_up_generation}
	<SettingToggleRow
		id="follow-up-auto-generation-label"
		label={$i18n.t('settings.personal.interface.followUpAutoGeneration.label')}
		description={$i18n.t('settings.personal.interface.followUpAutoGeneration.description')}
		tooltip={true}
		bind:state={autoFollowUps}
		inherited={isDefaultSetting('autoFollowUps')}
		onChange={() => {
			saveSettings({ autoFollowUps });
		}}
	/>
{/if}
{#if $config?.features?.enable_tags_generation}
	<SettingToggleRow
		id="chat-tags-label"
		label={$i18n.t('settings.personal.interface.chatTagsAutoGeneration.label')}
		description={$i18n.t('settings.personal.interface.chatTagsAutoGeneration.description')}
		tooltip={true}
		bind:state={autoTags}
		inherited={isDefaultSetting('autoTags')}
		onChange={() => {
			saveSettings({ autoTags });
		}}
	/>
{/if}
<SettingToggleRow
	id="auto-copy-label"
	label={$i18n.t('settings.personal.interface.autoCopyResponseToClipboard.label')}
	description={$i18n.t('settings.personal.interface.autoCopyResponseToClipboard.description')}
	tooltip={true}
	bind:state={responseAutoCopy}
	inherited={isDefaultSetting('responseAutoCopy')}
	onChange={() => {
		toggleResponseAutoCopy();
	}}
/>
<SettingToggleRow
	id="response-auto-scroll-label"
	label={$i18n.t('settings.personal.interface.responseAutoScroll.label')}
	description={$i18n.t('settings.personal.interface.responseAutoScroll.description')}
	tooltip={true}
	bind:state={scrollOnResponseGeneration}
	inherited={isDefaultSetting('scrollOnResponseGeneration')}
	onChange={() => {
		saveSettings({ scrollOnResponseGeneration });
	}}
/>
<SettingToggleRow
	id="scroll-on-branch-change-label"
	label={$i18n.t('settings.personal.interface.scrollOnBranchChange.label')}
	description={$i18n.t('settings.personal.interface.scrollOnBranchChange.description')}
	tooltip={true}
	bind:state={scrollOnBranchChange}
	inherited={isDefaultSetting('scrollOnBranchChange')}
	onChange={() => {
		saveSettings({ scrollOnBranchChange });
	}}
/>
<SettingToggleRow
	id="insert-suggestion-prompt-label"
	label={$i18n.t('settings.personal.interface.insertSuggestionPromptToInput.label')}
	description={$i18n.t('settings.personal.interface.insertSuggestionPromptToInput.description')}
	tooltip={true}
	bind:state={insertSuggestionPrompt}
	inherited={isDefaultSetting('insertSuggestionPrompt')}
	onChange={() => {
		saveSettings({ insertSuggestionPrompt });
	}}
/>
<SettingToggleRow
	id="keep-follow-up-prompts-label"
	label={$i18n.t('settings.personal.interface.keepFollowUpPromptsInChat.label')}
	description={$i18n.t('settings.personal.interface.keepFollowUpPromptsInChat.description')}
	tooltip={true}
	bind:state={keepFollowUpPrompts}
	inherited={isDefaultSetting('keepFollowUpPrompts')}
	onChange={() => {
		saveSettings({ keepFollowUpPrompts });
	}}
/>
<SettingToggleRow
	id="insert-follow-up-prompt-label"
	label={$i18n.t('settings.personal.interface.insertFollowUpPromptToInput.label')}
	description={$i18n.t('settings.personal.interface.insertFollowUpPromptToInput.description')}
	tooltip={true}
	bind:state={insertFollowUpPrompt}
	inherited={isDefaultSetting('insertFollowUpPrompt')}
	onChange={() => {
		saveSettings({ insertFollowUpPrompt });
	}}
/>
{#if canRegenerateResponses({ user: $user, config: $config })}
	<SettingToggleRow
		id="regenerate-menu-label"
		label={$i18n.t('settings.personal.interface.regenerateMenu.label')}
		description={$i18n.t('settings.personal.interface.regenerateMenu.description')}
		tooltip={true}
		bind:state={regenerateMenu}
		inherited={isDefaultSetting('regenerateMenu')}
		onChange={() => {
			saveSettings({ regenerateMenu });
		}}
	/>
{/if}
<SettingToggleRow
	id="always-collapse-label"
	label={$i18n.t('settings.personal.interface.alwaysCollapseCodeBlocks.label')}
	description={$i18n.t('settings.personal.interface.alwaysCollapseCodeBlocks.description')}
	tooltip={true}
	bind:state={collapseCodeBlocks}
	inherited={isDefaultSetting('collapseCodeBlocks')}
	onChange={() => {
		saveSettings({ collapseCodeBlocks });
	}}
/>
<SettingToggleRow
	id="always-expand-label"
	label={$i18n.t('settings.personal.interface.alwaysExpandDetails.label')}
	description={$i18n.t('settings.personal.interface.alwaysExpandDetails.description')}
	tooltip={true}
	bind:state={expandDetails}
	inherited={isDefaultSetting('expandDetails')}
	onChange={() => {
		saveSettings({ expandDetails });
	}}
/>
<SettingToggleRow
	id="chat-hover-preview-label"
	label={$i18n.t('settings.personal.interface.chatHoverPreviews.label')}
	description={$i18n.t('settings.personal.interface.chatHoverPreviews.description')}
	tooltip={true}
	bind:state={chatHoverPreview}
	inherited={isDefaultSetting('chatHoverPreview')}
	onChange={() => {
		saveSettings({ chatHoverPreview });
	}}
/>
<SettingToggleRow
	id="keep-followup-prompts-label"
	label={$i18n.t('settings.personal.interface.displayMultiModelResponsesInTabs.label')}
	description={$i18n.t('settings.personal.interface.displayMultiModelResponsesInTabs.description')}
	tooltip={true}
	bind:state={displayMultiModelResponsesInTabs}
	inherited={isDefaultSetting('displayMultiModelResponsesInTabs')}
	onChange={() => {
		saveSettings({ displayMultiModelResponsesInTabs });
	}}
/>
<SettingToggleRow
	id="stylized-pdf-export-label"
	label={$i18n.t('settings.personal.interface.stylizedPdfExport.label')}
	description={$i18n.t('settings.personal.interface.stylizedPdfExport.description')}
	tooltip={true}
	bind:state={stylizedPdfExport}
	inherited={isDefaultSetting('stylizedPdfExport')}
	onChange={() => {
		saveSettings({ stylizedPdfExport });
	}}
/>
{#if $visibleControls['settings.floating_action_buttons']}
	<div>
		<div class={settingRowClass}>
			<label
				id="floating-action-buttons-label"
				class={settingLabelClass}
				for="floating-action-buttons-label-control"
			>
				{$i18n.t('settings.personal.interface.floatingQuickActions.label')}
			</label>
			<div class={settingControlClass}>
				{#if showFloatingActionButtons}
					<button
						class={actionButtonClass}
						type="button"
						aria-label={$i18n.t(
							'settings.personal.interface.openModalToManageFloatingQuickActions.label'
						)}
						onclick={() => {
							showManageFloatingActionButtonsModal = true;
						}}
					>
						{$i18n.t('Manage')}
					</button>
				{/if}
				<Switch
					ariaLabelledbyId="floating-action-buttons-label"
					tooltip={true}
					bind:state={showFloatingActionButtons}
					inherited={isDefaultSetting('showFloatingActionButtons')}
					onChange={() => {
						saveSettings({ showFloatingActionButtons });
					}}
				/>
			</div>
		</div>
		<p class={settingDescriptionClass}>
			{$i18n.t('Show the floating quick-action toolbar in chat.')}
		</p>
	</div>
{/if}
{#if canUseWebSearch({ user: $user, config: $config })}
	<div>
		<div class={settingRowClass}>
			<label
				id="web-search-in-chat-label"
				class={settingLabelClass}
				for="web-search-in-chat-label-control"
			>
				{$i18n.t('settings.personal.interface.webSearchInChat.label')}
			</label>
			<button
				id="web-search-in-chat-label-control"
				aria-labelledby="web-search-in-chat-label web-search-state"
				class={actionButtonClass}
				onclick={() => {
					toggleWebSearch();
				}}
				type="button"
			>
				<span id="web-search-state"
					>{webSearch === 'always' ? $i18n.t('Always') : $i18n.t('Default')}</span
				>
			</button>
		</div>
		<p class={settingDescriptionClass}>
			{$i18n.t('settings.personal.interface.webSearchInChat.description')}
		</p>
	</div>
{/if}
