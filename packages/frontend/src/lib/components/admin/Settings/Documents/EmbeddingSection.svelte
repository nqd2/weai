<script lang="ts">
	import { config } from '$lib/stores';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import CollapsibleWithSlots from '$lib/components/common/Collapsible.svelte';
	import AdminSettingField from '../AdminSettingField.svelte';
	import AdminSettingRow from '../AdminSettingRow.svelte';
	import AdminSettingSection from '../AdminSettingSection.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		updateEmbeddingModelLoading,
		showEmbeddingAdvanced = $bindable(),
		RAG_EMBEDDING_ENGINE = $bindable(),
		RAG_EMBEDDING_MODEL = $bindable(),
		RAG_EMBEDDING_QUERY_PREFIX = $bindable(),
		RAG_EMBEDDING_CONTENT_PREFIX = $bindable(),
		RAG_EMBEDDING_BATCH_SIZE = $bindable(),
		ENABLE_ASYNC_EMBEDDING = $bindable(),
		RAG_EMBEDDING_CONCURRENT_REQUESTS = $bindable(),
		OpenAIUrl = $bindable(),
		OpenAIKey = $bindable(),
		AzureOpenAIUrl = $bindable(),
		AzureOpenAIKey = $bindable(),
		AzureOpenAIVersion = $bindable(),
		inputClass,
		embeddingModelUpdateHandler
	}: {
		updateEmbeddingModelLoading: any;
		showEmbeddingAdvanced: any;
		RAG_EMBEDDING_ENGINE: any;
		RAG_EMBEDDING_MODEL: any;
		RAG_EMBEDDING_QUERY_PREFIX: any;
		RAG_EMBEDDING_CONTENT_PREFIX: any;
		RAG_EMBEDDING_BATCH_SIZE: any;
		ENABLE_ASYNC_EMBEDDING: any;
		RAG_EMBEDDING_CONCURRENT_REQUESTS: any;
		OpenAIUrl: any;
		OpenAIKey: any;
		AzureOpenAIUrl: any;
		AzureOpenAIKey: any;
		AzureOpenAIVersion: any;
		inputClass: any;
		embeddingModelUpdateHandler: any;
	} = $props();
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	const Collapsible = CollapsibleWithSlots as unknown as NamedSlotComponent<
		typeof CollapsibleWithSlots,
		'content'
	>;
</script>

<AdminSettingSection title={$i18n.t('settings.admin.documents.sections.embedding.title')}>
	<AdminSettingRow
		label={$i18n.t('settings.admin.documents.embeddingModelEngine.label')}
		description={$i18n.t('settings.admin.documents.embeddingModelEngine.description')}
	>
		{#snippet children({ labelId })}
			<SettingsSelect
				id={`${labelId}-control`}
				bind:value={RAG_EMBEDDING_ENGINE}
				placeholder={$i18n.t('Select an embedding model engine')}
				onChange={(e) => {
					const engine = (e.target as HTMLSelectElement).value;
					if (engine === 'openai') {
						RAG_EMBEDDING_MODEL = 'text-embedding-3-small';
					} else if (engine === 'azure_openai') {
						RAG_EMBEDDING_MODEL = 'text-embedding-3-small';
					} else if (engine === '') {
						RAG_EMBEDDING_MODEL = 'sentence-transformers/all-MiniLM-L6-v2';
					}
				}}
			>
				<option value="" disabled={$config?.features?.slim === true}
					>{$i18n.t('Default (SentenceTransformers)')}</option
				>
				<option value="openai">{$i18n.t('OpenAI')}</option>
				<option value="azure_openai">{$i18n.t('Azure OpenAI')}</option>
			</SettingsSelect>
		{/snippet}
	</AdminSettingRow>
	{#if RAG_EMBEDDING_ENGINE === 'openai'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.openaiurl.label')}
				description={$i18n.t('settings.admin.documents.openaiurl.description')}
				forId="embedding-openai-url"
			>
				<input
					id="embedding-openai-url"
					class={inputClass}
					placeholder={$i18n.t('settings.admin.documents.openaiurl.label')}
					bind:value={OpenAIUrl}
					required
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.openaikey.label')}
				description={$i18n.t('settings.admin.documents.openaikey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('settings.admin.documents.openaikey.label')}
					bind:value={OpenAIKey}
					required={false}
				/>
			</AdminSettingField>
		</div>
	{:else if RAG_EMBEDDING_ENGINE === 'azure_openai'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.azureopenaiurl.label')}
				description={$i18n.t('settings.admin.documents.azureopenaiurl.description')}
				forId="embedding-azure-openai-url"
			>
				<input
					id="embedding-azure-openai-url"
					class={inputClass}
					placeholder={$i18n.t('settings.admin.documents.azureopenaiurl.label')}
					bind:value={AzureOpenAIUrl}
					required
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.azureopenaikey.label')}
				description={$i18n.t('settings.admin.documents.azureopenaikey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('settings.admin.documents.azureopenaikey.label')}
					bind:value={AzureOpenAIKey}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.version.label')}
				description={$i18n.t('settings.admin.documents.version.description')}
				forId="embedding-azure-openai-version"
			>
				<input
					id="embedding-azure-openai-version"
					class={inputClass}
					placeholder={$i18n.t('settings.admin.documents.version.label')}
					bind:value={AzureOpenAIVersion}
					required
				/>
			</AdminSettingField>
		</div>
	{/if}
	<AdminSettingField
		label={$i18n.t('settings.admin.documents.embeddingModel.label')}
		description={$i18n.t('settings.admin.documents.embeddingModel.description')}
		forId="embedding-model"
	>
		<div class="flex w-full gap-2">
			<input
				id="embedding-model"
				class={inputClass}
				placeholder={$i18n.t('Set embedding model (e.g. {{model}})', {
					model: RAG_EMBEDDING_MODEL.slice(-40)
				})}
				bind:value={RAG_EMBEDDING_MODEL}
			/>
			{#if RAG_EMBEDDING_ENGINE === ''}
				<button
					class="flex size-7 shrink-0 items-center justify-center rounded-lg text-gray-500 transition-colors hover:bg-black/5 hover:text-gray-900 dark:text-gray-500 dark:hover:bg-white/5 dark:hover:text-white"
					type="button"
					onclick={() => {
						embeddingModelUpdateHandler();
					}}
					disabled={updateEmbeddingModelLoading}
					aria-label={$i18n.t('settings.admin.documents.updateEmbeddingModel.label')}
				>
					{#if updateEmbeddingModelLoading}
						<Spinner />
					{:else}
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							class="size-4"
						>
							<path
								d="M8.75 2.75a.75.75 0 0 0-1.5 0v5.69L5.03 6.22a.75.75 0 0 0-1.06 1.06l3.5 3.5a.75.75 0 0 0 1.06 0l3.5-3.5a.75.75 0 0 0-1.06-1.06L8.75 8.44V2.75Z"
							/>
							<path
								d="M3.5 9.75a.75.75 0 0 0-1.5 0v1.5A2.75 2.75 0 0 0 4.75 14h6.5A2.75 2.75 0 0 0 14 11.25v-1.5a.75.75 0 0 0-1.5 0v1.5c0 .69-.56 1.25-1.25 1.25h-6.5c-.69 0-1.25-.56-1.25-1.25v-1.5Z"
							/>
						</svg>
					{/if}
				</button>
			{/if}
		</div>
		<div class="mt-1 text-[0.6875rem] text-gray-400 dark:text-gray-600">
			{$i18n.t(
				'After changing the embedding model, reindex knowledge, knowledge search, and memory vectors for changes to take effect.'
			)}
		</div>
	</AdminSettingField>
	<AdminSettingRow
		label={$i18n.t('settings.admin.documents.embeddingBatchSize.label')}
		description={$i18n.t('settings.admin.documents.embeddingBatchSize.description')}
	>
		{#snippet children({ labelId })}
			<input
				id={`${labelId}-control`}
				bind:value={RAG_EMBEDDING_BATCH_SIZE}
				type="number"
				class="w-14 bg-transparent text-center text-xs outline-none"
				min="-2"
				max="16000"
				step="1"
			/>
		{/snippet}
	</AdminSettingRow>
	{#if RAG_EMBEDDING_ENGINE === 'openai' || RAG_EMBEDDING_ENGINE === 'azure_openai'}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.asyncEmbeddingProcessing.label')}
			description={$i18n.t('settings.admin.documents.asyncEmbeddingProcessing.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={ENABLE_ASYNC_EMBEDDING} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.embeddingConcurrentRequests.label')}
			description={$i18n.t('settings.admin.documents.embeddingConcurrentRequests.description')}
		>
			{#snippet children({ labelId })}
				<input
					id={`${labelId}-control`}
					bind:value={RAG_EMBEDDING_CONCURRENT_REQUESTS}
					type="number"
					class="w-14 bg-transparent text-center text-xs outline-none"
					min="0"
					step="1"
				/>
			{/snippet}
		</AdminSettingRow>
	{/if}
	<Collapsible
		title={$i18n.t('Advanced')}
		bind:open={showEmbeddingAdvanced}
		buttonClassName="w-full py-1 text-xs text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white transition-colors"
	>
		{#snippet content()}
			<div class="flex flex-col gap-2.5 pt-2.5">
				<AdminSettingField
					label={$i18n.t('settings.admin.documents.embeddingQueryPrefix.label')}
					description={$i18n.t('settings.admin.documents.embeddingQueryPrefix.description')}
					forId="embedding-query-prefix"
				>
					<input
						id="embedding-query-prefix"
						class={inputClass}
						placeholder={$i18n.t('Optional')}
						bind:value={RAG_EMBEDDING_QUERY_PREFIX}
					/>
				</AdminSettingField>
				<AdminSettingField
					label={$i18n.t('settings.admin.documents.embeddingContentPrefix.label')}
					description={$i18n.t('settings.admin.documents.embeddingContentPrefix.description')}
					forId="embedding-content-prefix"
				>
					<input
						id="embedding-content-prefix"
						class={inputClass}
						placeholder={$i18n.t('Optional')}
						bind:value={RAG_EMBEDDING_CONTENT_PREFIX}
					/>
				</AdminSettingField>
			</div>
		{/snippet}
	</Collapsible>
</AdminSettingSection>
