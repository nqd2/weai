<script lang="ts">
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		knowledge,
		externalTestQuery = $bindable(),
		externalTestResult,
		externalTestHandler
	}: {
		knowledge: any;
		externalTestQuery: any;
		externalTestResult: any;
		externalTestHandler: any;
	} = $props();
</script>

<div class="h-full overflow-auto rounded-2xl border border-gray-100/80 dark:border-white/[0.04]">
	<div class="p-5 flex flex-col gap-4">
		<div class="flex flex-wrap gap-2 text-xs">
			<div class="px-2 py-1 rounded-lg bg-gray-50 dark:bg-gray-850">
				{$i18n.t('Connected')}
			</div>
			<div class="px-2 py-1 rounded-lg bg-gray-50 dark:bg-gray-850">
				{$i18n.t('Read Only')}
			</div>
			<div class="px-2 py-1 rounded-lg bg-gray-50 dark:bg-gray-850">
				{knowledge?.meta?.external?.provider ?? $i18n.t('Provider')}
			</div>
			<div class="px-2 py-1 rounded-lg bg-gray-50 dark:bg-gray-850">
				{$i18n.t('Service Account')}
			</div>
		</div>
		<div class="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
			<div>
				<div class="text-xs text-gray-500 mb-1">{$i18n.t('Mapped Source')}</div>
				<div class="rounded-xl bg-gray-50 dark:bg-gray-850 px-3 py-2">
					{knowledge?.meta?.external?.source?.name ?? $i18n.t('Not configured')}
				</div>
			</div>
			<div>
				<div class="text-xs text-gray-500 mb-1">{$i18n.t('Auth Mode')}</div>
				<div class="rounded-xl bg-gray-50 dark:bg-gray-850 px-3 py-2">
					{$i18n.t('Admin-managed service account')}
				</div>
			</div>
		</div>
		<div class="text-xs text-gray-500">
			{$i18n.t(
				'This knowledge base retrieves from a connected source. WeAI can query it, but cannot upload, sync, edit, delete, reset, or reindex its source data.'
			)}
		</div>
		<div class="flex flex-col gap-2">
			<div class="text-xs">{$i18n.t('Test Query')}</div>
			<div class="flex gap-2">
				<input
					aria-label={$i18n.t('Test Query')}
					class="w-full text-xs rounded-xl bg-gray-50 dark:bg-gray-850 px-3 py-2 outline-hidden"
					bind:value={externalTestQuery}
					placeholder={$i18n.t('Ask this knowledge source a test question')}
				/>
				<button
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
					onclick={externalTestHandler}
				>
					{$i18n.t('Test')}
				</button>
			</div>
		</div>
		{#if externalTestResult}
			<div class="rounded-xl bg-gray-50 dark:bg-gray-850 p-3 text-xs">
				<div class="mb-2">{$i18n.t('Preview')}</div>
				{#each externalTestResult.documents ?? [] as document, idx}
					<div class="border-t border-gray-100 dark:border-gray-800 py-2">
						<div class="line-clamp-4">{document}</div>
						<div class="text-gray-500 mt-1">
							{externalTestResult.metadatas?.[idx]?.source ?? ''}
						</div>
					</div>
				{/each}
			</div>
		{/if}
	</div>
</div>
