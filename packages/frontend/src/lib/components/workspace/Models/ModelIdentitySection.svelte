<script lang="ts">
	import ModelSettingsLabel from './ModelSettingsLabel.svelte';
	import { models, settings } from '$lib/stores';
	import { WEAI_BASE_URL } from '$lib/constants';
	import ModelSelector from '$lib/components/chat/ModelSelector/Selector.svelte';
	import Tags from '$lib/components/common/Tags.svelte';
	import Textarea from '$lib/components/common/Textarea.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Photo from '$lib/components/icons/Photo.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		loading,
		backgroundFile = $bindable(),
		backgroundInput,
		backgroundPreview,
		clearBackgroundPreview,
		filesInputElement,
		id = $bindable(),
		name = $bindable(),
		editingLocale,
		enableDescription = $bindable(),
		info = $bindable(),
		readOnly,
		edit,
		preset,
		suggestionTags,
		setLocalizedField,
		clearLocalizedField,
		getBaseModelItems,
		editingLocaleLabel,
		localizedField,
		includeHidden
	}: {
		loading: any;
		backgroundFile: any;
		backgroundInput: any;
		backgroundPreview: string | null;
		clearBackgroundPreview: any;
		filesInputElement: any;
		id: any;
		name: any;
		editingLocale: any;
		enableDescription: any;
		info: any;
		readOnly: any;
		edit: any;
		preset: any;
		suggestionTags: any;
		setLocalizedField: any;
		clearLocalizedField: any;
		getBaseModelItems: any;
		editingLocaleLabel: any;
		localizedField: any;
		includeHidden: any;
	} = $props();
</script>

<fieldset disabled={readOnly} class="flex min-w-0 w-full flex-col gap-3">
	<div class="group/header flex min-w-0 flex-col gap-3">
		<div
			class="relative mt-2 w-full transition-[height] duration-200 motion-reduce:transition-none {backgroundPreview ||
			info.meta.background_image_url
				? 'h-36 sm:h-48'
				: 'h-20'}"
		>
			{#if backgroundPreview || info.meta.background_image_url}
				<img
					src={backgroundPreview ?? info.meta.background_image_url}
					alt={$i18n.t('Background image preview')}
					class="[mask-image:linear-gradient(to_bottom,black_15%,rgba(0,0,0,0.65)_40%,transparent_85%)] absolute inset-0 h-full w-full rounded-xl object-cover"
				/>
			{:else}
				<div
					aria-hidden="true"
					class="[mask-image:linear-gradient(to_bottom,black_15%,rgba(0,0,0,0.65)_40%,transparent_85%)] absolute inset-0 h-full w-full rounded-xl bg-gray-100 dark:bg-gray-850"
				></div>
			{/if}
		</div>
		<div class="flex w-full min-w-0 items-center gap-3 py-0.5">
			<div
				class="relative flex min-w-0 flex-1 items-center gap-3.5 px-3 md:px-5 pb-1 {backgroundPreview ||
				info.meta.background_image_url
					? '-mt-14 sm:-mt-16'
					: '-mt-9'}"
			>
				<div class="group relative size-12 shrink-0">
					<button
						class="group relative flex size-full items-center overflow-hidden rounded-xl {info.meta
							.profile_image_url !== `${WEAI_BASE_URL}/static/favicon.png`
							? 'bg-transparent'
							: 'bg-gray-50 dark:bg-gray-850'} ring-1 ring-gray-200/70 transition hover:ring-gray-300 dark:ring-white/10 dark:hover:ring-white/20"
						type="button"
						aria-label={$i18n.t('Upload profile image')}
						onclick={() => {
							filesInputElement.click();
						}}
					>
						{#if info.meta.profile_image_url}
							<img
								src={info.meta.profile_image_url}
								alt={$i18n.t('model profile')}
								class="size-full object-cover"
							/>
						{:else}
							<img
								src="{WEAI_BASE_URL}/static/favicon.png"
								alt={$i18n.t('model profile')}
								class="size-full object-cover"
							/>
						{/if}
						<div
							class="absolute bottom-0 right-0 z-10 opacity-0 transition group-hover:opacity-100 group-focus-within:opacity-100"
						>
							<div class="m-1">
								<div
									class="rounded-full bg-gray-900 p-1 text-white shadow-sm transition dark:bg-white dark:text-black"
								>
									<svg
										xmlns="http://www.w3.org/2000/svg"
										viewBox="0 0 16 16"
										fill="currentColor"
										class="size-3"
									>
										<path
											fill-rule="evenodd"
											d="M2 4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V4Zm10.5 5.707a.5.5 0 0 0-.146-.353l-1-1a.5.5 0 0 0-.708 0L9.354 9.646a.5.5 0 0 1-.708 0L6.354 7.354a.5.5 0 0 0-.708 0l-2 2a.5.5 0 0 0-.146.353V12a.5.5 0 0 0 .5.5h8a.5.5 0 0 0 .5-.5V9.707ZM12 5a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z"
											clip-rule="evenodd"
										/>
									</svg>
								</div>
							</div>
						</div>
						<div
							class="absolute inset-0 bg-white opacity-0 transition group-hover:opacity-20 dark:bg-black"
						></div>
					</button>
					{#if info.meta.profile_image_url && info.meta.profile_image_url !== `${WEAI_BASE_URL}/static/favicon.png`}
						<button
							class="absolute left-1/2 top-full mt-1 -translate-x-1/2 text-[0.5rem] leading-none text-gray-400 opacity-0 transition group-hover:opacity-60 hover:text-gray-500 hover:opacity-100 group-focus-within:opacity-60 dark:text-gray-600 dark:hover:text-gray-400"
							onclick={() => {
								info.meta.profile_image_url = `${WEAI_BASE_URL}/static/favicon.png`;
							}}
							type="button"
						>
							{$i18n.t('Reset')}</button
						>
					{/if}
				</div>
				<div class="min-w-0 w-full flex-1">
					<div class="flex min-w-0 items-center gap-2">
						{#if editingLocale}
							<input
								class="min-w-0 flex-1 {($settings?.highContrastMode ?? false)
									? 'min-h-6'
									: ''} bg-transparent text-base leading-tight text-gray-900 outline-hidden placeholder:text-gray-300 dark:text-white dark:placeholder:text-gray-700 md:text-lg"
								placeholder={name || $i18n.t('Model Name')}
								aria-label={$i18n.t('Model Name')}
								value={localizedField('name')}
								oninput={(e) =>
									setLocalizedField('name', (e.currentTarget as HTMLInputElement).value)}
							/>
						{:else}
							<input
								class="min-w-0 flex-1 {($settings?.highContrastMode ?? false)
									? 'min-h-6'
									: ''} bg-transparent text-base leading-tight text-gray-900 outline-hidden placeholder:text-gray-300 dark:text-white dark:placeholder:text-gray-700 md:text-lg"
								placeholder={$i18n.t('Model Name')}
								aria-label={$i18n.t('Model Name')}
								bind:value={name}
								required
							/>
						{/if}
						{#if !readOnly}
							<div
								class="[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/header:opacity-100 [@media(hover:hover)]:group-focus-within/header:opacity-100 absolute bottom-full right-3 mb-1 md:static md:mb-0 flex shrink-0 items-center gap-1 text-xs"
							>
								{#if loading}<Spinner />{/if}
								<!-- Previous labels retained for i18n extraction: {$i18n.t('Background Image')} -->
								{#if backgroundPreview || info.meta.background_image_url}
									<button
										type="button"
										class="rounded-md px-1 py-1 text-xs font-normal text-gray-500 transition hover:text-gray-700 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-300"
										disabled={loading}
										title={$i18n.t('PNG, JPEG, WebP, or GIF. Up to 5 MiB and 25 megapixels.')}
										onclick={() => backgroundInput.click()}>{$i18n.t('Change')}</button
									>
									<button
										type="button"
										class="rounded-md px-1 py-1 text-xs font-normal text-gray-500 transition hover:text-gray-700 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-300"
										disabled={loading}
										onclick={() => {
											clearBackgroundPreview();
											backgroundFile = null;
											info.meta.background_image_url = null;
										}}>{$i18n.t('Remove')}</button
									>
								{:else}
									<button
										type="button"
										class="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-gray-500 transition hover:text-gray-700 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-300"
										disabled={loading}
										title={$i18n.t('PNG, JPEG, WebP, or GIF. Up to 5 MiB and 25 megapixels.')}
										onclick={() => backgroundInput.click()}
									>
										<Photo />
										{$i18n.t('Add background')}
									</button>
								{/if}
							</div>
						{/if}
					</div>
					{#if editingLocale}
						<div class="mt-1 flex items-center justify-end gap-3 text-[0.6875rem]">
							<div class="flex shrink-0 items-center gap-2 text-gray-500 dark:text-gray-400">
								<button type="button" onclick={() => setLocalizedField('name', name)}>
									{$i18n.t('Copy default')}
								</button>
								{#if localizedField('name')}
									<button type="button" onclick={() => clearLocalizedField('name')}>
										{$i18n.t('Use default')}
									</button>
								{/if}
							</div>
						</div>
					{/if}
					<input
						class="block w-full {($settings?.highContrastMode ?? false)
							? 'min-h-6'
							: ''} bg-transparent py-0.5 text-xs text-gray-500 outline-hidden placeholder:text-gray-300 dark:text-gray-500 dark:placeholder:text-gray-700"
						placeholder={$i18n.t('Model ID')}
						aria-label={$i18n.t('Model ID')}
						bind:value={id}
						disabled={edit}
						required
					/>
				</div>
			</div>
		</div>
	</div>
	<div class="flex min-w-0 flex-col gap-3 px-3 md:px-5">
		<div>
			<div class="mb-1 flex w-full items-center justify-between">
				{#if editingLocale}
					<div class="self-center text-xs font-normal text-gray-600 dark:text-gray-400">
						{$i18n.t('Description ({{language}})', {
							language: editingLocaleLabel || editingLocale
						})}
					</div>
					<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
						<button
							type="button"
							onclick={() => setLocalizedField('description', info.meta.description ?? '')}
						>
							{$i18n.t('Copy default')}
						</button>
						{#if localizedField('description')}
							<button type="button" onclick={() => clearLocalizedField('description')}>
								{$i18n.t('Use default')}
							</button>
						{/if}
					</div>
				{:else}
					<!-- Preserve the former description labels for i18n extraction:
				aria-label={enableDescription ? $i18n.t('Custom description enabled') : $i18n.t('Default description enabled')}
				-->
					<button
						class="grid w-full grid-cols-[7rem_minmax(0,1fr)] items-center gap-2 rounded-sm text-start text-xs font-normal text-gray-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 sm:grid-cols-[8rem_minmax(0,1fr)]"
						type="button"
						aria-pressed={enableDescription ? 'true' : 'false'}
						onclick={() => {
							enableDescription = !enableDescription;
						}}
					>
						<span class="font-normal text-gray-600 dark:text-gray-400">
							{$i18n.t('Description')}
						</span>
						{#if !enableDescription}
							<span class="justify-self-end">{$i18n.t('Default')}</span>
						{:else}
							<span class="justify-self-end">{$i18n.t('Custom')}</span>
						{/if}
					</button>
				{/if}
			</div>
			{#if editingLocale}
				<Textarea
					className="w-full resize-none overflow-y-hidden bg-transparent py-1 text-[0.8125rem] outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-700 font-normal text-gray-900 dark:text-gray-100"
					placeholder={info.meta.description ||
						$i18n.t('Add a short description about what this model does')}
					minSize={32}
					value={localizedField('description')}
					onInput={(e) =>
						setLocalizedField('description', (e.currentTarget as HTMLTextAreaElement).value)}
				/>
			{:else if enableDescription}
				<Textarea
					className="w-full resize-none overflow-y-hidden bg-transparent py-1 text-[0.8125rem] outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-700 font-normal text-gray-900 dark:text-gray-100"
					placeholder={$i18n.t('Add a short description about what this model does')}
					minSize={32}
					bind:value={info.meta.description}
				/>
			{/if}
		</div>
		<div class="flex min-w-0 flex-col gap-2">
			{#if preset}
				<div
					class="grid min-w-0 grid-cols-[7rem_minmax(0,1fr)] items-center gap-2 sm:grid-cols-[8rem_minmax(0,1fr)]"
				>
					<div class="text-xs font-normal text-gray-600 dark:text-gray-400">
						<ModelSettingsLabel
							label={$i18n.t('Base Model (From)')}
							description={$i18n.t(
								'Choose the underlying model that generates responses for this custom model.'
							)}
						/>
					</div>
					<div class="min-w-0">
						<ModelSelector
							id="workspace-base-model"
							placeholder={$i18n.t('Select a base model')}
							searchPlaceholder={$i18n.t('Search a model')}
							items={getBaseModelItems($models)}
							triggerClassName="text-xs font-normal text-gray-900 dark:text-gray-100"
							selectionOnly
							{includeHidden}
							bind:value={info.base_model_id}
						/>
					</div>
				</div>
			{/if}
			<div
				class="grid min-w-0 grid-cols-[7rem_minmax(0,1fr)] items-start gap-2 sm:grid-cols-[8rem_minmax(0,1fr)]"
			>
				<div class="pt-1 text-xs font-normal text-gray-600 dark:text-gray-400">
					<ModelSettingsLabel
						label={$i18n.t('Tags')}
						description={$i18n.t('Add tags to organize models and make them easier to find.')}
					/>
				</div>
				<div class="min-w-0">
					<Tags
						tags={info?.meta?.tags ?? []}
						{suggestionTags}
						onDelete={(e) => {
							const tagName = e.detail;
							info.meta.tags = info.meta.tags.filter((tag) => tag.name !== tagName);
						}}
						onAdd={(e) => {
							const tagName = e.detail;
							if (!(info?.meta?.tags ?? null)) {
								info.meta.tags = [{ name: tagName }];
							} else {
								info.meta.tags = [...info.meta.tags, { name: tagName }];
							}
						}}
					/>
				</div>
			</div>
		</div>
	</div>
</fieldset>
