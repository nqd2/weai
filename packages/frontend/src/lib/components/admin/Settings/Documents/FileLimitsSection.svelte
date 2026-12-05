<script lang="ts">
	import AdminSettingField from '../AdminSettingField.svelte';
	import AdminSettingSection from '../AdminSettingSection.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		RAGConfig = $bindable(),
		inputClass
	}: {
		RAGConfig: any;
		inputClass: any;
	} = $props();
</script>

<AdminSettingSection title={$i18n.t('settings.admin.documents.sections.files.title')}>
	<AdminSettingField
		label={$i18n.t('settings.admin.documents.allowedFileExtensions.label')}
		description={$i18n.t('settings.admin.documents.allowedFileExtensions.description')}
		forId="allowed-file-extensions"
	>
		<input
			id="allowed-file-extensions"
			class={inputClass}
			type="text"
			placeholder={$i18n.t('e.g. pdf, docx, txt')}
			bind:value={RAGConfig.ALLOWED_FILE_EXTENSIONS}
			autocomplete="off"
		/>
	</AdminSettingField>
	<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.maxUploadSize.label')}
			description={$i18n.t('settings.admin.documents.maxUploadSize.description')}
			forId="max-upload-size"
		>
			<input
				id="max-upload-size"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for unlimited')}
				bind:value={RAGConfig.FILE_MAX_SIZE}
				autocomplete="off"
				min="0"
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.maxUploadCount.label')}
			description={$i18n.t('settings.admin.documents.maxUploadCount.description')}
			forId="max-upload-count"
		>
			<input
				id="max-upload-count"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for unlimited')}
				bind:value={RAGConfig.FILE_MAX_COUNT}
				autocomplete="off"
				min="0"
			/>
		</AdminSettingField>
	</div>
	<AdminSettingField
		label={$i18n.t('settings.admin.documents.knowledgeMaxUploadCount.label')}
		description={$i18n.t('settings.admin.documents.knowledgeMaxUploadCount.description')}
		forId="knowledge-max-upload-count"
	>
		<input
			id="knowledge-max-upload-count"
			class={inputClass}
			type="number"
			placeholder={$i18n.t('Leave empty for unlimited')}
			bind:value={RAGConfig.KNOWLEDGE_MAX_UPLOAD_COUNT}
			autocomplete="off"
			min="1"
			step="1"
		/>
	</AdminSettingField>
	<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.knowledgeMaxSize.label')}
			description={$i18n.t('settings.admin.documents.knowledgeMaxSize.description')}
			forId="knowledge-max-upload-file-size"
		>
			<input
				id="knowledge-max-upload-file-size"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for unlimited')}
				bind:value={RAGConfig.KNOWLEDGE_MAX_FILE_SIZE}
				autocomplete="off"
				min="1"
				step="1"
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.knowledgeMaxCount.label')}
			description={$i18n.t('settings.admin.documents.knowledgeMaxCount.description')}
			forId="knowledge-max-upload-file-count"
		>
			<input
				id="knowledge-max-upload-file-count"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for unlimited')}
				bind:value={RAGConfig.KNOWLEDGE_MAX_FILE_COUNT}
				autocomplete="off"
				min="1"
				step="1"
			/>
		</AdminSettingField>
	</div>
	<div class="grid grid-cols-1 gap-x-3 gap-y-2.5 sm:grid-cols-2">
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.imageCompressionWidth.label')}
			description={$i18n.t('settings.admin.documents.imageCompressionWidth.description')}
			forId="image-compression-width"
		>
			<input
				id="image-compression-width"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for no compression')}
				bind:value={RAGConfig.FILE_IMAGE_COMPRESSION_WIDTH}
				autocomplete="off"
				min="0"
			/>
		</AdminSettingField>
		<AdminSettingField
			label={$i18n.t('settings.admin.documents.imageCompressionHeight.label')}
			description={$i18n.t('settings.admin.documents.imageCompressionHeight.description')}
			forId="image-compression-height"
		>
			<input
				id="image-compression-height"
				class={inputClass}
				type="number"
				placeholder={$i18n.t('Leave empty for no compression')}
				bind:value={RAGConfig.FILE_IMAGE_COMPRESSION_HEIGHT}
				autocomplete="off"
				min="0"
			/>
		</AdminSettingField>
	</div>
</AdminSettingSection>
