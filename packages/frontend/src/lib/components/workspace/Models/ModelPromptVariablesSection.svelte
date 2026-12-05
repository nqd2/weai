<script lang="ts">
	import ModelSettingsLabel from './ModelSettingsLabel.svelte';
	import Textarea from '$lib/components/common/Textarea.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		loading,
		promotingVersion,
		showSystemPrompt = $bindable(),
		system = $bindable(),
		compareRevision,
		readOnly,
		historical,
		chatVariablesPreview
	}: {
		loading: any;
		promotingVersion: any;
		showSystemPrompt: any;
		system: any;
		compareRevision: any;
		readOnly: any;
		historical: any;
		chatVariablesPreview: any;
	} = $props();
</script>

<div class="space-y-2 px-1">
	<div
		class="flex items-center justify-between gap-2 text-xs font-normal text-gray-600 dark:text-gray-400"
	>
		<ModelSettingsLabel
			label={$i18n.t('System Prompt')}
			description={$i18n.t('Set instructions that guide how this model behaves throughout a chat.')}
		/>
		{#if !readOnly && !historical}
			<button
				type="button"
				class="shrink-0 rounded-md px-2 py-1 text-gray-500 hover:text-gray-900 disabled:opacity-50 dark:hover:text-gray-100"
				disabled={loading || promotingVersion}
				onclick={compareRevision}>{$i18n.t('Compare revision')}</button
			>
		{/if}
	</div>
	{#if showSystemPrompt || !system.trim()}
		<fieldset disabled={readOnly} class="min-w-0">
			<div>
				<Textarea
					ariaLabel={$i18n.t('System Prompt')}
					className="min-h-12 w-full resize-none overflow-y-hidden bg-transparent py-1 text-[0.8125rem] outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-700 font-normal text-gray-900 dark:text-gray-100"
					placeholder={$i18n.t(
						'Write your model system prompt content here\ne.g.) You are Mario from Super Mario Bros, acting as an assistant.'
					)}
					rows={2}
					minSize={48}
					bind:value={system}
				/>
			</div>
			{#if chatVariablesPreview.fields.length > 0 || chatVariablesPreview.userFields.length > 0 || chatVariablesPreview.warnings.length > 0}
				<div class="mt-2 border-t border-gray-100/60 pt-2 dark:border-gray-850/60">
					<div class="mb-1.5 flex items-center justify-between gap-2">
						<div class="text-xs font-normal text-gray-600 dark:text-gray-400">
							{$i18n.t('Detected Variables')}
						</div>
						{#if chatVariablesPreview.fields.length + chatVariablesPreview.userFields.length > 0}
							<div class="text-[0.6875rem] text-gray-400 dark:text-gray-600">
								{chatVariablesPreview.fields.length + chatVariablesPreview.userFields.length}
							</div>
						{/if}
					</div>
					{#if chatVariablesPreview.fields.length > 0}
						<div class="mb-1 text-[0.6875rem] font-normal text-gray-600 dark:text-gray-400">
							{$i18n.t('Chat Variables')}
						</div>
						<div class="flex flex-wrap gap-x-3 gap-y-1.5 text-xs">
							{#each chatVariablesPreview.fields as field}
								<div class="flex items-center gap-1 font-normal text-gray-900 dark:text-gray-100">
									<span class="font-medium">{field.key}</span>
									<span class="text-gray-400 dark:text-gray-600">{field.type}</span>
									{#if field.required}
										<span class="text-amber-600 dark:text-amber-400">required</span>
									{/if}
								</div>
							{/each}
						</div>
					{/if}
					{#if chatVariablesPreview.userFields.length > 0}
						<div class="mb-1 mt-2 text-[0.6875rem] font-normal text-gray-600 dark:text-gray-400">
							{$i18n.t('User Variables')}
						</div>
						<div class="flex flex-wrap gap-x-3 gap-y-1.5 text-xs">
							{#each chatVariablesPreview.userFields as field}
								<div class="flex items-center gap-1 font-normal text-gray-900 dark:text-gray-100">
									<span class="font-medium">{field.key}</span>
								</div>
							{/each}
						</div>
					{/if}
					{#if chatVariablesPreview.warnings.length > 0}
						<div class="mt-2 flex flex-col gap-1 text-xs text-amber-600 dark:text-amber-400">
							{#each chatVariablesPreview.warnings as warning}
								<div>{warning}</div>
							{/each}
						</div>
					{/if}
				</div>
			{/if}
		</fieldset>
	{:else}
		<button
			type="button"
			aria-label={$i18n.t('System Prompt')}
			aria-expanded={false}
			onclick={() => {
				showSystemPrompt = true;
			}}
			class="w-full cursor-text text-start line-clamp-5 whitespace-pre-wrap break-words text-[0.8125rem] font-normal text-gray-900 dark:text-gray-100"
		>
			{system}
		</button>
	{/if}
	{#if system.trim()}
		<button
			class="block text-xs text-gray-500 transition hover:text-gray-700 dark:hover:text-gray-300"
			type="button"
			aria-expanded={showSystemPrompt}
			onclick={() => {
				showSystemPrompt = !showSystemPrompt;
			}}
		>
			{showSystemPrompt ? $i18n.t('Show less') : $i18n.t('Show more')}
		</button>
	{/if}
</div>
