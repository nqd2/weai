<script lang="ts">
	import ModelIcon from '$lib/components/common/ModelIcon.svelte';
	import dayjs from 'dayjs';
	import { goto } from '$app/navigation';
	import { user } from '$lib/stores';
	import { WEAI_API_BASE_URL } from '$lib/constants';
	import { capitalizeFirstLetter } from '$lib/utils/string';
	import { resolveLocalizedModelDescription } from '$lib/utils/localizedContent';
	import EllipsisHorizontal from '../../icons/EllipsisHorizontal.svelte';
	import ArrowRight from '../../icons/ArrowRight.svelte';
	import ModelMenu from './ModelMenu.svelte';
	import Tooltip from '../../common/Tooltip.svelte';
	import ProfilePreview from '$lib/components/common/ProfilePreview.svelte';
	import ProfileImage from '$lib/components/chat/Messages/ProfileImage.svelte';
	import GarbageBin from '../../icons/GarbageBin.svelte';
	import Switch from '../../common/Switch.svelte';
	import EyeSlash from '../../icons/EyeSlash.svelte';
	import Eye from '../../icons/Eye.svelte';
	import Badge from '$lib/components/common/Badge.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		accessModal,
		shiftKey,
		updatingModels,
		openModel,
		shouldIgnoreRowClick,
		confirmDeleteModel,
		toggleModelHandler,
		cloneModelHandler,

		hideModelHandler,
		copyLinkHandler,
		exportModelHandler,
		pinModelHandler,
		model = $bindable(),
		localizedModelName
	}: {
		accessModal: any;
		shiftKey: any;
		updatingModels: any;
		openModel: any;
		shouldIgnoreRowClick: any;
		confirmDeleteModel: any;
		toggleModelHandler: any;
		cloneModelHandler: any;

		hideModelHandler: any;
		copyLinkHandler: any;
		exportModelHandler: any;
		pinModelHandler: any;
		model: any;
		localizedModelName: any;
	} = $props();
</script>

<div
	class="grid grid-cols-[minmax(0,1fr)_9rem_8rem_9.5rem] items-center gap-x-4 px-2 @max-[48rem]:grid-cols-[minmax(0,1fr)_7rem_9.5rem] @max-[48rem]:gap-x-3 @max-[36rem]:grid-cols-[minmax(0,1fr)_9.5rem] @max-[36rem]:gap-x-2 min-h-12 rounded-lg py-1.5 hover:bg-black/[0.03] dark:hover:bg-white/[0.03] group text-left {model.write_access
		? 'cursor-pointer'
		: ''} {model?.meta?.hidden ? 'opacity-50 dark:opacity-50' : ''}"
	id="model-item-{model.id}"
	role="presentation"
	onclick={(e) => {
		if (shouldIgnoreRowClick(e.target)) return;
		openModel(model);
	}}
>
	<div class="flex min-w-0 items-center gap-2">
		<div class="shrink-0 self-center">
			<div class="{model.is_active ? '' : 'opacity-50 dark:opacity-50'} bg-transparent">
				<ModelIcon modelId={model.id} className="size-7 rounded-lg" />
			</div>
		</div>
		<div class="flex min-w-0 flex-1 items-center gap-1 overflow-hidden">
			<div class="flex min-w-0 flex-1 flex-col overflow-hidden">
				<div class="flex min-w-0 items-center gap-2 overflow-hidden">
					<div class="flex min-w-0 flex-1 items-center gap-1 overflow-hidden">
						<Tooltip content={model.id} className="min-w-0" placement="top-start">
							{#if model.write_access}
								<a
									href={`/workspace/models/edit?id=${encodeURIComponent(model.id)}`}
									class="focus-ring block truncate rounded text-[0.8125rem] leading-5 text-gray-800 group-hover:underline focus-visible:underline dark:text-gray-200"
									>{localizedModelName}</a
								>
							{:else}
								<span
									class="block truncate text-[0.8125rem] leading-5 text-gray-800 dark:text-gray-200"
									>{localizedModelName}</span
								>
							{/if}
						</Tooltip>
						{#if !model.write_access}
							<Badge type="subtle" content={$i18n.t('Read Only')} />
						{/if}
						<Tooltip
							content={$i18n.t('Try in chat')}
							className="-ml-0.5 h-5 w-4 shrink-0"
							tippyOptions={{ trigger: 'mouseenter focusin' }}
						>
							<a
								href={`/?model=${encodeURIComponent(model.id)}`}
								aria-label={`${$i18n.t('Try in chat')}: ${localizedModelName}`}
								class="focus-ring flex h-5 w-4 items-center justify-center rounded text-gray-400 hover:text-gray-700 dark:text-gray-500 dark:hover:text-gray-200"
								><ArrowRight className="size-3 -rotate-45" strokeWidth="2" /></a
							>
						</Tooltip>
					</div>
				</div>
				<div class="mt-0.5 min-w-0">
					<Tooltip
						content={(resolveLocalizedModelDescription(model, $i18n.language) ?? '').trim() ||
							$i18n.t('No description')}
						className="min-w-0"
						placement="top-start"
					>
						<div class="truncate text-xs leading-4 text-gray-500 dark:text-gray-400">
							{(resolveLocalizedModelDescription(model, $i18n.language) ?? '').trim() ||
								$i18n.t('No description')}
						</div>
					</Tooltip>
				</div>
			</div>
		</div>
	</div>
	<div class="@max-[48rem]:hidden min-w-0 text-xs text-gray-600 dark:text-gray-400">
		<ProfilePreview user={model?.user ?? null} side="bottom" className="w-full min-w-0">
			<span class="flex w-full min-w-0 items-center gap-2">
				<ProfileImage
					src={model?.user?.id
						? `${WEAI_API_BASE_URL}/users/${model.user.id}/profile/image`
						: '/user.png'}
					className="size-5 shrink-0 rounded-full!"
				/>
				<span class="min-w-0 truncate">
					{capitalizeFirstLetter(
						model?.user?.name ?? model?.user?.email ?? $i18n.t('Deleted User')
					)}
				</span>
			</span>
		</ProfilePreview>
	</div>
	<Tooltip
		content={dayjs(model.updated_at * 1000)
			.locale($i18n.language)
			.format('LLLL')}
		className="@max-[36rem]:hidden min-w-0"
	>
		<span class="text-xs leading-5 text-gray-500 dark:text-gray-400"
			>{dayjs(model.updated_at * 1000)
				.locale($i18n.language)
				.fromNow()}</span
		>
	</Tooltip>
	<div class="flex min-w-0 items-center justify-end gap-1.5">
		<div class="flex shrink-0 flex-row items-center gap-1.5 self-center">
			{#if shiftKey && model.write_access}
				<Tooltip content={model?.meta?.hidden ? $i18n.t('Show') : $i18n.t('Hide')}>
					<button
						class="flex size-6 items-center justify-center rounded-lg text-gray-400 transition dark:text-gray-500"
						type="button"
						aria-label={model?.meta?.hidden ? $i18n.t('Show') : $i18n.t('Hide')}
						onclick={(e) => {
							e.preventDefault();
							e.stopPropagation();
							hideModelHandler(model);
						}}
					>
						{#if model?.meta?.hidden}
							<EyeSlash className="size-4" />
						{:else}
							<Eye className="size-4" />
						{/if}
					</button>
				</Tooltip>
				<Tooltip content={$i18n.t('Delete')}>
					<button
						class="flex size-6 items-center justify-center rounded-lg text-gray-400 transition dark:text-gray-500"
						type="button"
						aria-label={$i18n.t('Delete')}
						onclick={(e) => {
							e.preventDefault();
							e.stopPropagation();
							confirmDeleteModel(model);
						}}
					>
						<GarbageBin className="size-4" />
					</button>
				</Tooltip>
			{:else}
				<div class="flex shrink-0 flex-row items-center gap-1.5 self-center">
					<ModelMenu
						accessHandler={$user?.permissions?.sharing?.models || $user?.role === 'admin'
							? () => accessModal.open(model.id)
							: null}
						user={$user}
						{model}
						writeAccess={model.write_access}
						editHandler={() => {
							goto(`/workspace/models/edit?id=${encodeURIComponent(model.id)}`);
						}}
						shareHandler={() => {
							copyLinkHandler(model);
						}}
						cloneHandler={() => {
							cloneModelHandler(model);
						}}
						exportHandler={() => {
							exportModelHandler(model);
						}}
						hideHandler={() => {
							hideModelHandler(model);
						}}
						pinModelHandler={() => {
							pinModelHandler(model.id);
						}}
						copyLinkHandler={() => {
							copyLinkHandler(model);
						}}
						deleteHandler={() => {
							confirmDeleteModel(model);
						}}
						onClose={() => {}}
					>
						<div
							class="flex size-6 items-center justify-center rounded-lg text-gray-400 transition dark:text-gray-500"
						>
							<EllipsisHorizontal className="size-4" />
						</div>
					</ModelMenu>
					{#if model.write_access}
						<Tooltip
							content={updatingModels[model.id]
								? $i18n.t('Saving...')
								: model.is_active
									? $i18n.t('Enabled')
									: $i18n.t('Disabled')}
						>
							<Switch
								bind:state={model.is_active}
								disabled={updatingModels[model.id] ?? false}
								ariaLabel={`${$i18n.t('Enabled')}: ${localizedModelName}`}
								onChange={() => toggleModelHandler(model)}
							/>
						</Tooltip>
					{:else}
						<Switch
							state={model.is_active}
							disabled
							tooltip={$i18n.t('Read Only')}
							ariaLabel={`${$i18n.t('Enabled')}: ${localizedModelName}`}
						/>
					{/if}
				</div>
			{/if}
		</div>
	</div>
</div>
