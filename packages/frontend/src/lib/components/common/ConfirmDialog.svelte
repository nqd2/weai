<script lang="ts">
	import DOMPurify from 'dompurify';

	import { untrack, onMount, getContext, createEventDispatcher, tick } from 'svelte';
	import { activateConfirmDialog } from './activateConfirmDialog';
	import { settings } from '$lib/stores';
	import { matchKeybinding, Shortcut } from '$lib/shortcuts';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const dispatch = createEventDispatcher();

	import { fade } from 'svelte/transition';
	import { flyAndScale } from '$lib/utils/transitions';
	import { marked } from 'marked';
	import SensitiveInput from './SensitiveInput.svelte';
	import NativeSelect from './NativeSelect.svelte';

	interface Props {
		title?: string;
		message?: string;
		cancelLabel?: string | undefined;
		confirmLabel?: string | undefined;
		onCancel?: () => void;
		onConfirm?: () => unknown;
		input?: boolean;
		inputPlaceholder?: string;
		inputValue?: string;
		inputType?: string;
		inputOptions?: ({ label?: string; value: string } | string)[];
		show?: boolean;
		children?: import('svelte').Snippet;
	}

	let {
		title = '',
		message = '',
		cancelLabel = undefined,
		confirmLabel = undefined,
		onCancel,
		onConfirm = () => {},
		input = false,
		inputPlaceholder = '',
		inputValue = '',
		inputType = '',
		inputOptions = [],
		show = $bindable(),
		children
	}: Props = $props();

	let _inputValue = $state(untrack(() => inputValue));
	const init = () => {
		_inputValue = inputValue;
	};

	const handleKeyDown = (event: KeyboardEvent) => {
		if (
			event.key === 'Escape' ||
			($settings?.keyboardShortcuts !== false && matchKeybinding(event) === Shortcut.CLOSE_MODAL)
		) {
			cancelHandler();
		}

		if (event.key === 'Enter') {
			// let the focused control act on Enter itself
			const target = event.target;
			if (target instanceof Element && target.closest('a, button, textarea')) {
				return;
			}

			event.preventDefault();
			event.stopPropagation();
			confirmHandler();
		}
	};

	const confirmHandler = async () => {
		show = false;
		await tick();
		await onConfirm();
		dispatch('confirm', _inputValue);
	};

	const cancelHandler = () => {
		show = false;
		if (onCancel) onCancel();
		else dispatch('cancel');
	};

	onMount(() => () => {
		show = false;
	});
	$effect(() => {
		if (show) untrack(init);
	});
</script>

{#if show}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		use:activateConfirmDialog={handleKeyDown}
		class="modal fixed top-0 right-0 left-0 bottom-0 bg-black/60 w-full h-screen max-h-[100dvh] flex justify-center z-99999999 overflow-hidden overscroll-contain"
		in:fade={{ duration: 150 }}
		out:fade={{ duration: 120 }}
		onmousedown={() => {
			cancelHandler();
		}}
	>
		<div
			role="dialog"
			aria-modal="true"
			aria-label={title !== '' ? title : $i18n.t('Confirm your action')}
			tabindex="-1"
			class="m-auto max-w-full w-[32rem] mx-2 bg-white dark:bg-gray-950 rounded-3xl max-h-[100dvh] shadow-3xl border border-white dark:border-gray-900"
			in:flyAndScale={{ y: 8, start: 0.96, duration: 170 }}
			out:flyAndScale={{ y: 6, start: 0.97, duration: 130 }}
			onmousedown={(e) => {
				e.stopPropagation();
			}}
		>
			<div class="px-5 py-5 flex flex-col">
				<div class="text-sm font-medium dark:text-gray-200 mb-2.5">
					{#if title !== ''}
						{title}
					{:else}
						{$i18n.t('Confirm your action')}
					{/if}
				</div>

				{#if children}{@render children()}{:else}
					<div class=" text-sm text-gray-500 flex-1">
						{#if message !== ''}
							{@const html = DOMPurify.sanitize(marked.parse(message))}
							{@html html}
						{:else}
							{$i18n.t('This action cannot be undone. Do you wish to continue?')}
						{/if}

						{#if input}
							{#if inputType === 'password'}
								<div
									class="w-full mt-2 rounded-lg px-4 py-2 text-sm dark:text-gray-300 dark:bg-gray-900"
								>
									<SensitiveInput
										id="event-confirm-input"
										placeholder={inputPlaceholder
											? inputPlaceholder
											: $i18n.t('Enter your message')}
										bind:value={_inputValue}
										required={true}
									/>
								</div>
							{:else if inputType === 'select' && inputOptions.length}
								<NativeSelect
									className="w-full mt-2 rounded-lg py-2 px-4 text-sm dark:text-gray-300 dark:bg-gray-900 outline-hidden"
									bind:value={_inputValue}
									options={inputOptions}
									placeholder={inputPlaceholder ? inputPlaceholder : $i18n.t('Select an option')}
									required
								/>
							{:else}
								<textarea
									bind:value={_inputValue}
									aria-label={inputPlaceholder ? inputPlaceholder : $i18n.t('Enter your message')}
									placeholder={inputPlaceholder ? inputPlaceholder : $i18n.t('Enter your message')}
									class="w-full mt-2 rounded-lg px-4 py-2 text-sm dark:text-gray-300 dark:bg-gray-900 outline-hidden resize-none"
									rows="3"
									required
								></textarea>
							{/if}
						{/if}
					</div>
				{/if}

				<div class="mt-5 flex justify-between gap-1.5">
					<button
						class="flex h-7 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 bg-gray-100 hover:bg-gray-100/70 text-gray-800 dark:bg-gray-850 dark:hover:bg-gray-850/60 dark:text-white w-full"
						onclick={() => {
							cancelHandler();
						}}
						type="button"
					>
						{cancelLabel ?? $i18n.t('Cancel')}
					</button>
					<button
						class="flex h-7 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white w-full"
						onclick={() => {
							confirmHandler();
						}}
						type="button"
					>
						{confirmLabel ?? $i18n.t('Confirm')}
					</button>
				</div>
			</div>
		</div>
	</div>
{/if}
