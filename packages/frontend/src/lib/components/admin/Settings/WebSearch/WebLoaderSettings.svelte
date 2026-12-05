<script lang="ts">
	import { getContext } from 'svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import AdminSettingField from '../AdminSettingField.svelte';
	import AdminSettingRow from '../AdminSettingRow.svelte';
	import {
		WEB_LOADER_FIELD_SCHEMAS,
		isFieldHiddenBySearchEngine,
		type WebFieldSchema,
		type WebLoaderSchema
	} from './webSearchEngineSchemas';
	import type { WebConfigRecord } from './webConfigSerializer';

	interface Props {
		webConfig: WebConfigRecord;
		inputClass: string;
	}

	let { webConfig = $bindable(), inputClass }: Props = $props();

	const i18n: any = getContext('i18n');

	const loaderSchema = $derived<WebLoaderSchema | null>(
		WEB_LOADER_FIELD_SCHEMAS[webConfig?.WEB_LOADER_ENGINE ?? ''] ?? null
	);

	const isAllHidden = $derived(
		Boolean(
			loaderSchema?.hideAllWhenSearchEngine &&
				webConfig?.ENABLE_WEB_SEARCH &&
				webConfig?.WEB_SEARCH_ENGINE === loaderSchema.hideAllWhenSearchEngine
		)
	);

	const sharedKeyNotice = $derived(
		loaderSchema?.sharedKeyNoticeWhenSearchEngine &&
			webConfig?.ENABLE_WEB_SEARCH &&
			webConfig?.WEB_SEARCH_ENGINE === loaderSchema.sharedKeyNoticeWhenSearchEngine.engine
			? loaderSchema.sharedKeyNoticeWhenSearchEngine.message
			: null
	);

	const visibleFields = $derived<WebFieldSchema[]>(
		!loaderSchema || isAllHidden
			? []
			: loaderSchema.fields.filter(
					(field) =>
						!isFieldHiddenBySearchEngine(
							field,
							Boolean(webConfig?.ENABLE_WEB_SEARCH),
							webConfig?.WEB_SEARCH_ENGINE ?? ''
						)
				)
	);

	function resolvePlaceholder(field: WebFieldSchema): string {
		if (!field.placeholder) return '';
		return field.translatePlaceholder === false ? field.placeholder : $i18n.t(field.placeholder);
	}
</script>

{#if sharedKeyNotice}
	<p class="text-xs text-gray-500 dark:text-gray-400">
		{$i18n.t(sharedKeyNotice)}
	</p>
{/if}

{#if visibleFields.length > 0}
	<div class="mb-2.5 flex w-full flex-col gap-2">
		{#each visibleFields as field (field.key)}
			{#if field.useSettingField}
				<AdminSettingField label={$i18n.t(field.label)} forId={field.id ?? ''}>
					{#if field.kind === 'sensitive'}
						<SensitiveInput
							variant="settings"
							placeholder={resolvePlaceholder(field)}
							bind:value={webConfig[field.key]}
						/>
					{:else}
						<input
							id={field.id}
							class={inputClass}
							type="text"
							placeholder={resolvePlaceholder(field)}
							bind:value={webConfig[field.key]}
							autocomplete="off"
						/>
					{/if}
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

					{#if field.kind === 'sensitive'}
						<SensitiveInput
							variant="settings"
							placeholder={resolvePlaceholder(field)}
							bind:value={webConfig[field.key]}
						/>
					{:else}
						<input
							id={field.id}
							class={inputClass}
							type="text"
							placeholder={resolvePlaceholder(field)}
							bind:value={webConfig[field.key]}
							autocomplete="off"
						/>
					{/if}
				</div>
			{/if}
		{/each}
	</div>
{/if}

{#if loaderSchema?.includeDefaultControls}
	<AdminSettingField
		label={$i18n.t('settings.admin.web.timeout.label')}
		description={$i18n.t('settings.admin.web.timeout.description')}
		forId="web-loader-timeout"
	>
		<input
			id="web-loader-timeout"
			class={inputClass}
			placeholder={$i18n.t('settings.admin.web.timeout.label')}
			bind:value={webConfig.WEB_LOADER_TIMEOUT}
		/>
	</AdminSettingField>

	<AdminSettingRow
		label={$i18n.t('settings.admin.web.verifySslCertificate.label')}
		description={$i18n.t('settings.admin.web.verifySslCertificate.description')}
		let:labelId
	>
		<Switch
			bind:state={webConfig.ENABLE_WEB_LOADER_SSL_VERIFICATION}
			ariaLabelledbyId={labelId}
		/>
	</AdminSettingRow>
{/if}

<AdminSettingField
	label={$i18n.t('settings.admin.web.concurrentRequests.label')}
	description={$i18n.t('settings.admin.web.concurrentRequests.description')}
	forId="web-loader-concurrent-requests"
>
	<input
		id="web-loader-concurrent-requests"
		class={inputClass}
		placeholder={$i18n.t('settings.admin.web.concurrentRequests.label')}
		bind:value={webConfig.WEB_LOADER_CONCURRENT_REQUESTS}
		required
	/>
</AdminSettingField>

<AdminSettingField
	label={$i18n.t('settings.admin.web.youtubeLanguage.label')}
	description={$i18n.t('settings.admin.web.youtubeLanguage.description')}
	forId="youtube-loader-language"
>
	<input
		id="youtube-loader-language"
		class={inputClass}
		type="text"
		placeholder={$i18n.t('Enter language codes')}
		bind:value={webConfig.YOUTUBE_LOADER_LANGUAGE}
		autocomplete="off"
	/>
</AdminSettingField>

<AdminSettingField
	label={$i18n.t('settings.admin.web.youtubeProxyUrl.label')}
	description={$i18n.t('settings.admin.web.youtubeProxyUrl.description')}
	forId="youtube-loader-proxy-url"
>
	<input
		id="youtube-loader-proxy-url"
		class={inputClass}
		type="text"
		placeholder={$i18n.t('Enter proxy URL (e.g. https://user:password@host:port)')}
		bind:value={webConfig.YOUTUBE_LOADER_PROXY_URL}
		autocomplete="off"
	/>
</AdminSettingField>
