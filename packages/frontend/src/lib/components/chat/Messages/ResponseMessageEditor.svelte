<script lang="ts">
	import { settings, user } from '$lib/stores';
	import OutputEditView from './OutputEditView.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		message,
		edit,
		editedContent = $bindable(),
		editedOutput = $bindable(),
		editTextAreaElement = $bindable(),
		editMessageConfirmHandler,
		saveAsCopyHandler,
		cancelEditMessage
	}: {
		message: any;
		edit: any;
		editedContent: any;
		editedOutput: any;
		editTextAreaElement: any;
		editMessageConfirmHandler: any;
		saveAsCopyHandler: any;
		cancelEditMessage: any;
	} = $props();
</script>

{#if edit === true}
	<div
		class="w-full bg-gray-50 dark:bg-gray-800 rounded-3xl px-3 py-3 my-2 {($settings?.highContrastMode ??
		false)
			? 'focus-within:outline focus-within:outline-2 focus-within:-outline-offset-2 focus-within:outline-blue-500'
			: ''}"
	>
		{#if editedOutput}
			<!-- Structured output editor (visual + JSON toggle) -->
			<OutputEditView
				output={editedOutput}
				onChange={(updated) => {
					editedOutput = updated;
				}}
			/>
		{:else}
			<!-- Legacy textarea for messages without output -->
			<textarea
				aria-label={$i18n.t('Message')}
				id="message-edit-{message.id}"
				bind:this={editTextAreaElement}
				class=" bg-transparent outline-hidden focus-visible:outline-none! w-full resize-none text-[0.9375rem]"
				bind:value={editedContent}
				oninput={(e) => {
					const messagesContainer = document.getElementById('messages-container');
					const savedScrollTop = messagesContainer?.scrollTop ?? 0;
					const textarea = e.currentTarget;
					textarea.style.height = '';
					textarea.style.height = `${textarea.scrollHeight}px`;
					if (messagesContainer) messagesContainer.scrollTop = savedScrollTop;
				}}
				onkeydown={(e) => {
					if (e.key === 'Escape') {
						document.getElementById('close-edit-message-button')?.click();
					}
					const isCmdOrCtrlPressed = e.metaKey || e.ctrlKey;
					const isEnterPressed = e.key === 'Enter';
					if (isCmdOrCtrlPressed && isEnterPressed) {
						document.getElementById('confirm-edit-message-button')?.click();
					}
				}}
			></textarea>
		{/if}
		<div class=" mt-2 flex justify-between text-sm font-normal">
			<div>
				<button
					id="save-new-message-button"
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-100 px-2.5 text-xs font-normal text-gray-800 transition hover:bg-gray-100/70 disabled:opacity-60 dark:bg-gray-850 dark:text-white dark:hover:bg-gray-850/60"
					onclick={() => {
						saveAsCopyHandler();
					}}
				>
					{$i18n.t('Save As Copy')}
				</button>
			</div>
			<div class="flex space-x-1.5">
				<button
					id="close-edit-message-button"
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal text-gray-600 transition hover:bg-gray-100 hover:text-gray-900 disabled:opacity-60 dark:text-gray-400 dark:hover:bg-gray-850 dark:hover:text-white"
					onclick={() => {
						cancelEditMessage();
					}}
				>
					{$i18n.t('Cancel')}
				</button>
				{#if !message.user_id || message.user_id === $user?.id}
					<button
						id="confirm-edit-message-button"
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
						onclick={() => {
							editMessageConfirmHandler();
						}}
					>
						{$i18n.t('Save')}
					</button>
				{/if}
			</div>
		</div>
	</div>
{/if}
