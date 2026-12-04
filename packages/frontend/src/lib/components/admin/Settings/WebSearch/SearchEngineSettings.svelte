<script lang="ts">
	import { getContext } from 'svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Textarea from '$lib/components/common/Textarea.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import AdminSettingField from '../AdminSettingField.svelte';
	import { SEARCH_ENGINE_FIELD_SCHEMAS, type WebFieldSchema } from './webSearchEngineSchemas';
	import type { WebConfigRecord } from './webConfigSerializer';

	interface Props {
		webConfig: WebConfigRecord;
		inputClass: string;
		textareaClass: string;
	}

	let { webConfig = $bindable(), inputClass, textareaClass }: Props = $props();

	const i18n: any = getContext('i18n');

	const activeFields = $derived<WebFieldSchema[]>(
		webConfig?.WEB_SEARCH_ENGINE
			? (SEARCH_ENGINE_FIELD_SCHEMAS[webConfig.WEB_SEARCH_ENGINE] ?? [])
			: []
	);

	function resolvePlaceholder(field: WebFieldSchema): string {
		if (!field.placeholder) return '';
		return field.translatePlaceholder === false ? field.placeholder : $i18n.t(field.placeholder);
	}
</script>

{#snippet fieldControl(field: WebFieldSchema)}
	{#if field.kind === 'sensitive'}
		<SensitiveInput
			variant="settings"
			placeholder={resolvePlaceholder(field)}
			bind:value={webConfig[field.key]}
		/>
	{:else if field.kind === 'select'}
		<SettingsSelect id={field.id} bind:value={webConfig[field.key]} className="w-full">
			{#each field.options ?? [] as option (option.value)}
				<option value={option.value}>{$i18n.t(option.label)}</option>
			{/each}
		</SettingsSelect>
	{:else if field.kind === 'datalist'}
		<input
			id={field.id}
			list={field.datalistId}
			class={inputClass}
			bind:value={webConfig[field.key]}
		/>
		{#if field.datalistId}
			<datalist id={field.datalistId}>
				{#each field.options ?? [] as option (option.value)}
					<option value={option.value}>{$i18n.t(option.label)}</option>
				{/each}
			</datalist>
		{/if}
	{:else if field.kind === 'textarea'}
		{#if field.tooltip}
			<Tooltip content={$i18n.t(field.tooltip)} placement="top-start">
				<Textarea
					className={textareaClass}
					bind:value={webConfig[field.key]}
					placeholder={resolvePlaceholder(field)}
				/>
			</Tooltip>
		{:else}
			<Textarea
				className={textareaClass}
				bind:value={webConfig[field.key]}
				placeholder={resolvePlaceholder(field)}
			/>
		{/if}
	{:else if field.kind === 'number'}
		<input
			id={field.id}
			class={inputClass}
			type="number"
			min={field.min}
			max={field.max}
			step={field.step}
			placeholder={resolvePlaceholder(field)}
			bind:value={webConfig[field.key]}
			autocomplete="off"
			required={field.required}
		/>
	{:else}
		<input
			id={field.id}
			class={inputClass}
			type="text"
			placeholder={resolvePlaceholder(field)}
			bind:value={webConfig[field.key]}
			autocomplete="off"
			required={field.required}
		/>
	{/if}
{/snippet}

{#snippet singleField(field: WebFieldSchema)}
	{#if field.useSettingField}
		<AdminSettingField
			className="mt-1.5"
			label={$i18n.t(field.label)}
			forId={field.id ?? ''}
			description={field.description ? $i18n.t(field.description) : ''}
		>
			{@render fieldControl(field)}
		</AdminSettingField>
	{:else}
		<div class="w-full">
			{#if field.id && field.kind !== 'sensitive'}
				<label
					for={field.id}
					class="mb-1 block self-center text-xs text-gray-600 dark:text-gray-400"
				>
					{$i18n.t(field.label)}
				</label>
			{:else}
				<div class="mb-1 self-center text-xs text-gray-600 dark:text-gray-400">
					{$i18n.t(field.label)}
				</div>
			{/if}
			{@render fieldControl(field)}
		</div>
	{/if}
{/snippet}

{#if activeFields.length > 0}
	<div class="mb-2.5 flex w-full flex-col gap-2">
		{#each activeFields as field (field.key)}
			{#if field.rowFields}
				<div class="flex gap-2">
					{#each field.rowFields as subField (subField.key)}
						{@render singleField(subField)}
					{/each}
				</div>
			{:else}
				{@render singleField(field)}
			{/if}
		{/each}
	</div>
{/if}

<AdminSettingField
	label={$i18n.t('settings.admin.web.searchLimits.label')}
	description={$i18n.t('settings.admin.web.searchLimits.description')}
>
	<div class="flex gap-2">
		<div class="w-full">
			<label
				for="web-search-result-count"
				class="mb-1 block self-center text-xs text-gray-600 dark:text-gray-400"
			>
				{$i18n.t('settings.admin.web.searchResultCount.label')}
			</label>
			<input
				id="web-search-result-count"
				class={inputClass}
				placeholder={$i18n.t('settings.admin.web.searchResultCount.label')}
				bind:value={webConfig.WEB_SEARCH_RESULT_COUNT}
				required
			/>
		</div>

		<div class="w-full">
			<label
				for="web-search-concurrent-requests"
				class="mb-1 block self-center text-xs text-gray-600 dark:text-gray-400"
			>
				<Tooltip
					content={$i18n.t('settings.admin.web.searchResultCount.description')}
					placement="top-start"
				>
					{$i18n.t('settings.admin.web.concurrentRequests.label')}
				</Tooltip>
			</label>
			<input
				id="web-search-concurrent-requests"
				class={inputClass}
				placeholder={$i18n.t('settings.admin.web.concurrentRequests.label')}
				bind:value={webConfig.WEB_SEARCH_CONCURRENT_REQUESTS}
				type="number"
				min="0"
			/>
		</div>
	</div>
</AdminSettingField>

<AdminSettingField
	label={$i18n.t('settings.admin.web.fetchUrlContentLengthLimit.label')}
	description={$i18n.t('settings.admin.web.fetchUrlContentLengthLimit.description')}
	forId="web-fetch-max-content-length"
>
	<input
		id="web-fetch-max-content-length"
		class={inputClass}
		placeholder={$i18n.t('No limit')}
		bind:value={webConfig.WEB_FETCH_MAX_CONTENT_LENGTH}
		type="number"
		min="0"
	/>
</AdminSettingField>

<AdminSettingField
	label={$i18n.t('settings.admin.web.domainFilterList.label')}
	description={$i18n.t('settings.admin.web.domainFilterList.description')}
	forId="web-search-domain-filter-list"
>
	<input
		id="web-search-domain-filter-list"
		class={inputClass}
		placeholder={$i18n.t(
			'Enter domains separated by commas (e.g., example.com,site.org,!excludedsite.com)'
		)}
		bind:value={webConfig.WEB_SEARCH_DOMAIN_FILTER_LIST}
	/>
</AdminSettingField>
