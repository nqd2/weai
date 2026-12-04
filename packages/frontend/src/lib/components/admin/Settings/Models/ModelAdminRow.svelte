<script lang="ts">
	import { marked } from 'marked';
	import { user } from '$lib/stores';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ModelIcon from '$lib/components/common/ModelIcon.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import ModelMenu from '$lib/components/admin/Settings/Models/ModelMenu.svelte';
	import EllipsisHorizontal from '$lib/components/icons/EllipsisHorizontal.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import Eye from '$lib/components/icons/Eye.svelte';
	import Check from '$lib/components/icons/Check.svelte';
	import EllipsisVertical from '$lib/components/icons/EllipsisVertical.svelte';
	import Pin from '$lib/components/icons/Pin.svelte';
	import PinSlash from '$lib/components/icons/PinSlash.svelte';
	import GlobeAlt from '$lib/components/icons/GlobeAlt.svelte';
	import LockClosed from '$lib/components/icons/LockClosed.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		shiftKey,
		defaultModelIdSet,
		defaultPinnedModelIdSet,
		showDeleteModal = $bindable(),
		modelToDelete = $bindable(),
		isPublicModel,
		canResetModel,
		modelAccessLabel,
		modelAccessClass,
		toggleDefaultModelHandler,
		toggleDefaultPinnedModelHandler,
		toggleModelHandler,
		hideModelHandler,
		toggleModelPrivacyHandler,
		copyLinkHandler,
		openModelHandler,
		cloneHandler,
		exportModelHandler,
		pinModelHandler,
		model = $bindable()
	}: {
		shiftKey: any;
		defaultModelIdSet: any;
		defaultPinnedModelIdSet: any;
		showDeleteModal: any;
		modelToDelete: any;
		isPublicModel: any;
		canResetModel: any;
		modelAccessLabel: any;
		modelAccessClass: any;
		toggleDefaultModelHandler: any;
		toggleDefaultPinnedModelHandler: any;
		toggleModelHandler: any;
		hideModelHandler: any;
		toggleModelPrivacyHandler: any;
		copyLinkHandler: any;
		openModelHandler: any;
		cloneHandler: any;
		exportModelHandler: any;
		pinModelHandler: any;
		model: any;
	} = $props();
</script>

<div
	class="group/setting-row flex cursor-pointer transition w-full px-2 py-1 rounded-xl hover:bg-gray-50/70 dark:hover:bg-gray-850/50 {model
		?.meta?.hidden
		? 'opacity-50 dark:opacity-50'
		: ''}"
	id="model-item-{model.id}"
>
	<div class="self-center pr-1 -ml-1 text-gray-400 dark:text-gray-600">
		<Tooltip content={$i18n.t('Drag to reorder')}>
			<EllipsisVertical className="size-4 cursor-move model-item-handle" />
		</Tooltip>
	</div>
	<button
		class="flex group/item gap-2.5 w-full min-w-0 flex-1 text-left cursor-pointer"
		type="button"
		onclick={() => {
			openModelHandler(model);
		}}
	>
		<div class="self-center">
			<div class="flex rounded-xl">
				<div
					class="{(model?.is_active ?? true)
						? ''
						: 'opacity-50 dark:opacity-50'} bg-transparent rounded-xl"
				>
					<ModelIcon
						modelId={model.id}
						alt={$i18n.t('modelfile profile')}
						className="rounded-xl size-7"
					/>
				</div>
			</div>
		</div>
		<div
			class="flex min-w-0 flex-1 pr-1 self-center {(model?.is_active ?? true)
				? ''
				: 'text-gray-500'}"
		>
			<Tooltip
				content={marked.parse(!!model?.meta?.description ? model?.meta?.description : model.id)}
				allowHTML={true}
				className="min-w-0 flex-1"
				placement="top-start"
			>
				<div class="flex min-w-0 items-center gap-1.5 text-[0.8125rem] font-normal leading-4">
					<span
						class="min-w-0 truncate text-gray-600 dark:text-gray-400 transition-colors duration-150 group-hover/setting-row:text-gray-900 group-focus-within/setting-row:text-gray-900 dark:group-hover/setting-row:text-white dark:group-focus-within/setting-row:text-white"
						>{model.name}</span
					>
					<span class="shrink-0 text-[0.6875rem] font-normal leading-4 {modelAccessClass(model)}">
						{modelAccessLabel(model)}
					</span>
					{#if defaultModelIdSet.has(model.id)}
						<span
							class="shrink-0 text-[0.6875rem] font-normal leading-4 text-gray-500 dark:text-gray-400"
						>
							{$i18n.t('Selected')}
						</span>
					{/if}
					{#if defaultPinnedModelIdSet.has(model.id)}
						<span
							class="shrink-0 text-[0.6875rem] font-normal leading-4 text-gray-500 dark:text-gray-400"
						>
							{$i18n.t('Pinned')}
						</span>
					{/if}
				</div>
			</Tooltip>
		</div>
	</button>
	<div class="flex shrink-0 flex-row gap-0.5 items-center self-center">
		{#if shiftKey}
			<Tooltip content={model?.meta?.hidden ? $i18n.t('Show') : $i18n.t('Hide')}>
				<button
					aria-label={model?.meta?.hidden ? $i18n.t('Show') : $i18n.t('Hide')}
					class="self-center w-fit text-sm p-1.5 dark:text-gray-300 dark:hover:text-white hover:bg-black/5 dark:hover:bg-white/5 rounded-xl"
					type="button"
					onclick={() => {
						hideModelHandler(model);
					}}
				>
					{#if model?.meta?.hidden}
						<EyeSlash />
					{:else}
						<Eye />
					{/if}
				</button>
			</Tooltip>
			<Tooltip
				content={defaultModelIdSet.has(model.id)
					? $i18n.t('Remove Selected Model')
					: $i18n.t('Set as Selected Model')}
			>
				<button
					class="self-center w-fit text-sm p-1.5 rounded-xl hover:bg-black/5 dark:hover:bg-white/5 {defaultModelIdSet.has(
						model.id
					)
						? 'text-gray-900 dark:text-white'
						: 'text-gray-500 dark:text-gray-400 dark:hover:text-white'}"
					type="button"
					aria-label={defaultModelIdSet.has(model.id)
						? $i18n.t('Remove Selected Model')
						: $i18n.t('Set as Selected Model')}
					onclick={() => {
						toggleDefaultModelHandler(model);
					}}
				>
					<Check className="size-3.5" />
				</button>
			</Tooltip>
			<Tooltip
				content={defaultPinnedModelIdSet.has(model.id)
					? $i18n.t('Remove Pinned Model')
					: $i18n.t('Set as Pinned Model')}
			>
				<button
					class="self-center w-fit text-sm p-1.5 rounded-xl hover:bg-black/5 dark:hover:bg-white/5 {defaultPinnedModelIdSet.has(
						model.id
					)
						? 'text-gray-900 dark:text-white'
						: 'text-gray-500 dark:text-gray-400 dark:hover:text-white'}"
					type="button"
					aria-label={defaultPinnedModelIdSet.has(model.id)
						? $i18n.t('Remove Pinned Model')
						: $i18n.t('Set as Pinned Model')}
					onclick={() => {
						toggleDefaultPinnedModelHandler(model);
					}}
				>
					{#if defaultPinnedModelIdSet.has(model.id)}
						<PinSlash className="size-3.5" />
					{:else}
						<Pin className="size-3.5" />
					{/if}
				</button>
			</Tooltip>
			<Tooltip content={isPublicModel(model) ? $i18n.t('Make Private') : $i18n.t('Make Public')}>
				<button
					class="self-center w-fit text-sm p-1.5 rounded-xl text-gray-500 hover:bg-black/5 dark:text-gray-400 dark:hover:bg-white/5 dark:hover:text-white"
					type="button"
					aria-label={isPublicModel(model) ? $i18n.t('Make Private') : $i18n.t('Make Public')}
					onclick={() => {
						toggleModelPrivacyHandler(model);
					}}
				>
					{#if isPublicModel(model)}
						<LockClosed className="size-3.5" />
					{:else}
						<GlobeAlt className="size-3.5" />
					{/if}
				</button>
			</Tooltip>
		{/if}
		<button
			class="hidden sm:flex self-center w-fit text-sm p-1.5 dark:text-gray-300 dark:hover:text-white hover:bg-black/5 dark:hover:bg-white/5 rounded-xl"
			type="button"
			aria-label={$i18n.t('Edit')}
			onclick={() => {
				openModelHandler(model);
			}}
		>
			<svg
				xmlns="http://www.w3.org/2000/svg"
				fill="none"
				viewBox="0 0 24 24"
				stroke-width="1.5"
				stroke="currentColor"
				class="size-3.5"
			>
				<path
					stroke-linecap="round"
					stroke-linejoin="round"
					d="m16.862 4.487 1.687-1.688a1.875 1.875 0 1 1 2.652 2.652L6.832 19.82a4.5 4.5 0 0 1-1.897 1.13l-2.685.8.8-2.685a4.5 4.5 0 0 1 1.13-1.897L16.863 4.487Zm0 0L19.5 7.125"
				/>
			</svg>
		</button>
		<ModelMenu
			user={$user}
			{model}
			deleteLabel={canResetModel(model) ? $i18n.t('Reset') : $i18n.t('Delete')}
			deleteHandler={() => {
				modelToDelete = model;
				showDeleteModal = true;
			}}
			exportHandler={() => {
				exportModelHandler(model);
			}}
			hideHandler={() => {
				hideModelHandler(model);
			}}
			privacyHandler={() => {
				toggleModelPrivacyHandler(model);
			}}
			isDefaultSelected={defaultModelIdSet.has(model.id)}
			isDefaultPinned={defaultPinnedModelIdSet.has(model.id)}
			defaultSelectedHandler={() => {
				toggleDefaultModelHandler(model);
			}}
			defaultPinnedHandler={() => {
				toggleDefaultPinnedModelHandler(model);
			}}
			pinModelHandler={() => {
				pinModelHandler(model.id);
			}}
			copyLinkHandler={() => {
				copyLinkHandler(model);
			}}
			cloneHandler={() => {
				cloneHandler(model);
			}}
			onClose={() => {}}
		>
			<button
				class="self-center w-fit text-sm p-1.5 dark:text-gray-300 dark:hover:text-white hover:bg-black/5 dark:hover:bg-white/5 rounded-xl"
				type="button"
				aria-label={$i18n.t('More Options')}
			>
				<EllipsisHorizontal className="size-3.5" />
			</button>
		</ModelMenu>
		<div class="ml-1">
			<Tooltip content={(model?.is_active ?? true) ? $i18n.t('Enabled') : $i18n.t('Disabled')}>
				<Switch
					bind:state={model.is_active}
					ariaLabel={$i18n.t('Enabled')}
					onChange={async () => {
						toggleModelHandler(model);
					}}
				/>
			</Tooltip>
		</div>
	</div>
</div>
