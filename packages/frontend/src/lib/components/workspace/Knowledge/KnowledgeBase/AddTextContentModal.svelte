<script lang="ts">
	import { toast } from 'svelte-sonner';

	import { getContext, createEventDispatcher } from 'svelte';
	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	import Modal from '$lib/components/common/Modal.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	interface Props {
		onSubmit?: ((event: CustomEvent<any>) => void) | undefined;
		show?: boolean;
	}

	let { onSubmit = undefined, show = $bindable() }: Props = $props();

	let name = $state($i18n.t('Untitled'));
	let content = $state('');

	const notifySubmit = (detail?: any) => {
		if (onSubmit) onSubmit(new CustomEvent('submit', { detail }));
		else dispatch('submit', detail);
	};
</script>

<Modal
	ariaLabel={$i18n.t('Add text content')}
	size="full"
	containerClassName=""
	className="h-full bg-white dark:bg-gray-900"
	bind:show
>
	<div class="absolute top-0 right-0 p-5">
		<button
			aria-label={$i18n.t('Close')}
			class="self-center dark:text-white"
			type="button"
			onclick={() => {
				show = false;
			}}
		>
			<XMark className="size-3.5" />
		</button>
	</div>
	<div class="flex flex-col md:flex-row w-full h-full md:space-x-4 dark:text-gray-200">
		<form
			class="flex flex-col w-full h-full"
			onsubmit={(event) => {
				event.preventDefault();
				if (name.trim() === '' || content.trim() === '') {
					toast.error($i18n.t('Please fill in all fields.'));
					name = name.trim();
					content = content.trim();
					return;
				}

				notifySubmit({
					name,
					content
				});
				show = false;
				name = '';
				content = '';
			}}
		>
			<div class=" flex-1 w-full h-full flex justify-center overflow-auto px-5 py-4">
				<div class=" max-w-3xl py-2 md:py-10 w-full flex flex-col gap-2">
					<div class="shrink-0 w-full flex justify-between items-center">
						<div class="w-full">
							<input
								class="w-full text-3xl bg-transparent outline-hidden"
								type="text"
								bind:value={name}
								placeholder={$i18n.t('Title')}
								required
							/>
						</div>
					</div>

					<div class=" flex-1 w-full h-full">
						<textarea
							aria-label={$i18n.t('Content')}
							class="w-full h-full min-h-[12.5rem] bg-transparent outline-none resize-none text-base leading-relaxed placeholder:text-gray-300 dark:placeholder:text-gray-600"
							bind:value={content}
							placeholder={$i18n.t('Write something...')}
						></textarea>
					</div>
				</div>
			</div>

			<div class="flex flex-row items-center justify-end text-sm shrink-0 mt-1 p-4 gap-1.5">
				<div class=" shrink-0">
					<Tooltip content={$i18n.t('Save')}>
						<button
							class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
							type="submit"
						>
							{$i18n.t('Save')}
						</button>
					</Tooltip>
				</div>
			</div>
		</form>
	</div>
</Modal>

<style>
	input::-webkit-outer-spin-button,
	input::-webkit-inner-spin-button {
		/* display: none; <- Crashes Chrome on hover */
		-webkit-appearance: none;
		margin: 0; /* <-- Apparently some margin are still there even though it's hidden */
	}
</style>
