<script lang="ts">
	import { getContext } from 'svelte';
	import { WEAI_API_BASE_URL } from '$lib/constants';
	import { models, settings } from '$lib/stores';
	import { isRasterImageContentType } from '$lib/utils/image';
	import { resolveLocalizedModelName } from '$lib/utils/localizedContent';
	import { getChatSessionContext } from '../chatSessionState.svelte';
	import FileItem from '../../common/FileItem.svelte';
	import Image from '../../common/Image.svelte';
	import Tooltip from '../../common/Tooltip.svelte';
	import XMark from '../../icons/XMark.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface AttachmentStripProps {
		visionCapableModels?: string[];
		onRemoveFileAt?: (index: number) => void;
	}

	let {
		visionCapableModels = [],
		onRemoveFileAt = (idx: number) => {
			session.files = session.files.filter((_, i) => i !== idx);
		}
	}: AttachmentStripProps = $props();

	const atSelectedModelName = $derived(
		resolveLocalizedModelName(session.atSelectedModel, $i18n.language)
	);
</script>

{#if session.atSelectedModel !== undefined}
	<div class="px-2.5 pt-2.5 text-left w-full flex flex-col z-10">
		<div class="flex items-center justify-between w-full">
			<div class="pl-[0.0625rem] flex items-center gap-2 text-sm dark:text-gray-500">
				<img
					alt={$i18n.t('model profile')}
					class="size-3.5 max-w-[1.75rem] object-cover rounded-full"
					src={`${WEAI_API_BASE_URL}/models/model/profile/image?id=${$models.find((model) => model.id === session.atSelectedModel?.id)?.id ?? session.atSelectedModel?.id}&lang=${$i18n.language}`}
				/>
				<div class="translate-y-[0.5px]">
					<span>{atSelectedModelName}</span>
				</div>
			</div>
			<div>
				<button
					type="button"
					class="flex items-center dark:text-gray-500"
					aria-label={$i18n.t('Remove Selected Model')}
					onclick={() => {
						session.atSelectedModel = undefined;
					}}
				>
					<XMark />
				</button>
			</div>
		</div>
	</div>
{/if}

{#if session.files.length > 0}
	<div
		class="mx-2 mt-2 pb-1 flex items-center flex-wrap gap-1.5"
		dir={($settings?.chatDirection ?? 'auto') as any}
	>
		{#each session.files as file, fileIdx}
			{#if file.type === 'image' || isRasterImageContentType(file?.content_type)}
				{@const fileUrl =
					file.url.startsWith('data') || file.url.startsWith('http')
						? file.url
						: `${WEAI_API_BASE_URL}/files/${file.url}${file?.content_type ? '/content' : ''}`}
				<div class=" relative group">
					<div class="relative flex items-center">
						<Image src={fileUrl} alt="" imageClassName=" size-10 rounded-xl object-cover" />
						{#if session.selectedModelIds.length !== visionCapableModels.length}
							<Tooltip
								className=" absolute top-1 left-1"
								content={$i18n.t('{{ models }}', {
									models: session.selectedModelIds
										.filter((id) => !visionCapableModels.includes(id))
										.join(', ')
								})}
							>
								<svg
									xmlns="http://www.w3.org/2000/svg"
									viewBox="0 0 24 24"
									fill="currentColor"
									aria-hidden="true"
									class="size-4 fill-yellow-300"
								>
									<path
										fill-rule="evenodd"
										d="M9.401 3.003c1.155-2 4.043-2 5.197 0l7.355 12.748c1.154 2-.29 4.5-2.599 4.5H4.645c-2.309 0-3.752-2.5-2.598-4.5L9.4 3.003ZM12 8.25a.75.75 0 0 1 .75.75v3.75a.75.75 0 0 1-1.5 0V9a.75.75 0 0 1 .75-.75Zm0 8.25a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Z"
										clip-rule="evenodd"
									/>
								</svg>
							</Tooltip>
						{/if}
					</div>
					<div class=" absolute -top-1 -right-1">
						<button
							class=" bg-white text-black border border-white rounded-full {($settings?.highContrastMode ??
							false)
								? ''
								: 'hover-reveal transition'}"
							type="button"
							aria-label={$i18n.t('Remove file')}
							onclick={() => {
								onRemoveFileAt(fileIdx);
							}}
						>
							<svg
								xmlns="http://www.w3.org/2000/svg"
								viewBox="0 0 20 20"
								fill="currentColor"
								aria-hidden="true"
								class="size-4"
							>
								<path
									d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z"
								/>
							</svg>
						</button>
					</div>
				</div>
			{:else}
				<FileItem
					item={file}
					url={file.url}
					name={file.name}
					type={file.type}
					size={file?.size}
					loading={file.status === 'uploading'}
					dismissible={true}
					edit={true}
					small={true}
					modal={['file', 'collection'].includes(file?.type)}
					on:dismiss={async () => {
						onRemoveFileAt(fileIdx);
					}}
					on:click={() => {
						console.log(file);
					}}
				/>
			{/if}
		{/each}
	</div>
{/if}
