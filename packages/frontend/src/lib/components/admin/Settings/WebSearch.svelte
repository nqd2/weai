<script lang="ts">
	import { getRAGConfig, updateRAGConfig } from '$lib/apis/retrieval';
	import Switch from '$lib/components/common/Switch.svelte';
	import { config } from '$lib/stores';
	import { onMount, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import Textarea from '$lib/components/common/Textarea.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import AdminSettingField from './AdminSettingField.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import SearchEngineSettings from './WebSearch/SearchEngineSettings.svelte';
	import WebLoaderSettings from './WebSearch/WebLoaderSettings.svelte';
	import {
		WEB_LOADER_ENGINE_OPTIONS,
		WEB_SEARCH_ENGINE_OPTIONS
	} from './WebSearch/webSearchEngineSchemas';
	import {
		deserializeWebConfig,
		serializeWebConfig,
		type WebConfigRecord
	} from './WebSearch/webConfigSerializer';

	interface Props {
		saveHandler: () => void | Promise<void>;
	}

	let { saveHandler }: Props = $props();

	const i18n: any = getContext('i18n');

	let webConfig = $state<WebConfigRecord | null>(null);

	const inputClass =
		'w-full rounded-lg border border-gray-200 bg-white px-2 py-1.5 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-400 focus:border-blue-500 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-500 dark:focus:border-blue-400';
	const textareaClass = inputClass;

	const submitHandler = async (): Promise<boolean> => {
		if (!webConfig) return false;

		const serialized = serializeWebConfig(webConfig);
		if (!serialized.ok || !serialized.payload) {
			toast.error(serialized.error ?? $i18n.t('Invalid web search configuration.'));
			return false;
		}

		await updateRAGConfig(localStorage.token, {
			web: serialized.payload
		});
		return true;
	};

	const handleSubmit = async (e: SubmitEvent) => {
		e.preventDefault();
		const saved = await submitHandler();
		if (saved) {
			await saveHandler();
		}
	};

	onMount(async () => {
		const res = await getRAGConfig(localStorage.token);
		if (res?.web) {
			webConfig = deserializeWebConfig(res.web);
		}
	});
</script>

<form class="flex h-full flex-col justify-between text-sm" onsubmit={handleSubmit}>
	<h2 class="mb-4 text-sm font-medium text-gray-900 dark:text-white">
		{$i18n.t('settings.admin.web.title')}
	</h2>

	<div class="scrollbar-hover min-h-0 flex-1 overflow-y-auto pr-1.5">
		{#if webConfig}
			<AdminSettingSection first title={$i18n.t('settings.admin.web.sections.search.title')}>
				<AdminSettingRow
					label={$i18n.t('settings.admin.web.webSearch.label')}
					description={$i18n.t('settings.admin.web.webSearch.description')}
					let:labelId
				>
					<Switch bind:state={webConfig.ENABLE_WEB_SEARCH} ariaLabelledbyId={labelId} />
				</AdminSettingRow>

				{#if webConfig.ENABLE_WEB_SEARCH}
					<AdminSettingRow
						label={$i18n.t('settings.admin.web.webSearchConfirmation.label')}
						description={$i18n.t('settings.admin.web.webSearchConfirmation.description')}
						let:labelId
					>
						<Switch
							bind:state={webConfig.ENABLE_WEB_SEARCH_CONFIRMATION}
							ariaLabelledbyId={labelId}
						/>
					</AdminSettingRow>

					{#if webConfig.ENABLE_WEB_SEARCH_CONFIRMATION}
						<AdminSettingField
							label={$i18n.t('settings.admin.web.webSearchConfirmationContent.label')}
							description={$i18n.t('settings.admin.web.webSearchConfirmationContent.description')}
						>
							<Textarea
								className={textareaClass}
								placeholder={$i18n.t(
									'Your query will be sent to the configured web search provider.'
								)}
								bind:value={webConfig.WEB_SEARCH_CONFIRMATION_CONTENT}
							/>
						</AdminSettingField>
					{/if}

					<AdminSettingRow
						label={$i18n.t('settings.admin.web.webSearchEngine.label')}
						description={$i18n.t('settings.admin.web.webSearchEngine.description')}
						let:labelId
					>
						<SettingsSelect
							id={`${labelId}-control`}
							bind:value={webConfig.WEB_SEARCH_ENGINE}
							placeholder={$i18n.t('Select a engine')}
							required
						>
							<option disabled selected value="">{$i18n.t('Select a engine')}</option>
							{#each WEB_SEARCH_ENGINE_OPTIONS as engine (engine.id)}
								<option
									value={engine.id}
									disabled={Boolean(engine.disabledWhenSlim && $config?.features?.slim)}
								>
									{engine.label ?? engine.id}
								</option>
							{/each}
						</SettingsSelect>
					</AdminSettingRow>

					<SearchEngineSettings bind:webConfig {inputClass} {textareaClass} />
				{/if}

				<AdminSettingRow
					label={$i18n.t('settings.admin.web.bypassEmbeddingAndRetrieval.label')}
					description={webConfig.BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL
						? $i18n.t('settings.admin.web.bypassEmbeddingAndRetrieval.description')
						: $i18n.t('Use segmented retrieval for focused and relevant content extraction.')}
					let:labelId
				>
					<Switch
						bind:state={webConfig.BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL}
						ariaLabelledbyId={labelId}
					/>
				</AdminSettingRow>

				{#if webConfig.ENABLE_WEB_SEARCH}
					<AdminSettingRow
						label={$i18n.t('settings.admin.web.bypassWebLoader.label')}
						description={$i18n.t('settings.admin.web.bypassWebLoader.description')}
						let:labelId
					>
						<Switch
							bind:state={webConfig.BYPASS_WEB_SEARCH_WEB_LOADER}
							ariaLabelledbyId={labelId}
						/>
					</AdminSettingRow>
				{/if}

				<AdminSettingRow
					label={$i18n.t('settings.admin.web.trustProxyEnvironment.label')}
					description={webConfig.WEB_SEARCH_TRUST_ENV
						? $i18n.t('settings.admin.web.trustProxyEnvironment.description')
						: $i18n.t('Fetch page contents without proxy environment variables.')}
					let:labelId
				>
					<Switch bind:state={webConfig.WEB_SEARCH_TRUST_ENV} ariaLabelledbyId={labelId} />
				</AdminSettingRow>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('settings.admin.web.sections.loader.title')}>
				<AdminSettingRow
					label={$i18n.t('settings.admin.web.webLoaderEngine.label')}
					description={$i18n.t('settings.admin.web.webLoaderEngine.description')}
					let:labelId
				>
					<SettingsSelect
						id={`${labelId}-control`}
						bind:value={webConfig.WEB_LOADER_ENGINE}
						placeholder={$i18n.t('Select a engine')}
					>
						<option value="">{$i18n.t('Default')}</option>
						{#each WEB_LOADER_ENGINE_OPTIONS as engine (engine.id)}
							<option
								value={engine.id}
								disabled={Boolean(engine.disabledWhenSlim && $config?.features?.slim)}
							>
								{engine.id}
							</option>
						{/each}
					</SettingsSelect>
				</AdminSettingRow>

				<WebLoaderSettings bind:webConfig {inputClass} />
			</AdminSettingSection>
		{/if}
	</div>

	<div class="flex justify-end pt-6 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
