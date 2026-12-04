<script lang="ts">
	import SettingToggleRow from './SettingToggleRow.svelte';
	import {
		settingRowClass,
		settingLabelClass,
		sectionHeadingClass,
		settingDescriptionClass,
		actionButtonClass
	} from './interfaceSettingsState';
	import { config, visibleControls } from '$lib/stores';

	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		saveSettings,
		richTextInput = $bindable(),
		showFormattingToolbar = $bindable(),
		insertPromptAsRichText = $bindable(),
		promptAutocomplete = $bindable(),
		largeTextAsFile = $bindable(),
		ctrlEnterToSend,
		isDefaultSetting,
		togglectrlEnterToSend
	}: {
		saveSettings: any;
		richTextInput: any;
		showFormattingToolbar: any;
		insertPromptAsRichText: any;
		promptAutocomplete: any;
		largeTextAsFile: any;
		ctrlEnterToSend: any;
		isDefaultSetting: any;
		togglectrlEnterToSend: any;
	} = $props();
</script>

<div class={sectionHeadingClass}>
	{$i18n.t('settings.personal.interface.sections.input.title')}
</div>
<div>
	<div class={settingRowClass}>
		<label
			id="enter-key-behavior-label"
			class={settingLabelClass}
			for="enter-key-behavior-label-control"
		>
			{$i18n.t('settings.personal.interface.enterKeyBehavior.label')}
		</label>
		<button
			id="enter-key-behavior-label-control"
			aria-labelledby="enter-key-behavior-label"
			class={actionButtonClass}
			onclick={() => {
				togglectrlEnterToSend();
			}}
			type="button"
		>
			<span id="ctrl-enter-to-send-state"
				>{ctrlEnterToSend === true ? $i18n.t('Ctrl+Enter to Send') : $i18n.t('Enter to Send')}</span
			>
		</button>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.enterKeyBehavior.description')}
	</p>
</div>
{#if $visibleControls['settings.rich_text_input']}
	<SettingToggleRow
		id="rich-input-label"
		label={$i18n.t('settings.personal.interface.richTextInputForChat.label')}
		description={$i18n.t('settings.personal.interface.richTextInputForChat.description')}
		tooltip={true}
		bind:state={richTextInput}
		inherited={isDefaultSetting('richTextInput')}
		onChange={() => {
			saveSettings({ richTextInput });
		}}
	/>
{/if}
{#if $config?.features?.enable_autocomplete_generation}
	<SettingToggleRow
		id="prompt-autocompletion-label"
		label={$i18n.t('settings.personal.interface.promptAutocompletion.label')}
		description={$i18n.t('settings.personal.interface.promptAutocompletion.description')}
		tooltip={true}
		bind:state={promptAutocomplete}
		inherited={isDefaultSetting('promptAutocomplete')}
		onChange={() => {
			saveSettings({ promptAutocomplete });
		}}
	/>
{/if}
{#if richTextInput}
	<SettingToggleRow
		id="show-formatting-toolbar-label"
		label={$i18n.t('settings.personal.interface.showFormattingToolbar.label')}
		description={$i18n.t('settings.personal.interface.showFormattingToolbar.description')}
		tooltip={true}
		bind:state={showFormattingToolbar}
		inherited={isDefaultSetting('showFormattingToolbar')}
		onChange={() => {
			saveSettings({ showFormattingToolbar });
		}}
	/>
	<SettingToggleRow
		id="insert-prompt-as-rich-text-label"
		label={$i18n.t('settings.personal.interface.insertPromptAsRichText.label')}
		description={$i18n.t('settings.personal.interface.insertPromptAsRichText.description')}
		tooltip={true}
		bind:state={insertPromptAsRichText}
		inherited={isDefaultSetting('insertPromptAsRichText')}
		onChange={() => {
			saveSettings({ insertPromptAsRichText });
		}}
	/>
{/if}
{#if $visibleControls['settings.large_text_as_file']}
	<SettingToggleRow
		id="paste-large-label"
		label={$i18n.t('settings.personal.interface.pasteLargeTextAsFile.label')}
		description={$i18n.t('settings.personal.interface.pasteLargeTextAsFile.description')}
		tooltip={true}
		bind:state={largeTextAsFile}
		inherited={isDefaultSetting('largeTextAsFile')}
		onChange={() => {
			saveSettings({ largeTextAsFile });
		}}
	/>
{/if}
