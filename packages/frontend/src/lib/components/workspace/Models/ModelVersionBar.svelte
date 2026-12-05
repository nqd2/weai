<script lang="ts">
	import ModelHistory from './ModelHistory.svelte';
	import { user } from '$lib/stores';
	import ChevronLeft from '$lib/components/icons/ChevronLeft.svelte';
	import LanguageModeSelect from '$lib/components/common/LanguageModeSelect.svelte';
	import AccessButton from '$lib/components/common/AccessButton.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		historyMenu = $bindable(),
		selectedVersion = $bindable(),
		selectingVersion = $bindable(),
		promotingVersion = $bindable(),
		allowNavigation = $bindable(),
		discardThen,
		showAccessControlModal = $bindable(),
		languages,
		editingLocale = $bindable(),
		readOnly,
		onBack,
		model,
		edit,
		admin,
		productionHandler,
		historical,
		dirty,
		translatedLocales
	}: {
		historyMenu: any;
		selectedVersion: any;
		selectingVersion: any;
		promotingVersion: any;
		allowNavigation: any;
		discardThen: any;
		showAccessControlModal: any;
		languages: any;
		editingLocale: any;
		readOnly: any;
		onBack: any;
		model: any;
		edit: any;
		admin: any;
		productionHandler: any;
		historical: any;
		dirty: any;
		translatedLocales: any;
	} = $props();
</script>

<div class="flex shrink-0 items-center gap-3" class:px-3={!admin}>
	{#if onBack}
		<button
			class="flex h-6 w-fit shrink-0 items-center gap-1 whitespace-nowrap rounded-md text-xs text-gray-400 transition-colors duration-75 hover:text-gray-700 dark:text-gray-600 dark:hover:text-gray-300"
			type="button"
			onclick={() => {
				discardThen(() => {
					allowNavigation = true;
					onBack?.();
				});
			}}
		>
			<ChevronLeft className="size-3" strokeWidth="2" />
			<span>{$i18n.t('Back')}</span>
		</button>
	{/if}
	{#if edit && model?.version_id && !readOnly}
		<ModelHistory
			bind:this={historyMenu}
			{model}
			{dirty}
			bind:selected={selectedVersion}
			bind:selecting={selectingVersion}
			bind:promoting={promotingVersion}
			onProduction={productionHandler}
		/>
	{/if}
	<div class="ms-auto flex shrink-0 items-center gap-1 pr-0.5">
		{#if !historical && !readOnly}
			<LanguageModeSelect
				bind:value={editingLocale}
				{languages}
				{translatedLocales}
				className="w-fit"
			/>
		{/if}
		{#if !historical && !readOnly && ($user?.permissions?.sharing?.models || $user?.role === 'admin')}
			<AccessButton onClick={() => (showAccessControlModal = true)} />
		{/if}
	</div>
</div>
