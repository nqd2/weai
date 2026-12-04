<script lang="ts">
	import Spinner from '$lib/components/common/Spinner.svelte';
	import { MODEL_DOWNLOAD_POOL, settings } from '$lib/stores';
	import Download from '$lib/components/icons/Download.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		selectionOnly,
		searchValue,
		selectedModelIdx,
		downloadModelHandler,
		cancelModelPullHandler,
		filteredItems,
		downloadTargets,
		activeDownloadKeys
	}: {
		selectionOnly: any;
		searchValue: any;
		selectedModelIdx: any;
		downloadModelHandler: any;
		cancelModelPullHandler: any;
		filteredItems: any;
		downloadTargets: any;
		activeDownloadKeys: any;
	} = $props();
</script>

{#each downloadTargets as target, targetIndex (target.id)}
	{#if target.download}
		<Tooltip
			content={target.download?.digest && target.download.digest !== 'downloading'
				? target.download.digest
				: searchValue}
			placement="top-start"
		>
			<div
				id="model-option-{filteredItems.length + targetIndex}"
				role="option"
				aria-selected={selectedModelIdx === filteredItems.length + targetIndex}
				data-arrow-selected={selectedModelIdx === filteredItems.length + targetIndex}
				class="flex h-8 w-full select-none items-center gap-2 rounded-xl px-2 text-left text-[0.8125rem] font-normal text-gray-700 outline-hidden transition-colors duration-75 dark:text-gray-100 {selectedModelIdx ===
				filteredItems.length + targetIndex
					? ($settings?.highContrastMode ?? false)
						? 'bg-gray-200 dark:bg-gray-800'
						: 'bg-gray-50/70 dark:bg-gray-800/60'
					: ''}"
			>
				<Spinner className="size-3 shrink-0 text-gray-400 dark:text-gray-500" />
				<div class="min-w-0 flex-1 truncate">
					{$i18n.t('Downloading "{{searchValue}}"', {
						searchValue: searchValue
					})}
				</div>
				{#if 'pullProgress' in target.download}
					<div class="shrink-0 text-[0.6875rem] tabular-nums text-gray-500 dark:text-gray-400">
						{target.download.pullProgress}%
					</div>
				{/if}
				<button
					class="focus-ring flex size-4 shrink-0 items-center justify-center rounded text-gray-400 hover:text-gray-600 dark:text-gray-500 dark:hover:text-gray-300"
					aria-label={$i18n.t('Cancel download of {{model}}', {
						model: searchValue
					})}
					onclick={(event) => {
						event.stopPropagation();
						cancelModelPullHandler(target.poolKey);
					}}
				>
					<svg
						class="size-2.5"
						aria-hidden="true"
						xmlns="http://www.w3.org/2000/svg"
						width="24"
						height="24"
						fill="currentColor"
						viewBox="0 0 24 24"
					>
						<path
							stroke="currentColor"
							stroke-linecap="round"
							stroke-linejoin="round"
							stroke-width="2.5"
							d="M6 18 17.94 6M18 18 6.06 6"
						/>
					</svg>
				</button>
			</div>
		</Tooltip>
	{:else}
		<Tooltip content={target.actionLabel} placement="top-start">
			<button
				type="button"
				id="model-option-{filteredItems.length + targetIndex}"
				role="option"
				aria-selected={selectedModelIdx === filteredItems.length + targetIndex}
				data-arrow-selected={selectedModelIdx === filteredItems.length + targetIndex}
				class="focus-ring flex h-8 w-full cursor-pointer select-none items-center gap-2 rounded-xl px-2 text-left text-[0.8125rem] font-normal text-gray-700 outline-hidden transition-colors duration-75 dark:text-gray-100 {($settings?.highContrastMode ??
				false)
					? 'hover:bg-gray-200 dark:hover:bg-gray-800'
					: 'hover:bg-gray-50/40 dark:hover:bg-gray-800/40'} {selectedModelIdx ===
				filteredItems.length + targetIndex
					? ($settings?.highContrastMode ?? false)
						? 'bg-gray-200 dark:bg-gray-800'
						: 'bg-gray-50/70 dark:bg-gray-800/60'
					: ''}"
				onclick={() => {
					downloadModelHandler(target);
				}}
			>
				<Download className="size-3.5 shrink-0 text-gray-400 dark:text-gray-500" />
				<div class="min-w-0 flex-1 truncate">
					{$i18n.t('Download "{{searchValue}}"', {
						searchValue: searchValue
					})}
				</div>
				<div class="shrink-0 truncate text-[0.6875rem] text-gray-500 dark:text-gray-400">
					{target.label}
				</div>
			</button>
		</Tooltip>
	{/if}
{/each}
{#each selectionOnly ? [] : Object.keys($MODEL_DOWNLOAD_POOL).filter((model) => !activeDownloadKeys.has(model)) as model}
	{@const download = $MODEL_DOWNLOAD_POOL[model]}
	{@const downloadName = download?.model ?? model}
	<Tooltip
		content={download?.digest && download.digest !== 'downloading' ? download.digest : downloadName}
		placement="top-start"
	>
		<div
			class="flex h-8 w-full select-none items-center gap-2 rounded-xl px-2 text-left text-[0.8125rem] font-normal text-gray-700 outline-hidden transition-colors duration-75 dark:text-gray-100"
		>
			<Spinner className="size-3 shrink-0 text-gray-400 dark:text-gray-500" />
			<div class="min-w-0 flex-1 truncate">
				{$i18n.t('Downloading "{{name}}"', {
					name: downloadName
				})}{download?.providerLabel
					? ` ${$i18n.t('from {{provider}}', { provider: download.providerLabel })}`
					: ''}
			</div>
			{#if 'pullProgress' in download}
				<div class="shrink-0 text-[0.6875rem] tabular-nums text-gray-500 dark:text-gray-400">
					{download.pullProgress}%
				</div>
			{/if}
			<button
				class="focus-ring flex size-4 shrink-0 items-center justify-center rounded text-gray-400 hover:text-gray-600 dark:text-gray-500 dark:hover:text-gray-300"
				aria-label={$i18n.t('Cancel download of {{model}}', {
					model: downloadName
				})}
				onclick={(event) => {
					event.stopPropagation();
					cancelModelPullHandler(model);
				}}
			>
				<svg
					class="size-2.5"
					aria-hidden="true"
					xmlns="http://www.w3.org/2000/svg"
					width="24"
					height="24"
					fill="currentColor"
					viewBox="0 0 24 24"
				>
					<path
						stroke="currentColor"
						stroke-linecap="round"
						stroke-linejoin="round"
						stroke-width="2.5"
						d="M6 18 17.94 6M18 18 6.06 6"
					/>
				</svg>
			</button>
		</div>
	</Tooltip>
{/each}
