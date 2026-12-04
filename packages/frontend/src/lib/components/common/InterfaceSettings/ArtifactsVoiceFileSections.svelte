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
	import { canUseCalls } from '$lib/utils/settings-access';
	import { config, user, visibleControls } from '$lib/stores';
	import Switch from '$lib/components/common/Switch.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		saveSettings,
		detectArtifacts = $bindable(),
		imageCompression = $bindable(),
		defaultUploadContext = $bindable(),
		showEmojiInCall = $bindable(),
		voiceInterruption = $bindable(),
		iframeSandboxAllowScripts = $bindable(),
		iframeSandboxAllowSameOrigin = $bindable(),
		iframeSandboxAllowForms = $bindable(),
		iframeSandboxAllowDownloads = $bindable(),
		showManageImageCompressionModal = $bindable(),
		isDefaultSetting
	}: {
		saveSettings: any;
		detectArtifacts: any;
		imageCompression: any;
		defaultUploadContext: any;
		showEmojiInCall: any;
		voiceInterruption: any;
		iframeSandboxAllowScripts: any;
		iframeSandboxAllowSameOrigin: any;
		iframeSandboxAllowForms: any;
		iframeSandboxAllowDownloads: any;
		showManageImageCompressionModal: any;
		isDefaultSetting: any;
	} = $props();
</script>

<div class={sectionHeadingClass}>
	{$i18n.t('settings.personal.interface.sections.artifacts.title')}
</div>
{#if $visibleControls['settings.detect_artifacts']}
	<SettingToggleRow
		id="detect-artifacts-label"
		label={$i18n.t('settings.personal.interface.detectArtifactsAutomatically.label')}
		description={$i18n.t('settings.personal.interface.detectArtifactsAutomatically.description')}
		tooltip={true}
		bind:state={detectArtifacts}
		inherited={isDefaultSetting('detectArtifacts')}
		onChange={() => {
			saveSettings({ detectArtifacts });
		}}
	/>
{/if}
{#if $visibleControls['settings.iframe_sandbox_allow_scripts']}
	<SettingToggleRow
		id="iframe-sandbox-allow-scripts-label"
		label={$i18n.t('settings.personal.interface.iframeSandboxAllowScripts.label')}
		description={$i18n.t('settings.personal.interface.iframeSandboxAllowScripts.description')}
		tooltip={true}
		bind:state={iframeSandboxAllowScripts}
		inherited={isDefaultSetting('iframeSandboxAllowScripts')}
		onChange={() => {
			saveSettings({ iframeSandboxAllowScripts });
		}}
	/>
{/if}
{#if $visibleControls['settings.iframe_sandbox_allow_same_origin']}
	<SettingToggleRow
		id="iframe-sandbox-allow-same-origin-label"
		label={$i18n.t('settings.personal.interface.iframeSandboxAllowSameOrigin.label')}
		description={$i18n.t('settings.personal.interface.iframeSandboxAllowSameOrigin.description')}
		tooltip={true}
		bind:state={iframeSandboxAllowSameOrigin}
		inherited={isDefaultSetting('iframeSandboxAllowSameOrigin')}
		onChange={() => {
			saveSettings({ iframeSandboxAllowSameOrigin });
		}}
	/>
{/if}
{#if $visibleControls['settings.iframe_sandbox_allow_forms']}
	<SettingToggleRow
		id="iframe-sandbox-allow-forms-label"
		label={$i18n.t('settings.personal.interface.iframeSandboxAllowForms.label')}
		description={$i18n.t('settings.personal.interface.iframeSandboxAllowForms.description')}
		tooltip={true}
		bind:state={iframeSandboxAllowForms}
		inherited={isDefaultSetting('iframeSandboxAllowForms')}
		onChange={() => {
			saveSettings({ iframeSandboxAllowForms });
		}}
	/>
{/if}
{#if $visibleControls['settings.iframe_sandbox_allow_downloads']}
	<SettingToggleRow
		id="iframe-sandbox-allow-downloads-label"
		label={$i18n.t('settings.personal.interface.iframeSandboxAllowDownloads.label')}
		description={$i18n.t('settings.personal.interface.iframeSandboxAllowDownloads.description')}
		tooltip={true}
		bind:state={iframeSandboxAllowDownloads}
		inherited={isDefaultSetting('iframeSandboxAllowDownloads')}
		onChange={() => {
			saveSettings({ iframeSandboxAllowDownloads });
		}}
	/>
{/if}
{#if canUseCalls({ user: $user, config: $config })}
	<div class={sectionHeadingClass}>
		{$i18n.t('settings.personal.interface.sections.voice.title')}
	</div>
	<SettingToggleRow
		id="allow-voice-interruption-in-call-label"
		label={$i18n.t('settings.personal.interface.allowVoiceInterruptionInCall.label')}
		description={$i18n.t('settings.personal.interface.allowVoiceInterruptionInCall.description')}
		tooltip={true}
		bind:state={voiceInterruption}
		inherited={isDefaultSetting('voiceInterruption')}
		onChange={() => {
			saveSettings({ voiceInterruption });
		}}
	/>
	<SettingToggleRow
		id="display-emoji-label"
		label={$i18n.t('settings.personal.interface.displayEmojiInCall.label')}
		description={$i18n.t('settings.personal.interface.displayEmojiInCall.description')}
		tooltip={true}
		bind:state={showEmojiInCall}
		inherited={isDefaultSetting('showEmojiInCall')}
		onChange={() => {
			saveSettings({ showEmojiInCall });
		}}
	/>
{/if}
<div class={sectionHeadingClass}>
	{$i18n.t('settings.personal.interface.sections.file.title')}
</div>
<div>
	<div class={settingRowClass}>
		<label
			id="default-upload-mode-label"
			class={settingLabelClass}
			for="default-upload-mode-label-control"
		>
			{$i18n.t('settings.personal.interface.defaultUploadMode.label')}
		</label>
		<button
			id="default-upload-mode-label-control"
			aria-labelledby="default-upload-mode-label default-upload-mode-state"
			class={actionButtonClass}
			onclick={() => {
				defaultUploadContext = defaultUploadContext === 'full' ? 'focused' : 'full';
				saveSettings({ defaultUploadContext });
			}}
			type="button"
		>
			<span id="default-upload-mode-state">
				{defaultUploadContext === 'full'
					? $i18n.t('Using Entire Document')
					: $i18n.t('Using Focused Retrieval')}
			</span>
		</button>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.defaultUploadMode.description')}
	</p>
</div>
<div>
	<div class={settingRowClass}>
		<label
			id="image-compression-label"
			class={settingLabelClass}
			for="image-compression-label-control"
		>
			{$i18n.t('settings.personal.interface.imageCompression.label')}
		</label>
		<div class={settingControlClass}>
			{#if imageCompression}
				<button
					class={actionButtonClass}
					type="button"
					aria-label={$i18n.t(
						'settings.personal.interface.openModalToManageImageCompression.label'
					)}
					onclick={() => {
						showManageImageCompressionModal = true;
					}}
				>
					{$i18n.t('Manage')}
				</button>
			{/if}
			<Switch
				ariaLabelledbyId="image-compression-label"
				tooltip={true}
				bind:state={imageCompression}
				inherited={isDefaultSetting('imageCompression')}
				onChange={() => {
					saveSettings({ imageCompression });
				}}
			/>
		</div>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('Compress uploaded images before sending or storage.')}
	</p>
</div>
