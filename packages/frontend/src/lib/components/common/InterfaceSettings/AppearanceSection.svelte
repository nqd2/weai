<script lang="ts">
	import SettingToggleRow from './SettingToggleRow.svelte';
	import {
		settingRowClass,
		settingLabelClass,
		settingControlClass,
		firstSectionHeadingClass,
		settingDescriptionClass,
		actionButtonClass
	} from './interfaceSettingsState';
	import { visibleControls } from '$lib/stores';
	import { setTextScale } from '$lib/utils/text-scale';
	import Minus from '$lib/components/icons/Minus.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		saveSettings,
		externalSettings,
		defaultSettings,
		userLocation = $bindable(),
		highContrastMode = $bindable(),
		copyFormatted = $bindable(),
		showChatTitleInTab = $bindable(),
		showChangelog = $bindable(),
		hapticFeedback = $bindable(),
		textScale = $bindable(),
		fontFamily,
		fontFamilyInput = $bindable(),
		showTextScaleSlider = $bindable(),
		showFontFamilyInput,
		isDefaultSetting,
		toggleUserLocation,
		setTextScaleHandler,
		previewFontFamily,
		setFontFamilyHandler,
		toggleFontFamilyInput
	}: {
		saveSettings: any;
		externalSettings: any;
		defaultSettings: any;
		userLocation: any;
		highContrastMode: any;
		copyFormatted: any;
		showChatTitleInTab: any;
		showChangelog: any;
		hapticFeedback: any;
		textScale: number | null;
		fontFamily: string | null;
		fontFamilyInput: any;
		showTextScaleSlider: any;
		showFontFamilyInput: any;
		isDefaultSetting: any;
		toggleUserLocation: any;
		setTextScaleHandler: any;
		previewFontFamily: any;
		setFontFamilyHandler: any;
		toggleFontFamilyInput: any;
	} = $props();
</script>

<h3 class={firstSectionHeadingClass}>
	{$i18n.t('settings.personal.interface.sections.ui.title')}
</h3>
<div>
	<div class={settingRowClass}>
		<label id="ui-scale-label" class={settingLabelClass} for="ui-scale-label-control">
			{$i18n.t('settings.personal.interface.uiScale.label')}
		</label>
		<div class={settingControlClass}>
			<button
				id="ui-scale-label-control"
				class={actionButtonClass}
				aria-live="polite"
				type="button"
				onclick={() => {
					if (textScale === null || (isDefaultSetting('textScale') && !showTextScaleSlider)) {
						textScale = textScale ?? defaultSettings.textScale ?? 1;
						showTextScaleSlider = true;
					} else {
						showTextScaleSlider = false;
						if (!externalSettings) {
							setTextScale(defaultSettings.textScale ?? 1);
						}
						textScale = null;
						saveSettings({ textScale });
					}
				}}
			>
				{#if textScale === null || (isDefaultSetting('textScale') && !showTextScaleSlider)}
					<span>{$i18n.t('Default')}</span>
				{:else}
					<span>{textScale}x</span>
				{/if}
			</button>
		</div>
	</div>
	{#if textScale !== null && (showTextScaleSlider || !isDefaultSetting('textScale'))}
		<div class=" flex items-center gap-2 px-1 pb-1">
			<button
				type="button"
				class="rounded-lg p-1 transition outline-gray-200 hover:bg-gray-100 dark:outline-gray-700 dark:hover:bg-gray-800"
				onclick={() => {
					textScale = Math.max(1, parseFloat(((textScale ?? 1) - 0.1).toFixed(2)));
					setTextScaleHandler(textScale);
				}}
				aria-labelledby="ui-scale-label"
				aria-label={$i18n.t('settings.personal.interface.decreaseUiScale.label')}
			>
				<Minus className="h-3.5 w-3.5" />
			</button>
			<div class="flex-1 flex items-center">
				<input
					id="ui-scale-slider"
					class="w-full"
					type="range"
					min="1"
					max="1.5"
					step={0.01}
					bind:value={textScale}
					onchange={() => {
						setTextScaleHandler(textScale ?? 1);
					}}
					aria-labelledby="ui-scale-label"
					aria-valuemin="1"
					aria-valuemax="1.5"
					aria-valuenow={textScale}
					aria-valuetext={`${textScale}x`}
				/>
			</div>
			<button
				type="button"
				class="rounded-lg p-1 transition outline-gray-200 hover:bg-gray-100 dark:outline-gray-700 dark:hover:bg-gray-800"
				onclick={() => {
					textScale = Math.min(1.5, parseFloat(((textScale ?? 1) + 0.1).toFixed(2)));
					setTextScaleHandler(textScale);
				}}
				aria-labelledby="ui-scale-label"
				aria-label={$i18n.t('settings.personal.interface.increaseUiScale.label')}
			>
				<Plus className="h-3.5 w-3.5" />
			</button>
		</div>
	{/if}
	<p class={settingDescriptionClass}>
		{$i18n.t('Set a local zoom level for the app interface.')}
	</p>
</div>
<div>
	<div class={settingRowClass}>
		<label id="font-family-label" class={settingLabelClass} for="font-family-label-control">
			{$i18n.t('settings.personal.interface.fontFamily.label')}
		</label>
		<div class={settingControlClass}>
			<button
				id="font-family-label-control"
				class={actionButtonClass}
				aria-labelledby="font-family-label font-family-state"
				type="button"
				onclick={toggleFontFamilyInput}
			>
				<span id="font-family-state">
					{!showFontFamilyInput && (fontFamily === null || isDefaultSetting('fontFamily'))
						? $i18n.t('Default')
						: $i18n.t('Custom')}
				</span>
			</button>
		</div>
	</div>
	{#if showFontFamilyInput || (fontFamily !== null && !isDefaultSetting('fontFamily'))}
		<div class="mt-1.5 flex items-center pb-1">
			<input
				id="font-family-input"
				aria-labelledby="font-family-label"
				class="h-7 w-full rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-600 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-500 dark:focus:border-blue-500"
				type="text"
				placeholder="Aptos"
				bind:value={fontFamilyInput}
				oninput={(event) => previewFontFamily(event.currentTarget.value)}
				onchange={(event) => setFontFamilyHandler(event.currentTarget.value)}
			/>
		</div>
	{/if}
	<p class={settingDescriptionClass}>
		{$i18n.t('settings.personal.interface.fontFamily.description')}
	</p>
</div>
<SettingToggleRow
	id="accessibility-mode-label"
	label={$i18n.t('settings.personal.interface.accessibilityMode.label')}
	description={$i18n.t('settings.personal.interface.accessibilityMode.description')}
	tooltip={true}
	bind:state={highContrastMode}
	inherited={isDefaultSetting('highContrastMode')}
	onChange={() => {
		saveSettings({ highContrastMode });
	}}
/>
<SettingToggleRow
	id="use-chat-title-as-tab-title-label"
	label={$i18n.t('settings.personal.interface.displayChatTitleInTab.label')}
	description={$i18n.t('settings.personal.interface.displayChatTitleInTab.description')}
	tooltip={true}
	bind:state={showChatTitleInTab}
	inherited={isDefaultSetting('showChatTitleInTab')}
	onChange={() => {
		saveSettings({ showChatTitleInTab });
	}}
/>
{#if $visibleControls['settings.user_location']}
	<SettingToggleRow
		id="allow-user-location-label"
		label={$i18n.t('settings.personal.interface.allowUserLocation.label')}
		description={$i18n.t('settings.personal.interface.allowUserLocation.description')}
		tooltip={true}
		bind:state={userLocation}
		inherited={isDefaultSetting('userLocation')}
		onChange={() => {
			toggleUserLocation();
		}}
	/>
{/if}
<div>
	<div class={settingRowClass}>
		<label id="haptic-feedback-label" class={settingLabelClass} for="haptic-feedback-label-control">
			{$i18n.t('settings.personal.interface.hapticFeedback.label')} ({$i18n.t(
				'settings.personal.interface.android.label'
			)})
		</label>
		<div class={settingControlClass}>
			<Switch
				ariaLabelledbyId="haptic-feedback-label"
				tooltip={true}
				bind:state={hapticFeedback}
				inherited={isDefaultSetting('hapticFeedback')}
				onChange={() => {
					saveSettings({ hapticFeedback });
				}}
			/>
		</div>
	</div>
	<p class={settingDescriptionClass}>
		{$i18n.t('Use device vibration feedback on supported Android devices.')}
	</p>
</div>
<SettingToggleRow
	id="copy-formatted-label"
	label={$i18n.t('settings.personal.interface.copyFormattedText.label')}
	description={$i18n.t('settings.personal.interface.copyFormattedText.description')}
	tooltip={true}
	bind:state={copyFormatted}
	inherited={isDefaultSetting('copyFormatted')}
	onChange={() => {
		saveSettings({ copyFormatted });
	}}
/>
<SettingToggleRow
	id="whats-new-label"
	label={$i18n.t(`Show WeAI release notes on sign-in`)}
	description={$i18n.t('Show the notes once for each new WeAI version.')}
	tooltip={true}
	bind:state={showChangelog}
	inherited={isDefaultSetting('showChangelog')}
	onChange={() => {
		saveSettings({ showChangelog });
	}}
/>
