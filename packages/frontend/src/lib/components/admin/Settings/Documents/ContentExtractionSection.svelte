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
		showExternalDocumentLoaderHeadersHint = $bindable(),
		RAG_EMBEDDING_ENGINE,
		RAGConfig = $bindable(),
		inputClass,
		textareaClass
	}: {
		showExternalDocumentLoaderHeadersHint: any;
		RAG_EMBEDDING_ENGINE: any;
		RAGConfig: any;
		inputClass: any;
		textareaClass: any;
	} = $props();
</script>

<AdminSettingSection
	title={$i18n.t('settings.admin.documents.sections.contentExtraction.title')}
	first
>
	<AdminSettingRow
		label={$i18n.t('settings.admin.documents.contentExtractionEngine.label')}
		description={$i18n.t('settings.admin.documents.contentExtractionEngine.description')}
	>
		{#snippet children({ labelId })}
			<SettingsSelect id={`${labelId}-control`} bind:value={RAGConfig.CONTENT_EXTRACTION_ENGINE}>
				<option value=""
					>{$config?.features?.slim === true
						? $i18n.t('Basic text only')
						: $i18n.t('Default')}</option
				>
				<option value="external">{$i18n.t('External')}</option>
				<option value="tika">{$i18n.t('Tika')}</option>
				<option value="docling">{$i18n.t('Docling')}</option>
				<option value="datalab_marker">{$i18n.t('Datalab Marker API')}</option>
				<option value="document_intelligence">{$i18n.t('Document Intelligence')}</option>
				<option value="mistral_ocr">{$i18n.t('Mistral OCR')}</option>
				<option value="paddleocr_vl">{$i18n.t('PaddleOCR-vl')}</option>
				<option value="mineru">{$i18n.t('MinerU')}</option>
			</SettingsSelect>
		{/snippet}
	</AdminSettingRow>
	<AdminSettingField
		label={$i18n.t('settings.admin.documents.supportedMediaMimeTypes.label')}
		description={$i18n.t('settings.admin.documents.supportedMediaMimeTypes.description')}
		forId="supported-media-mime-types"
	>
		<input
			id="supported-media-mime-types"
			class={inputClass}
			placeholder={$i18n.t('image/*, video/*')}
			bind:value={RAGConfig.CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES}
		/>
	</AdminSettingField>
	{#if RAGConfig.CONTENT_EXTRACTION_ENGINE === '' && $config?.features?.slim !== true}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.pdfExtractImagesOcr.label')}
			description={$i18n.t('settings.admin.documents.pdfExtractImagesOcr.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.PDF_EXTRACT_IMAGES} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.pdfLoaderMode.label')}
			description={$i18n.t('settings.admin.documents.pdfLoaderMode.description')}
		>
			{#snippet children({ labelId })}
				<SettingsSelect id={`${labelId}-control`} bind:value={RAGConfig.PDF_LOADER_MODE}>
					<option value="page">{$i18n.t('Page')}</option>
					<option value="single">{$i18n.t('Single')}</option>
				</SettingsSelect>
			{/snippet}
		</AdminSettingRow>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'datalab_marker'}
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.datalabMarkerApiBaseUrl.label')}
			description={$i18n.t('settings.admin.documents.datalabMarkerApiBaseUrl.description')}
			forId="datalab-marker-api-base-url"
		>
			<input
				id="datalab-marker-api-base-url"
				class={inputClass}
				placeholder={$i18n.t('Enter Datalab Marker API Base URL')}
				bind:value={RAGConfig.DATALAB_MARKER_API_BASE_URL}
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.datalabMarkerApiKey.label')}
			description={$i18n.t('settings.admin.documents.datalabMarkerApiKey.description')}
		>
			<SensitiveInput
				variant="settings"
				placeholder={$i18n.t('Enter Datalab Marker API Key')}
				required={false}
				bind:value={RAGConfig.DATALAB_MARKER_API_KEY}
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.additionalConfig.label')}
			description={$i18n.t('settings.admin.documents.additionalConfig.description')}
			forId="datalab-marker-additional-config"
		>
			<Tooltip
				content={$i18n.t(
					'Additional configuration options for marker. This should be a JSON string with key-value pairs. For example, \'{"key": "value"}\'. Supported keys include: disable_links, keep_pageheader_in_output, keep_pagefooter_in_output, filter_blank_pages, drop_repeated_text, layout_coverage_threshold, merge_threshold, height_tolerance, gap_threshold, image_threshold, min_line_length, level_count, default_level'
				)}
				placement="top-start"
				className="w-full"
			>
				<Textarea
					id="datalab-marker-additional-config"
					className={textareaClass}
					bind:value={RAGConfig.DATALAB_MARKER_ADDITIONAL_CONFIG}
					placeholder={$i18n.t('Enter JSON config (e.g., {"disable_links": true})')}
				/>
			</Tooltip>
		</AdminSettingField>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.useLlm.label')}
			description={$i18n.t('settings.admin.documents.useLlm.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.DATALAB_MARKER_USE_LLM} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.skipCache.label')}
			description={$i18n.t('settings.admin.documents.skipCache.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.DATALAB_MARKER_SKIP_CACHE} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.forceOcr.label')}
			description={$i18n.t('settings.admin.documents.forceOcr.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.DATALAB_MARKER_FORCE_OCR} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.paginate.label')}
			description={$i18n.t('settings.admin.documents.paginate.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.DATALAB_MARKER_PAGINATE} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.stripExistingOcr.label')}
			description={$i18n.t('settings.admin.documents.stripExistingOcr.description')}
		>
			{#snippet children({ labelId })}
				<Switch
					bind:state={RAGConfig.DATALAB_MARKER_STRIP_EXISTING_OCR}
					ariaLabelledbyId={labelId}
				/>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.disableImageExtraction.label')}
			description={$i18n.t('settings.admin.documents.disableImageExtraction.description')}
		>
			{#snippet children({ labelId })}
				<Switch
					bind:state={RAGConfig.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION}
					ariaLabelledbyId={labelId}
				/>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.formatLines.label')}
			description={$i18n.t('settings.admin.documents.formatLines.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.DATALAB_MARKER_FORMAT_LINES} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.outputFormat.label')}
			description={$i18n.t('settings.admin.documents.outputFormat.description')}
		>
			{#snippet children({ labelId })}
				<SettingsSelect
					id={`${labelId}-control`}
					bind:value={RAGConfig.DATALAB_MARKER_OUTPUT_FORMAT}
				>
					<option value="markdown">{$i18n.t('Markdown')}</option>
					<option value="json">{$i18n.t('JSON')}</option>
					<option value="html">{$i18n.t('HTML')}</option>
				</SettingsSelect>
			{/snippet}
		</AdminSettingRow>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'external'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.documentLoaderUrl.label')}
				description={$i18n.t('settings.admin.documents.documentLoaderUrl.description')}
				forId="external-document-loader-url"
			>
				<input
					id="external-document-loader-url"
					class={inputClass}
					placeholder={$i18n.t('Enter External Document Loader URL')}
					bind:value={RAGConfig.EXTERNAL_DOCUMENT_LOADER_URL}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.externalDocumentLoaderApiKey.label')}
				description={$i18n.t('settings.admin.documents.externalDocumentLoaderApiKey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('Enter External Document Loader API Key')}
					required={false}
					bind:value={RAGConfig.EXTERNAL_DOCUMENT_LOADER_API_KEY}
				/>
			</AdminSettingField>
		</div>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.headers.label')}
			description={$i18n.t('settings.admin.documents.headers.description')}
			forId="external-document-loader-headers"
		>
			<Tooltip
				content={$i18n.t(
					'Enter additional headers in JSON format (e.g. {"X-Custom-Header": "value"}'
				)}
			>
				<Textarea
					id="external-document-loader-headers"
					className={textareaClass}
					bind:value={RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS}
					placeholder={$i18n.t('Enter additional headers in JSON format')}
					required={false}
				/>
			</Tooltip>
			<button
				type="button"
				class="mt-1 text-[0.6875rem] text-gray-400 transition-colors hover:text-gray-700 dark:text-gray-600 dark:hover:text-gray-300"
				onclick={() =>
					(showExternalDocumentLoaderHeadersHint = !showExternalDocumentLoaderHeadersHint)}
			>
				{$i18n.t('settings.admin.documents.headerVariables.label')}
			</button>
			{#if showExternalDocumentLoaderHeadersHint}
				<div class="mt-1 text-[0.6875rem] leading-5 text-gray-500 dark:text-gray-400">
					<div>
						{$i18n.t('No additional headers are sent unless configured.')}
					</div>
					<div>
						{$i18n.t('Example')}:
						<code class="text-gray-700 dark:text-gray-300"
							>{'{"X-WeAI-File-Id": "{{FILE_ID}}"}'}</code
						>
					</div>
					<div>
						{$i18n.t('Available variables')}:
						<code class="text-gray-700 dark:text-gray-300">{'{{FILE_ID}}'}</code>,
						<code class="text-gray-700 dark:text-gray-300">{'{{FILE_NAME}}'}</code>,
						<code class="text-gray-700 dark:text-gray-300">{'{{FILE_CONTENT_TYPE}}'}</code>
					</div>
				</div>
			{/if}
		</AdminSettingField>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'tika'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.tikaServerUrl.label')}
				description={$i18n.t('settings.admin.documents.tikaServerUrl.description')}
				forId="tika-server-url"
			>
				<input
					id="tika-server-url"
					class={inputClass}
					placeholder={$i18n.t('Enter Tika Server URL')}
					bind:value={RAGConfig.TIKA_SERVER_URL}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.tikaServerVersion.label')}
				description={$i18n.t('settings.admin.documents.tikaServerVersion.description')}
				forId="tika-server-version"
			>
				<SettingsSelect id="tika-server-version" bind:value={RAGConfig.TIKA_SERVER_VERSION}>
					<option value="3">{$i18n.t('Tika 3.x')}</option>
					<option value="4">{$i18n.t('Tika 4.x')}</option>
				</SettingsSelect>
			</AdminSettingField>
		</div>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'docling'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.doclingServerUrl.label')}
				description={$i18n.t('settings.admin.documents.doclingServerUrl.description')}
				forId="docling-server-url"
			>
				<input
					id="docling-server-url"
					class={inputClass}
					placeholder={$i18n.t('Enter Docling Server URL')}
					bind:value={RAGConfig.DOCLING_SERVER_URL}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.doclingApiKey.label')}
				description={$i18n.t('settings.admin.documents.doclingApiKey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('Enter Docling API Key')}
					bind:value={RAGConfig.DOCLING_API_KEY}
					required={false}
				/>
			</AdminSettingField>
		</div>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.doclingParams.label')}
			description={$i18n.t('settings.admin.documents.doclingParams.description')}
			forId="docling-params"
		>
			<Textarea
				id="docling-params"
				className={textareaClass}
				bind:value={RAGConfig.DOCLING_PARAMS}
				placeholder={$i18n.t('Enter additional parameters in JSON format')}
				minSize={100}
			/>
		</AdminSettingField>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'document_intelligence'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.endpoint.label')}
				description={$i18n.t('settings.admin.documents.endpoint.description')}
				forId="document-intelligence-endpoint"
			>
				<input
					id="document-intelligence-endpoint"
					class={inputClass}
					placeholder={$i18n.t('Enter Document Intelligence Endpoint')}
					bind:value={RAGConfig.DOCUMENT_INTELLIGENCE_ENDPOINT}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.documentIntelligenceKey.label')}
				description={$i18n.t('settings.admin.documents.documentIntelligenceKey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('Enter Document Intelligence Key')}
					bind:value={RAGConfig.DOCUMENT_INTELLIGENCE_KEY}
					required={false}
				/>
			</AdminSettingField>
		</div>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.documentIntelligenceModel.label')}
			description={$i18n.t('settings.admin.documents.documentIntelligenceModel.description')}
			forId="document-intelligence-model"
		>
			<input
				id="document-intelligence-model"
				class={inputClass}
				placeholder={$i18n.t('Enter Document Intelligence Model')}
				bind:value={RAGConfig.DOCUMENT_INTELLIGENCE_MODEL}
			/>
		</AdminSettingField>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'mistral_ocr'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.mistralOcrApiBaseUrl.label')}
				description={$i18n.t('settings.admin.documents.mistralOcrApiBaseUrl.description')}
				forId="mistral-ocr-api-base-url"
			>
				<input
					id="mistral-ocr-api-base-url"
					class={inputClass}
					placeholder={$i18n.t('Enter Mistral API Base URL')}
					bind:value={RAGConfig.MISTRAL_OCR_API_BASE_URL}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.mistralOcrApiKey.label')}
				description={$i18n.t('settings.admin.documents.mistralOcrApiKey.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('Enter Mistral API Key')}
					bind:value={RAGConfig.MISTRAL_OCR_API_KEY}
				/>
			</AdminSettingField>
		</div>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.useBase64.label')}
			description={$i18n.t('settings.admin.documents.useBase64.description')}
		>
			{#snippet children({ labelId })}
				<Switch bind:state={RAGConfig.MISTRAL_OCR_USE_BASE64} ariaLabelledbyId={labelId} />
			{/snippet}
		</AdminSettingRow>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.mistralOcrParams.label')}
			description={$i18n.t('settings.admin.documents.mistralOcrParams.description')}
			forId="mistral-ocr-params"
		>
			<Textarea
				id="mistral-ocr-params"
				className={textareaClass}
				bind:value={RAGConfig.MISTRAL_OCR_PARAMS}
				placeholder={$i18n.t('Enter additional parameters in JSON format')}
				minSize={100}
			/>
		</AdminSettingField>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'paddleocr_vl'}
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.paddleocrVlBaseUrl.label')}
				description={$i18n.t('settings.admin.documents.paddleocrVlBaseUrl.description')}
				forId="paddleocr-vl-base-url"
			>
				<input
					id="paddleocr-vl-base-url"
					class={inputClass}
					placeholder={$i18n.t('Enter PaddleOCR-vl API Base URL')}
					bind:value={RAGConfig.PADDLEOCR_VL_BASE_URL}
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.apiToken.label')}
				description={$i18n.t('settings.admin.documents.apiToken.description')}
			>
				<SensitiveInput
					variant="settings"
					placeholder={$i18n.t('Enter PaddleOCR-vl API Token')}
					bind:value={RAGConfig.PADDLEOCR_VL_TOKEN}
					required={false}
				/>
			</AdminSettingField>
		</div>
	{:else if RAGConfig.CONTENT_EXTRACTION_ENGINE === 'mineru'}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.apiMode.label')}
			description={$i18n.t('settings.admin.documents.apiMode.description')}
		>
			{#snippet children({ labelId })}
				<SettingsSelect
					id={`${labelId}-control`}
					bind:value={RAGConfig.MINERU_API_MODE}
					onChange={() => {
						const cloudUrl = 'https://mineru.net/api/v4';
						const localUrl = 'http://localhost:8000';
						if (RAGConfig.MINERU_API_MODE === 'cloud') {
							if (!RAGConfig.MINERU_API_URL || RAGConfig.MINERU_API_URL === localUrl) {
								RAGConfig.MINERU_API_URL = cloudUrl;
							}
						} else {
							if (!RAGConfig.MINERU_API_URL || RAGConfig.MINERU_API_URL === cloudUrl) {
								RAGConfig.MINERU_API_URL = localUrl;
							}
						}
					}}
				>
					<option value="local">{$i18n.t('local')}</option>
					<option value="cloud">{$i18n.t('cloud')}</option>
				</SettingsSelect>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.apiUrl.label')}
			description={$i18n.t('settings.admin.documents.apiUrl.description')}
			forId="mineru-api-url"
		>
			<input
				id="mineru-api-url"
				class={inputClass}
				placeholder={RAGConfig.MINERU_API_MODE === 'cloud'
					? $i18n.t('https://mineru.net/api/v4')
					: $i18n.t('http://localhost:8000')}
				bind:value={RAGConfig.MINERU_API_URL}
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.mineruApiKey.label')}
			description={$i18n.t('settings.admin.documents.mineruApiKey.description')}
		>
			<SensitiveInput
				variant="settings"
				placeholder={$i18n.t('Enter MinerU API Key')}
				required={false}
				bind:value={RAGConfig.MINERU_API_KEY}
			/>
		</AdminSettingField>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.apiTimeout.label')}
			description={$i18n.t('settings.admin.documents.apiTimeout.description')}
		>
			{#snippet children({ labelId })}
				<input
					id={`${labelId}-control`}
					class="w-16 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
					type="number"
					min="1"
					bind:value={RAGConfig.MINERU_API_TIMEOUT}
					placeholder="60"
				/>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.mineruParams.label')}
			description={$i18n.t('settings.admin.documents.mineruParams.description')}
			forId="mineru-params"
		>
			<Textarea
				id="mineru-params"
				className={textareaClass}
				bind:value={RAGConfig.MINERU_PARAMS}
				placeholder={`{\n  "enable_ocr": false,\n  "enable_formula": true,\n  "enable_table": true,\n  "language": "en",\n  "model_version": "pipeline",\n  "page_ranges": ""\n}`}
				minSize={100}
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.fileExtensions.label')}
			description={$i18n.t('settings.admin.documents.fileExtensions.description')}
			forId="mineru-file-extensions"
		>
			<input
				id="mineru-file-extensions"
				class={inputClass}
				placeholder={$i18n.t('pdf, docx, pptx, xlsx')}
				bind:value={RAGConfig.MINERU_FILE_EXTENSIONS}
			/>
		</AdminSettingField>
	{/if}
	<AdminSettingRow
		label={$i18n.t('settings.admin.documents.bypassEmbeddingAndRetrieval.label')}
		description={RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL
			? $i18n.t('settings.admin.documents.bypassEmbeddingAndRetrieval.description')
			: $i18n.t('Use segmented retrieval for focused and relevant context.')}
	>
		{#snippet children({ labelId })}
			<Switch bind:state={RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL} ariaLabelledbyId={labelId} />
		{/snippet}
	</AdminSettingRow>
	{#if !RAGConfig.BYPASS_EMBEDDING_AND_RETRIEVAL}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.textSplitter.label')}
			description={$i18n.t('settings.admin.documents.textSplitter.description')}
		>
			{#snippet children({ labelId })}
				<SettingsSelect id={`${labelId}-control`} bind:value={RAGConfig.TEXT_SPLITTER}>
					<option value="">{$i18n.t('Default')} ({$i18n.t('Character')})</option>
					<option value="token">{$i18n.t('Token')} ({$i18n.t('Tiktoken')})</option>
					<option value="token_transformers" disabled={$config?.features?.slim === true}>
						{$i18n.t('Token')} ({$i18n.t('Transformers')})
					</option>
				</SettingsSelect>
			{/snippet}
		</AdminSettingRow>
		{#if RAGConfig.TEXT_SPLITTER === 'token_transformers'}
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.tokenizerModel.label')}
				description={$i18n.t('settings.admin.documents.tokenizerModel.description')}
				forId="tokenizer-model"
			>
				<input
					id="tokenizer-model"
					class={inputClass}
					placeholder={$i18n.t('Enter Tokenizer Model')}
					bind:value={RAGConfig.RAG_TOKENIZER_MODEL}
					autocomplete="off"
					required={RAG_EMBEDDING_ENGINE !== ''}
				/>
			</AdminSettingField>
		{/if}
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.markdownHeaderTextSplitter.label')}
			description={$i18n.t('settings.admin.documents.markdownHeaderTextSplitter.description')}
		>
			{#snippet children({ labelId })}
				<Switch
					bind:state={RAGConfig.ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER}
					ariaLabelledbyId={labelId}
				/>
			{/snippet}
		</AdminSettingRow>
		<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.chunkSize.label')}
				description={$i18n.t('settings.admin.documents.chunkSize.description')}
				forId="chunk-size"
			>
				<input
					id="chunk-size"
					class={inputClass}
					type="number"
					placeholder={$i18n.t('Enter Chunk Size')}
					bind:value={RAGConfig.CHUNK_SIZE}
					autocomplete="off"
					min="0"
				/>
			</AdminSettingField>
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.chunkOverlap.label')}
				description={$i18n.t('settings.admin.documents.chunkOverlap.description')}
				forId="chunk-overlap"
			>
				<input
					id="chunk-overlap"
					class={inputClass}
					type="number"
					placeholder={$i18n.t('Enter Chunk Overlap')}
					bind:value={RAGConfig.CHUNK_OVERLAP}
					autocomplete="off"
					min="0"
				/>
			</AdminSettingField>
		</div>
		{#if RAGConfig.ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER}
			<AdminSettingField
				label={$i18n.t('settings.admin.documents.chunkMinSizeTarget.label')}
				description={$i18n.t('settings.admin.documents.chunkMinSizeTarget.description')}
				forId="chunk-min-size-target"
			>
				<input
					id="chunk-min-size-target"
					class={inputClass}
					type="number"
					placeholder={$i18n.t('Enter Chunk Min Size Target')}
					bind:value={RAGConfig.CHUNK_MIN_SIZE_TARGET}
					autocomplete="off"
					min="0"
				/>
			</AdminSettingField>
		{/if}
	{/if}
</AdminSettingSection>
