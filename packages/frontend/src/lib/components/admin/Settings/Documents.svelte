<script lang="ts">
	import { serializeDocumentsConfig } from './Documents/documentsConfigMapper';
	import ContentExtractionSection from './Documents/ContentExtractionSection.svelte';
	import EmbeddingSection from './Documents/EmbeddingSection.svelte';
	import RetrievalSection from './Documents/RetrievalSection.svelte';
	import FileLimitsSection from './Documents/FileLimitsSection.svelte';
	import DangerZoneSection from './Documents/DangerZoneSection.svelte';
	import { config } from '$lib/stores';
	import { toast } from 'svelte-sonner';
	import { onMount, getContext, createEventDispatcher } from 'svelte';
	const dispatch = createEventDispatcher<{ save: void }>();
	let { onSave }: { onSave?: () => void } = $props();
	import {
		resetVectorDB,
		getEmbeddingConfig,
		updateEmbeddingConfig,
		getRAGConfig,
		updateRAGConfig
	} from '$lib/apis/retrieval';
	import { reindexKnowledgeFiles, reindexKnowledgeMetadata } from '$lib/apis/knowledge/base';
	import { reindexMemoryVectors } from '$lib/apis/memories';
	import { deleteAllFiles } from '$lib/apis/files';
	import ResetUploadDirConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import ResetVectorDBConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import ReindexEmbeddingDataConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';

	import Switch from '$lib/components/common/Switch.svelte';

	import Spinner from '$lib/components/common/Spinner.svelte';

	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	const i18n: any = getContext('i18n');
	let updateEmbeddingModelLoading = $state(false);
	let updateRerankingModelLoading = false;
	let showResetConfirm = $state(false);
	let showResetUploadDirConfirm = $state(false);
	let showReindexConfirm = $state(false);
	let showEmbeddingAdvanced = $state(false);
	let showExternalDocumentLoaderHeadersHint = $state(false);
	let RAG_EMBEDDING_ENGINE = $state('');
	let RAG_EMBEDDING_MODEL = $state('');
	let RAG_EMBEDDING_QUERY_PREFIX = $state('');
	let RAG_EMBEDDING_CONTENT_PREFIX = $state('');
	let RAG_EMBEDDING_BATCH_SIZE = $state(1);
	let ENABLE_ASYNC_EMBEDDING = $state(true);
	let RAG_EMBEDDING_CONCURRENT_REQUESTS = $state(0);
	let rerankingModel = '';
	let OpenAIUrl = $state('');
	let OpenAIKey = $state('');
	let AzureOpenAIUrl = $state('');
	let AzureOpenAIKey = $state('');
	let AzureOpenAIVersion = $state('');
	let querySettings = {
		template: '',
		r: 0.0,
		k: 4,
		k_reranker: 4,
		hybrid: false
	};
	let RAGConfig: any = $state(null);
	const inputClass =
		'w-full h-7 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-700 dark:focus:border-blue-500';
	const actionButtonClass =
		'inline-flex h-7 shrink-0 items-center justify-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 hover:text-gray-900 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] dark:hover:text-white';
	const textareaClass =
		'w-full rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 py-1.5 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-700 dark:focus:border-blue-500';
	const embeddingModelUpdateHandler = async () => {
		if (RAG_EMBEDDING_ENGINE === '' && RAG_EMBEDDING_MODEL.split('/').length - 1 > 1) {
			toast.error(
				$i18n.t(
					'Model filesystem path detected. Model shortname is required for update, cannot continue.'
				)
			);
			return;
		}
		if (RAG_EMBEDDING_ENGINE === 'openai' && RAG_EMBEDDING_MODEL === '') {
			toast.error(
				$i18n.t(
					'Model filesystem path detected. Model shortname is required for update, cannot continue.'
				)
			);
			return;
		}
		if (
			RAG_EMBEDDING_ENGINE === 'azure_openai' &&
			(AzureOpenAIKey === '' || AzureOpenAIUrl === '' || AzureOpenAIVersion === '')
		) {
			toast.error($i18n.t('OpenAI URL/Key required.'));
			return;
		}
		console.debug('Update embedding model attempt:', {
			RAG_EMBEDDING_ENGINE,
			RAG_EMBEDDING_MODEL,
			RAG_EMBEDDING_BATCH_SIZE,
			ENABLE_ASYNC_EMBEDDING,
			RAG_EMBEDDING_CONCURRENT_REQUESTS
		});
		updateEmbeddingModelLoading = true;
		const payload: Parameters<typeof updateEmbeddingConfig>[1] = {
			RAG_EMBEDDING_ENGINE: RAG_EMBEDDING_ENGINE,
			RAG_EMBEDDING_MODEL: RAG_EMBEDDING_MODEL,
			RAG_EMBEDDING_QUERY_PREFIX,
			RAG_EMBEDDING_CONTENT_PREFIX,
			RAG_EMBEDDING_BATCH_SIZE: RAG_EMBEDDING_BATCH_SIZE,
			ENABLE_ASYNC_EMBEDDING: ENABLE_ASYNC_EMBEDDING,
			RAG_EMBEDDING_CONCURRENT_REQUESTS: RAG_EMBEDDING_CONCURRENT_REQUESTS
		};
		if (RAG_EMBEDDING_ENGINE === 'openai') {
			payload.openai_config = {
				key: OpenAIKey,
				url: OpenAIUrl
			};
		} else if (RAG_EMBEDDING_ENGINE === 'azure_openai') {
			payload.azure_openai_config = {
				key: AzureOpenAIKey,
				url: AzureOpenAIUrl,
				version: AzureOpenAIVersion
			};
		}
		const res = await updateEmbeddingConfig(localStorage.token, payload).catch(async (error) => {
			toast.error(`${error}`);
			await setEmbeddingConfig();
			return null;
		});
		updateEmbeddingModelLoading = false;
		if (res) {
			console.debug('embeddingModelUpdateHandler:', res);
		}
	};
	const submitHandler = async () => {
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'external' &&
			RAGConfig.EXTERNAL_DOCUMENT_LOADER_URL === ''
		) {
			toast.error($i18n.t('External Document Loader URL required.'));
			return;
		}
		if (RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS) {
			try {
				const headers = JSON.parse(RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS);
				if (headers === null || typeof headers !== 'object' || Array.isArray(headers)) {
					throw new Error('Headers must be a valid JSON object');
				}
				RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS = JSON.stringify(headers, null, 2);
			} catch (error) {
				toast.error($i18n.t('Headers must be a valid JSON object'));
				return;
			}
		}
		if (RAGConfig.CONTENT_EXTRACTION_ENGINE === 'tika' && RAGConfig.TIKA_SERVER_URL === '') {
			toast.error($i18n.t('Tika Server URL required.'));
			return;
		}
		if (RAGConfig.CONTENT_EXTRACTION_ENGINE === 'docling' && RAGConfig.DOCLING_SERVER_URL === '') {
			toast.error($i18n.t('Docling Server URL required.'));
			return;
		}
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'datalab_marker' &&
			RAGConfig.DATALAB_MARKER_ADDITIONAL_CONFIG &&
			RAGConfig.DATALAB_MARKER_ADDITIONAL_CONFIG.trim() !== ''
		) {
			try {
				JSON.parse(RAGConfig.DATALAB_MARKER_ADDITIONAL_CONFIG);
			} catch (e) {
				toast.error($i18n.t('Invalid JSON format in Additional Config'));
				return;
			}
		}
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'document_intelligence' &&
			RAGConfig.DOCUMENT_INTELLIGENCE_ENDPOINT === ''
		) {
			toast.error($i18n.t('Document Intelligence endpoint required.'));
			return;
		}
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'mistral_ocr' &&
			RAGConfig.MISTRAL_OCR_API_KEY === ''
		) {
			toast.error($i18n.t('Mistral OCR API Key required.'));
			return;
		}
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'paddleocr_vl' &&
			RAGConfig.PADDLEOCR_VL_BASE_URL === ''
		) {
			toast.error($i18n.t('PaddleOCR-vl API URL required.'));
			return;
		}
		if (
			RAGConfig.CONTENT_EXTRACTION_ENGINE === 'mineru' &&
			RAGConfig.MINERU_API_MODE === 'cloud' &&
			RAGConfig.MINERU_API_KEY === ''
		) {
			toast.error($i18n.t('MinerU API Key required for Cloud API mode.'));
			return;
		}
		if (!RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL) {
			await embeddingModelUpdateHandler();
		}
		if (RAGConfig.DOCLING_PARAMS) {
			try {
				JSON.parse(RAGConfig.DOCLING_PARAMS);
			} catch (e) {
				toast.error(
					$i18n.t('Invalid JSON format in {{NAME}}', {
						NAME: $i18n.t('Docling Parameters')
					})
				);
				return;
			}
		}
		if (RAGConfig.MINERU_PARAMS) {
			try {
				JSON.parse(RAGConfig.MINERU_PARAMS);
			} catch (e) {
				toast.error($i18n.t('Invalid JSON format in MinerU Parameters'));
				return;
			}
		}
		if (RAGConfig.MISTRAL_OCR_PARAMS) {
			try {
				JSON.parse(RAGConfig.MISTRAL_OCR_PARAMS);
			} catch {
				toast.error(
					$i18n.t('Invalid JSON format in {{NAME}}', {
						NAME: $i18n.t('Mistral OCR Parameters')
					})
				);
				return;
			}
		}
		const res = await updateRAGConfig(localStorage.token, serializeDocumentsConfig(RAGConfig));
		if (onSave) onSave();
		else dispatch('save');
	};
	const setEmbeddingConfig = async () => {
		const embeddingConfig = await getEmbeddingConfig(localStorage.token);
		if (embeddingConfig) {
			RAG_EMBEDDING_ENGINE = embeddingConfig.RAG_EMBEDDING_ENGINE;
			RAG_EMBEDDING_MODEL = embeddingConfig.RAG_EMBEDDING_MODEL;
			RAG_EMBEDDING_QUERY_PREFIX = embeddingConfig.RAG_EMBEDDING_QUERY_PREFIX ?? '';
			RAG_EMBEDDING_CONTENT_PREFIX = embeddingConfig.RAG_EMBEDDING_CONTENT_PREFIX ?? '';
			showEmbeddingAdvanced = Boolean(RAG_EMBEDDING_QUERY_PREFIX || RAG_EMBEDDING_CONTENT_PREFIX);
			RAG_EMBEDDING_BATCH_SIZE = embeddingConfig.RAG_EMBEDDING_BATCH_SIZE ?? 1;
			ENABLE_ASYNC_EMBEDDING = embeddingConfig.ENABLE_ASYNC_EMBEDDING ?? true;
			RAG_EMBEDDING_CONCURRENT_REQUESTS = embeddingConfig.RAG_EMBEDDING_CONCURRENT_REQUESTS ?? 0;
			OpenAIKey = embeddingConfig.openai_config.key ?? '';
			OpenAIUrl = embeddingConfig.openai_config.url ?? '';
			AzureOpenAIKey = embeddingConfig.azure_openai_config.key ?? '';
			AzureOpenAIUrl = embeddingConfig.azure_openai_config.url ?? '';
			AzureOpenAIVersion = embeddingConfig.azure_openai_config.version ?? '';
		}
	};
	onMount(async () => {
		await setEmbeddingConfig();
		const config = await getRAGConfig(localStorage.token);
		config.ALLOWED_FILE_EXTENSIONS = (config?.ALLOWED_FILE_EXTENSIONS ?? []).join(', ');
		config.DOCLING_PARAMS =
			typeof config.DOCLING_PARAMS === 'object'
				? JSON.stringify(config.DOCLING_PARAMS ?? {}, null, 2)
				: config.DOCLING_PARAMS;
		config.MINERU_PARAMS =
			typeof config.MINERU_PARAMS === 'object'
				? JSON.stringify(config.MINERU_PARAMS ?? {}, null, 2)
				: config.MINERU_PARAMS;
		config.MISTRAL_OCR_PARAMS =
			typeof config.MISTRAL_OCR_PARAMS === 'object'
				? JSON.stringify(config.MISTRAL_OCR_PARAMS ?? {}, null, 2)
				: config.MISTRAL_OCR_PARAMS;
		config.EXTERNAL_DOCUMENT_LOADER_HEADERS =
			typeof config.EXTERNAL_DOCUMENT_LOADER_HEADERS === 'object'
				? Object.keys(config.EXTERNAL_DOCUMENT_LOADER_HEADERS ?? {}).length > 0
					? JSON.stringify(config.EXTERNAL_DOCUMENT_LOADER_HEADERS, null, 2)
					: ''
				: config.EXTERNAL_DOCUMENT_LOADER_HEADERS;
		config.MINERU_FILE_EXTENSIONS = (config?.MINERU_FILE_EXTENSIONS ?? ['pdf']).join(', ');
		config.CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES =
			config?.CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES?.join(', ') ?? null;
		config.RAG_TOKENIZER_MODEL = config?.RAG_TOKENIZER_MODEL ?? '';
		RAGConfig = config;
	});
</script>

<ResetUploadDirConfirmDialog
	bind:show={showResetUploadDirConfirm}
	onConfirm={async () => {
		const res = await deleteAllFiles(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			toast.success($i18n.t('Success'));
		}
	}}
/>
<ResetVectorDBConfirmDialog
	bind:show={showResetConfirm}
	onConfirm={() => {
		const res = resetVectorDB(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			toast.success($i18n.t('Success'));
		}
	}}
/>
<ReindexEmbeddingDataConfirmDialog
	bind:show={showReindexConfirm}
	title={$i18n.t('Reindex Embedding Data')}
	message={$i18n.t(
		'Rebuild knowledge file, knowledge search, and memory vectors using the current embedding model.'
	)}
	onConfirm={async () => {
		const knowledgeRes = await reindexKnowledgeFiles(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (!knowledgeRes) {
			return;
		}
		const knowledgeMetadataRes = await reindexKnowledgeMetadata(localStorage.token).catch(
			(error) => {
				toast.error(`${error}`);
				return null;
			}
		);
		if (!knowledgeMetadataRes) {
			return;
		}
		const memoryRes = await reindexMemoryVectors(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (memoryRes) {
			toast.success($i18n.t('Success'));
		}
	}}
/>
<form
	class="flex h-full flex-col justify-between text-sm"
	onsubmit={(event) => {
		event.preventDefault();
		submitHandler();
	}}
>
	<h2 class="text-sm font-medium text-gray-900 dark:text-white mb-4">
		{$i18n.t('settings.admin.documents.title')}
	</h2>
	{#if $config?.features?.slim === true}
		<p class="mb-4 text-xs text-gray-500">
			{$i18n.t(
				'Slim requires external services for embeddings, vector storage, and document extraction. Basic text files can be read locally.'
			)}
		</p>
	{/if}
	{#if RAGConfig}
		<div class="flex-1 min-h-0 overflow-y-auto scrollbar-hover pr-1.5">
			<ContentExtractionSection
				bind:showExternalDocumentLoaderHeadersHint
				{RAG_EMBEDDING_ENGINE}
				bind:RAGConfig
				{inputClass}
				{textareaClass}
			/>
			{#if !RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL}
				<EmbeddingSection
					{updateEmbeddingModelLoading}
					bind:showEmbeddingAdvanced
					bind:RAG_EMBEDDING_ENGINE
					bind:RAG_EMBEDDING_MODEL
					bind:RAG_EMBEDDING_QUERY_PREFIX
					bind:RAG_EMBEDDING_CONTENT_PREFIX
					bind:RAG_EMBEDDING_BATCH_SIZE
					bind:ENABLE_ASYNC_EMBEDDING
					bind:RAG_EMBEDDING_CONCURRENT_REQUESTS
					bind:OpenAIUrl
					bind:OpenAIKey
					bind:AzureOpenAIUrl
					bind:AzureOpenAIKey
					bind:AzureOpenAIVersion
					{inputClass}
					{embeddingModelUpdateHandler}
				/>
			{/if}
			<RetrievalSection bind:RAGConfig {inputClass} {actionButtonClass} {textareaClass} />
			<FileLimitsSection bind:RAGConfig {inputClass} />
			<AdminSettingSection title={$i18n.t('settings.admin.documents.sections.integration.title')}>
				<AdminSettingRow
					label={$i18n.t('settings.admin.documents.googleDrive.label')}
					description={$i18n.t('settings.admin.documents.googleDrive.description')}
				>
					{#snippet children({ labelId })}
						<Switch
							bind:state={RAGConfig.ENABLE_GOOGLE_DRIVE_INTEGRATION}
							ariaLabelledbyId={labelId}
						/>
					{/snippet}
				</AdminSettingRow>
				{#if RAGConfig.ENABLE_GOOGLE_DRIVE_INTEGRATION}
					<div
						class="flex flex-wrap items-center gap-2 rounded-lg border border-gray-200/70 bg-gray-50/60 px-3 py-2 text-[11px] dark:border-white/[0.06] dark:bg-white/[0.02]"
					>
						<span
							class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-medium {$config
								?.google_drive?.client_id
								? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
								: 'bg-amber-500/10 text-amber-700 dark:text-amber-300'}"
						>
							<span
								class="size-1.5 rounded-full {$config?.google_drive?.client_id
									? 'bg-emerald-500'
									: 'bg-amber-500'}"
							></span>
							{$config?.google_drive?.client_id
								? $i18n.t('OAuth Client ID configured')
								: $i18n.t('OAuth Client ID missing')}
						</span>
						<span
							class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-medium {$config
								?.google_drive?.api_key
								? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
								: 'bg-amber-500/10 text-amber-700 dark:text-amber-300'}"
						>
							<span
								class="size-1.5 rounded-full {$config?.google_drive?.api_key
									? 'bg-emerald-500'
									: 'bg-amber-500'}"
							></span>
							{$config?.google_drive?.api_key
								? $i18n.t('Picker API key configured')
								: $i18n.t('Picker API key missing')}
						</span>
					</div>
				{/if}
			</AdminSettingSection>
			<DangerZoneSection
				bind:showResetConfirm
				bind:showResetUploadDirConfirm
				bind:showReindexConfirm
			/>
		</div>
		<div class="flex justify-end pt-6 text-sm font-normal">
			<button
				class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
				type="submit"
			>
				{$i18n.t('Save')}
			</button>
		</div>
	{:else}
		<div class="flex items-center justify-center h-full">
			<Spinner variant="brand" />
		</div>
	{/if}
</form>
