<script lang="ts">
	import AdminSettingRow from '../AdminSettingRow.svelte';
	import AdminSettingSection from '../AdminSettingSection.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		showResetConfirm = $bindable(),
		showResetUploadDirConfirm = $bindable(),
		showReindexConfirm = $bindable()
	}: {
		showResetConfirm: any;
		showResetUploadDirConfirm: any;
		showReindexConfirm: any;
	} = $props();
</script>

<AdminSettingSection title={$i18n.t('settings.admin.documents.sections.dangerZone.title')}>
	<div
		class="flex flex-col gap-3 rounded-xl border border-rose-200/70 bg-rose-50/30 p-3 dark:border-rose-500/20 dark:bg-rose-500/[0.04]"
	>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.resetUploadDirectory.label')}
			description={$i18n.t('settings.admin.documents.resetUploadDirectory.description')}
		>
			{#snippet children({ labelId })}
				<button
					id={`${labelId}-control`}
					class="shrink-0 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700 transition hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:bg-rose-500/20"
					type="button"
					onclick={() => {
						showResetUploadDirConfirm = true;
					}}
				>
					{$i18n.t('Reset')}
				</button>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.resetVectorStorageKnowledge.label')}
			description={$i18n.t('settings.admin.documents.resetVectorStorageKnowledge.description')}
		>
			{#snippet children({ labelId })}
				<button
					id={`${labelId}-control`}
					class="shrink-0 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700 transition hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:bg-rose-500/20"
					type="button"
					onclick={() => {
						showResetConfirm = true;
					}}
				>
					{$i18n.t('Reset')}
				</button>
			{/snippet}
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('settings.admin.documents.reindexKnowledgeAndMemoryVectors.label')}
			description={$i18n.t('settings.admin.documents.reindexKnowledgeAndMemoryVectors.description')}
		>
			{#snippet children({ labelId })}
				<button
					id={`${labelId}-control`}
					class="shrink-0 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs font-medium text-gray-700 transition hover:bg-gray-50 hover:text-gray-900 dark:border-white/[0.1] dark:bg-white/[0.05] dark:text-gray-200 dark:hover:bg-white/[0.1] dark:hover:text-white"
					type="button"
					onclick={() => {
						showReindexConfirm = true;
					}}
				>
					{$i18n.t('settings.admin.documents.reindex.label')}
				</button>
			{/snippet}
		</AdminSettingRow>
	</div>
</AdminSettingSection>
