<script lang="ts">
	import { config } from '$lib/stores';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Textarea from '$lib/components/common/Textarea.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import AdminSettingField from '../AdminSettingField.svelte';
	import AdminSettingRow from '../AdminSettingRow.svelte';
	import AdminSettingSection from '../AdminSettingSection.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		RAGConfig = $bindable(),
		inputClass,
		actionButtonClass,
		textareaClass
	}: {
		RAGConfig: any;
		inputClass: any;
		actionButtonClass: any;
		textareaClass: any;
	} = $props();
</script>

<AdminSettingSection title={$i18n.t('settings.admin.documents.sections.retrieval.title')}>
	{#if !RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.fullContextMode.label')}
			description={RAGConfig.RAG_FULL_CONTEXT
				? $i18n.t('settings.admin.documents.fullContextMode.description')
				: $i18n.t('Use segmented retrieval for focused context.')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.RAG_FULL_CONTEXT} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		{#if !RAGConfig.RAG_FULL_CONTEXT}
			<AdminSettingRow
				label={$i18n.t('settings.admin.documents.hybridSearch.label')}
				description={$i18n.t('settings.admin.documents.hybridSearch.description')}
			>
				{#snippet children({ labelId })}
					<Switch bind:state={RAGConfig.ENABLE_RAG_HYBRID_SEARCH} ariaLabelledbyId={labelId} />
				{/snippet}
			</AdminSettingRow>
			{#if RAGConfig.ENABLE_RAG_HYBRID_SEARCH === true}
				<AdminSettingRow
					label={$i18n.t('settings.admin.documents.enrichHybridSearchText.label')}
					description={$i18n.t('settings.admin.documents.enrichHybridSearchText.description')}
				>
					{#snippet children({ labelId })}
						<Switch
							bind:state={RAGConfig.ENABLE_RAG_HYBRID_SEARCH_ENRICHED_TEXTS}
							ariaLabelledbyId={labelId}
						/>
					{/snippet}
				</AdminSettingRow>
				<AdminSettingRow
					label={$i18n.t('settings.admin.documents.rerankingEngine.label')}
					description={$i18n.t('settings.admin.documents.rerankingEngine.description')}
				>
					{#snippet children({ labelId })}
						<SettingsSelect
							id={`${labelId}-control`}
							bind:value={RAGConfig.RAG_RERANKING_ENGINE}
							placeholder={$i18n.t('Select a reranking model engine')}
							onChange={(e) => {
								const engine = (e.target as HTMLSelectElement).value;
								if (engine === 'external') {
									RAGConfig.RAG_RERANKING_MODEL = '';
								} else if (engine === '') {
									RAGConfig.RAG_RERANKING_MODEL = 'BAAI/bge-reranker-v2-m3';
								}
							}}
						>
							<option value="" disabled={$config?.features?.slim === true}
								>{$i18n.t('Default (SentenceTransformers)')}</option
							>
							<option value="external">{$i18n.t('External')}</option>
						</SettingsSelect>
					{/snippet}
				</AdminSettingRow>
				{#if RAGConfig.RAG_RERANKING_ENGINE === 'external'}
					<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
						<AdminSettingField
							label={$i18n.t('settings.admin.documents.ragExternalRerankerUrl.label')}
							description={$i18n.t('settings.admin.documents.ragExternalRerankerUrl.description')}
							forId="external-reranker-url"
						>
							<input
								id="external-reranker-url"
								class={inputClass}
								placeholder={$i18n.t('settings.admin.documents.ragExternalRerankerUrl.label')}
								bind:value={RAGConfig.RAG_EXTERNAL_RERANKER_URL}
								required
							/>
						</AdminSettingField>
						<AdminSettingField
							label={$i18n.t('settings.admin.documents.ragExternalRerankerApiKey.label')}
							description={$i18n.t(
								'settings.admin.documents.ragExternalRerankerApiKey.description'
							)}
						>
							<SensitiveInput
								variant="settings"
								placeholder={$i18n.t('settings.admin.documents.ragExternalRerankerApiKey.label')}
								bind:value={RAGConfig.RAG_EXTERNAL_RERANKER_API_KEY}
								required={false}
							/>
						</AdminSettingField>
					</div>
				{/if}
				<AdminSettingField
					label={$i18n.t('settings.admin.documents.rerankingModel.label')}
					description={$i18n.t('settings.admin.documents.rerankingModel.description')}
					forId="reranking-model"
				>
					<input
						id="reranking-model"
						class={inputClass}
						placeholder={$i18n.t('Set reranking model (e.g. {{model}})', {
							model: 'BAAI/bge-reranker-v2-m3'
						})}
						bind:value={RAGConfig.RAG_RERANKING_MODEL}
					/>
				</AdminSettingField>
			{/if}
			<AdminSettingRow
				label={$i18n.t('settings.admin.documents.rerankingBatchSize.label')}
				description={$i18n.t('settings.admin.documents.rerankingBatchSize.description')}
			>
				{#snippet children({ labelId })}
					<input
						id={`${labelId}-control`}
						bind:value={RAGConfig.RAG_RERANKING_BATCH_SIZE}
						type="number"
						class="w-14 bg-transparent text-center text-xs outline-none"
						min="1"
						max="16000"
						step="1"
					/>
				{/snippet}
			</AdminSettingRow>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.topK.label')}
				description={$i18n.t('settings.admin.documents.topK.description')}
				forId="top-k"
			>
				<input
					id="top-k"
					class={inputClass}
					type="number"
					placeholder={$i18n.t('Enter Top K')}
					bind:value={RAGConfig.TOP_K}
					autocomplete="off"
					min="0"
				/>
			</AdminSettingField>
			{#if RAGConfig.ENABLE_RAG_HYBRID_SEARCH === true}
				<AdminSettingField
					label={$i18n.t('settings.admin.documents.topKReranker.label')}
					description={$i18n.t('settings.admin.documents.topKReranker.description')}
					forId="top-k-reranker"
				>
					<input
						id="top-k-reranker"
						class={inputClass}
						type="number"
						placeholder={$i18n.t('Enter Top K Reranker')}
						bind:value={RAGConfig.TOP_K_RERANKER}
						autocomplete="off"
						min="0"
					/>
				</AdminSettingField>
				<AdminSettingField
					label={$i18n.t('settings.admin.documents.relevanceThreshold.label')}
					description={$i18n.t('settings.admin.documents.relevanceThreshold.description')}
					forId="relevance-threshold"
				>
					<input
						id="relevance-threshold"
						class={inputClass}
						type="number"
						step="0.01"
						placeholder={$i18n.t('Enter Score')}
						bind:value={RAGConfig.RELEVANCE_THRESHOLD}
						autocomplete="off"
					/>
				</AdminSettingField>
				<AdminSettingRow
					label={$i18n.t('settings.admin.documents.bm25Weight.label')}
					description={$i18n.t('settings.admin.documents.bm25Weight.description')}
				>
					{#snippet children({ labelId })}
						<button
							id={`${labelId}-control`}
							class={actionButtonClass}
							type="button"
							onclick={() => {
								RAGConfig.HYBRID_BM25_WEIGHT =
									(RAGConfig?.HYBRID_BM25_WEIGHT ?? null) === null ? 0.5 : null;
							}}
						>
							{(RAGConfig?.HYBRID_BM25_WEIGHT ?? null) === null
								? $i18n.t('Default')
								: $i18n.t('Custom')}
						</button>
					{/snippet}
				</AdminSettingRow>
				{#if (RAGConfig?.HYBRID_BM25_WEIGHT ?? null) !== null}
					<div class="flex items-center gap-2">
						<div class="flex-1">
							<input
								id="steps-range"
								aria-label={$i18n.t('settings.admin.documents.bm25Weight.label')}
								type="range"
								min="0"
								max="1"
								step="0.05"
								bind:value={RAGConfig.HYBRID_BM25_WEIGHT}
								class="h-2 w-full cursor-pointer appearance-none rounded-lg dark:bg-gray-700"
							/>
							<div
								class="flex justify-between py-0.5 text-[0.6875rem] text-gray-400 dark:text-gray-600"
							>
								<div>{$i18n.t('semantic')}</div>
								<div>{$i18n.t('lexical')}</div>
							</div>
						</div>
						<input
							bind:value={RAGConfig.HYBRID_BM25_WEIGHT}
							aria-label={$i18n.t('settings.admin.documents.bm25Weight.label')}
							type="number"
							class="w-14 bg-transparent text-center text-xs outline-none"
							min="0"
							max="1"
							step="any"
						/>
					</div>
				{/if}
			{/if}
		{/if}
	{/if}
	<AdminSettingField
		label={$i18n.t('settings.admin.documents.ragTemplate.label')}
		description={$i18n.t('settings.admin.documents.ragTemplate.description')}
		forId="rag-template"
	>
		<Tooltip
			content={$i18n.t('Leave empty to use the default prompt, or enter a custom prompt')}
			placement="top-start"
			className="w-full"
		>
			<Textarea
				id="rag-template"
				className={textareaClass}
				bind:value={RAGConfig.RAG_TEMPLATE}
				placeholder={$i18n.t('Leave empty to use the default prompt, or enter a custom prompt')}
			/>
		</Tooltip>
		{#if RAGConfig.RAG_TEMPLATE && (RAGConfig.RAG_TEMPLATE.match(/\[context\]/g) || []).length + (RAGConfig.RAG_TEMPLATE.match(/\{\{CONTEXT\}\}/g) || []).length > 1}
			<div class="mt-1 text-[0.6875rem] text-gray-400 dark:text-gray-600">
				{$i18n.t(
					'This template contains multiple context placeholders ([context] or {{CONTEXT}}). Context will be injected at each occurrence.'
				)}
			</div>
		{/if}
	</AdminSettingField>
</AdminSettingSection>
