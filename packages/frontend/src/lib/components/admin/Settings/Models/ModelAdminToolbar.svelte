<script lang="ts">
	import { user } from '$lib/stores';
	import Search from '$lib/components/icons/Search.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import Eye from '$lib/components/icons/Eye.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import CheckCircle from '$lib/components/icons/CheckCircle.svelte';
	import GarbageBin from '$lib/components/icons/GarbageBin.svelte';
	import Minus from '$lib/components/icons/Minus.svelte';
	import DocumentArrowUp from '$lib/components/icons/DocumentArrowUp.svelte';
	import Download from '$lib/components/icons/Download.svelte';
	import Wrench from '$lib/components/icons/Wrench.svelte';
	import DropdownWithSlots from '$lib/components/common/Dropdown.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import AdminViewSelector from './AdminViewSelector.svelte';
	import TagSelector from '$lib/components/workspace/common/TagSelector.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		modelsImportInProgress,
		modelsImportInputElement,
		tagsContainerElement = $bindable(),
		models,
		showManageModal = $bindable(),
		showResetModal = $bindable(),
		viewOption = $bindable(),
		tags,
		selectedTag = $bindable(),
		modelTags,
		searchValue = $bindable(),
		enableAllHandler,
		disableAllHandler,
		showAllHandler,
		hideAllHandler,
		downloadModels
	}: {
		modelsImportInProgress: any;
		modelsImportInputElement: any;
		tagsContainerElement: any;
		models: any;
		showManageModal: any;
		showResetModal: any;
		viewOption: any;
		tags: any;
		selectedTag: any;
		modelTags: any;
		searchValue: any;
		enableAllHandler: any;
		disableAllHandler: any;
		showAllHandler: any;
		hideAllHandler: any;
		downloadModels: any;
	} = $props();
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	const Dropdown = DropdownWithSlots as unknown as NamedSlotComponent<
		typeof DropdownWithSlots,
		'content'
	>;
</script>

<div class="flex h-8 shrink-0 items-center w-full gap-2">
	<div class="flex min-w-0 flex-1 items-center">
		<div class=" self-center ml-1 mr-3">
			<Search className="size-3.5" />
		</div>
		<input
			data-settings-search
			class=" w-full text-sm py-1 rounded-r-xl outline-hidden bg-transparent"
			bind:value={searchValue}
			placeholder={$i18n.t('Search Models')}
			aria-label={$i18n.t('Search Models')}
		/>
		{#if searchValue}
			<div class="self-center pl-1.5 translate-y-[0.5px] rounded-l-xl bg-transparent">
				<button
					class="py-0.5 rounded-full transition hover:text-gray-900 dark:hover:text-gray-100 text-gray-500 dark:text-gray-400 px-0"
					aria-label={$i18n.t('Clear search')}
					onclick={() => {
						searchValue = '';
					}}
				>
					<XMark className="size-3" strokeWidth="2" />
				</button>
			</div>
		{/if}
	</div>
	<div
		class="flex max-w-[60%] shrink-0 items-center gap-1 overflow-x-auto scrollbar-none"
		bind:this={tagsContainerElement}
		onwheel={(e) => {
			if (e.deltaY !== 0) {
				e.preventDefault();
				e.currentTarget.scrollLeft += e.deltaY;
			}
		}}
	>
		<div
			class="flex w-fit gap-0.5 text-center text-sm rounded-full bg-transparent whitespace-nowrap"
		>
			<AdminViewSelector bind:value={viewOption} align="end" />
			{#if (tags ?? []).length > 0}
				<TagSelector
					bind:value={selectedTag}
					align="end"
					items={tags.map((tag) => {
						return { value: tag, label: tag };
					})}
				/>
			{/if}
		</div>
		<Dropdown closeOnSelect align="end">
			<Tooltip content={$i18n.t('Actions')}>
				<button
					class="flex h-8 items-center gap-1.5 rounded-xl bg-transparent px-1.5 text-[0.8125rem] font-normal text-gray-700 transition hover:text-gray-900 dark:text-gray-200 dark:hover:text-gray-100"
					type="button"
				>
					<span>{$i18n.t('Actions')}</span>
					<ChevronDown className="size-3" strokeWidth="2.5" />
				</button>
			</Tooltip>
			{#snippet content()}
				<div>
					<DropdownMenu className="min-w-[10.625rem] shadow-sm">
						{#if $user?.role === 'admin'}
							<button
								class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] disabled:pointer-events-none disabled:opacity-40 hover:text-gray-900 dark:hover:text-gray-100"
								type="button"
								disabled={modelsImportInProgress}
								onclick={() => {
									modelsImportInputElement?.click();
								}}
							>
								<DocumentArrowUp className="size-3.5" />
								<div class="flex items-center">
									{$i18n.t('settings.admin.models.importModels.label')}
								</div>
							</button>
							<button
								class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
								type="button"
								onclick={() => {
									downloadModels(
										(models ?? []).filter(
											(model) => !selectedTag || modelTags(model).includes(selectedTag)
										)
									);
								}}
							>
								<Download className="size-3.5" />
								<div class="flex items-center">
									{$i18n.t('settings.admin.models.exportModels.label')}
								</div>
							</button>
						{/if}
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								showManageModal = true;
							}}
						>
							<Wrench className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.manageModels.label')}
							</div>
						</button>
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								showResetModal = true;
							}}
						>
							<GarbageBin className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.resetModels.label')}
							</div>
						</button>
						<hr class="mx-1 my-0.5 border-gray-100 dark:border-gray-800" />
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								enableAllHandler();
							}}
						>
							<CheckCircle className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.enableAllModels.label')}
							</div>
						</button>
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								disableAllHandler();
							}}
						>
							<Minus className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.disableAllModels.label')}
							</div>
						</button>
						<hr class="mx-1 my-0.5 border-gray-100 dark:border-gray-800" />
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								showAllHandler();
							}}
						>
							<Eye className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.showAllModels.label')}
							</div>
						</button>
						<button
							class="flex h-[1.6875rem] w-full cursor-pointer select-none items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:text-gray-900 dark:hover:text-gray-100"
							type="button"
							onclick={() => {
								hideAllHandler();
							}}
						>
							<EyeSlash className="size-3.5" />
							<div class="flex items-center">
								{$i18n.t('settings.admin.models.hideAllModels.label')}
							</div>
						</button>
					</DropdownMenu>
				</div>
			{/snippet}
		</Dropdown>
	</div>
</div>
