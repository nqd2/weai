<script lang="ts">
	import EditPencilIcon from '$lib/components/layout/Sidebar/icons/EditPencil.svelte';
	import CopyIcon from '$lib/components/layout/Sidebar/icons/Copy.svelte';
	import TrashIcon from '$lib/components/layout/Sidebar/icons/Trash.svelte';
	import ChevronRightIcon from '$lib/components/layout/Sidebar/icons/ChevronRight.svelte';
	import { tick } from 'svelte';
	import { config, settings, user, visibleControls } from '$lib/stores';
	import { formatMessageTimestamp, formatMessageTimestampFull } from '$lib/utils/dateTime';
	import { sanitizeResponseContent } from '$lib/utils/markdown';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import RegenerateMenu from './ResponseMessage/RegenerateMenu.svelte';
	import { getContext } from 'svelte';
	const i18n: any = getContext('i18n');
	let {
		message,
		siblings,
		gotoMessage,
		showPreviousMessage,
		showNextMessage,
		continueResponse,
		regenerateResponse,
		forkHandler,
		isLastMessage,
		readOnly,
		shareMode,
		allowDelete,
		buttonsContainerElement = $bindable(),
		showDeleteConfirm = $bindable(),
		messageIndexEdit = $bindable(),
		copyToClipboard,
		editMessageHandler,
		deleteMessageHandler,
		visibleResponseContent
	}: {
		message: any;
		siblings: any;
		gotoMessage: any;
		showPreviousMessage: any;
		showNextMessage: any;
		continueResponse: any;
		regenerateResponse: any;
		forkHandler: any;
		isLastMessage: any;
		readOnly: any;
		shareMode: any;
		allowDelete: any;
		buttonsContainerElement: any;
		showDeleteConfirm: any;
		messageIndexEdit: any;
		copyToClipboard: any;
		editMessageHandler: any;
		deleteMessageHandler: any;
		visibleResponseContent: any;
	} = $props();
</script>

<div
	bind:this={buttonsContainerElement}
	class="flex items-center justify-start overflow-x-auto whitespace-nowrap buttons {($settings?.highContrastMode ??
	false)
		? 'text-gray-600 dark:text-gray-500'
		: 'text-gray-600/80 dark:text-gray-500/70'} mt-0.5 [&>*]:shrink-0"
>
	{#if message.done || siblings.length > 1}
		{#if siblings.length > 1}
			<div class="flex self-center min-w-fit" dir="ltr">
				<button
					aria-label={$i18n.t('Previous message')}
					class="self-center inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 dark:hover:text-gray-400 hover:text-gray-600 rounded-md transition"
					onclick={() => {
						showPreviousMessage(message);
					}}
				>
					<ChevronRightIcon className="size-4 rotate-180" />
				</button>
				{#if messageIndexEdit}
					<div
						class="text-sm flex justify-center font-normal self-center dark:text-gray-500 min-w-fit"
					>
						<input
							aria-label={$i18n.t('Message number')}
							id="message-index-input-{message.id}"
							type="number"
							value={siblings.indexOf(message.id) + 1}
							min="1"
							max={siblings.length}
							onfocus={(e) => {
								e.currentTarget.select();
							}}
							onblur={(e) => {
								gotoMessage(message, Number(e.currentTarget.value) - 1);
								messageIndexEdit = false;
							}}
							onkeydown={(e) => {
								if (e.key === 'Enter') {
									gotoMessage(message, Number(e.currentTarget.value) - 1);
									messageIndexEdit = false;
								}
							}}
							class="bg-transparent font-normal self-center dark:text-gray-500 min-w-fit outline-hidden"
						/>/{siblings.length}
					</div>
				{:else}
					<!-- svelte-ignore a11y_no_static_element_interactions -->
					<div
						class="text-sm tracking-widest font-normal self-center dark:text-gray-500 min-w-fit"
						ondblclick={async () => {
							messageIndexEdit = true;
							await tick();
							const input = document.getElementById(`message-index-input-${message.id}`);
							if (input instanceof HTMLInputElement) {
								input.focus();
								input.select();
							}
						}}
					>
						{siblings.indexOf(message.id) + 1}/{siblings.length}
					</div>
				{/if}
				<button
					class="self-center inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 dark:hover:text-gray-400 hover:text-gray-600 rounded-md transition"
					onclick={() => {
						showNextMessage(message);
					}}
					aria-label={$i18n.t('Next message')}
				>
					<ChevronRightIcon className="size-4" />
				</button>
			</div>
		{/if}
		{#if message.done}
			{#if !readOnly}
				{#if $user?.role === 'user' ? ($user?.permissions?.chat?.edit ?? true) : true}
					<Tooltip content={$i18n.t('Edit')} placement="bottom">
						<button
							aria-label={$i18n.t('Edit')}
							class="{isLastMessage || ($settings?.highContrastMode ?? false)
								? 'visible'
								: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition"
							onclick={() => {
								editMessageHandler();
							}}
						>
							<EditPencilIcon />
						</button>
					</Tooltip>
				{/if}
			{/if}
			<Tooltip content={$i18n.t('Copy')} placement="bottom">
				<button
					aria-label={$i18n.t('Copy')}
					class="{isLastMessage || ($settings?.highContrastMode ?? false)
						? 'visible'
						: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition copy-response-button"
					onclick={() => {
						copyToClipboard(visibleResponseContent);
					}}
				>
					<CopyIcon />
				</button>
			</Tooltip>
			{#if Object.keys(message.usage ?? {}).some((key) => key !== 'incomplete') && $visibleControls['chat.usage']}
				{@const usage = JSON.stringify(message.usage, null, 2)
					.replace(/"([^(")"]+)":/g, '$1:')
					.slice(1, -1)
					.split('\n')
					.map((line) => line.slice(2))
					.map((line) => (line.endsWith(',') ? line.slice(0, -1) : line))
					.join('\n')}
				<span id="usage-{message.id}" hidden>{usage}</span>
				<Tooltip
					content={`<pre>${sanitizeResponseContent(usage)}</pre>`}
					allowHTML={true}
					placement="bottom"
				>
					<button
						aria-label={$i18n.t('Info')}
						aria-describedby="usage-{message.id}"
						class=" {isLastMessage || ($settings?.highContrastMode ?? false)
							? 'visible'
							: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition whitespace-pre-wrap"
						onclick={() => {
							console.log(message);
						}}
						id="info-{message.id}"
					>
						<svg
							class="size-4"
							aria-hidden="true"
							stroke-width="1.5"
							viewBox="0 0 24 24"
							fill="none"
							xmlns="http://www.w3.org/2000/svg"
						>
							<path
								d="M12 11.5V16.5"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M12 7.51L12.01 7.49889"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M12 22C17.5228 22 22 17.5228 22 12C22 6.47715 17.5228 2 12 2C6.47715 2 2 6.47715 2 12C2 17.5228 6.47715 22 12 22Z"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
						</svg>
					</button>
				</Tooltip>
			{/if}
			{#if $user && message.done && forkHandler && ($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true)) && $visibleControls['chat.fork']}
				<Tooltip content={$i18n.t('Fork chat')} placement="bottom">
					<button
						aria-label={$i18n.t('Fork chat')}
						class="{isLastMessage || ($settings?.highContrastMode ?? false)
							? 'visible'
							: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition"
						onclick={() => {
							forkHandler?.(message.id);
						}}
					>
						<svg
							class="size-4 -scale-x-100 -scale-y-100 -rotate-90"
							aria-hidden="true"
							viewBox="0 0 24 24"
							stroke-width="1.5"
							fill="none"
							xmlns="http://www.w3.org/2000/svg"
						>
							<path
								d="M17 7C18.1046 7 19 6.10457 19 5C19 3.89543 18.1046 3 17 3C15.8954 3 15 3.89543 15 5C15 6.10457 15.8954 7 17 7Z"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M7 7C8.10457 7 9 6.10457 9 5C9 3.89543 8.10457 3 7 3C5.89543 3 5 3.89543 5 5C5 6.10457 5.89543 7 7 7Z"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M7 21C8.10457 21 9 20.1046 9 19C9 17.8954 8.10457 17 7 17C5.89543 17 5 17.8954 5 19C5 20.1046 5.89543 21 7 21Z"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M7 7V17"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
							<path
								d="M17 7V8C17 10.5 15 11 15 11L9 13C9 13 7 13.5 7 16V17"
								stroke="currentColor"
								stroke-linecap="round"
								stroke-linejoin="round"
							/>
						</svg>
					</button>
				</Tooltip>
			{/if}
			{#if (!readOnly && (!message.user_id || message.user_id === $user?.id)) || (shareMode === 'continue' && message.user_id === $user?.id)}
				{#if isLastMessage && !message.meta?.document_analysis && ($user?.role === 'admin' || ($user?.permissions?.chat?.continue_response ?? true))}
					<Tooltip content={$i18n.t('Continue Response')} placement="bottom">
						<button
							aria-label={$i18n.t('Continue Response')}
							type="button"
							id="continue-response-button"
							class="{isLastMessage || ($settings?.highContrastMode ?? false)
								? 'visible'
								: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition"
							onclick={() => {
								continueResponse(message);
							}}
						>
							<svg
								class="size-4"
								aria-hidden="true"
								stroke-width="1.5"
								viewBox="0 0 24 24"
								fill="none"
								xmlns="http://www.w3.org/2000/svg"
							>
								<path
									d="M6.90588 4.53682C6.50592 4.2998 6 4.58808 6 5.05299V18.947C6 19.4119 6.50592 19.7002 6.90588 19.4632L18.629 12.5162C19.0211 12.2838 19.0211 11.7162 18.629 11.4838L6.90588 4.53682Z"
									stroke="currentColor"
									stroke-linecap="round"
									stroke-linejoin="round"
								/>
							</svg>
						</button>
					</Tooltip>
				{/if}
			{/if}
			{#if (!readOnly && (!message.user_id || message.user_id === $user?.id)) || shareMode === 'continue'}
				{#if $user?.role === 'admin' || ($user?.permissions?.chat?.regenerate_response ?? true)}
					{#if $settings?.regenerateMenu ?? true}
						<button
							type="button"
							aria-label={$i18n.t('Regenerate')}
							class="hidden regenerate-response-button"
							onclick={() => {
								regenerateResponse(message);
							}}
						></button>
						<RegenerateMenu
							onRegenerate={(prompt = null) => {
								regenerateResponse(message, prompt);
							}}
						>
							<Tooltip content={$i18n.t('Regenerate')} placement="bottom">
								<button
									type="button"
									aria-label={$i18n.t('Regenerate')}
									class="{isLastMessage || ($settings?.highContrastMode ?? false)
										? 'visible'
										: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition"
								>
									<svg
										class="size-4"
										aria-hidden="true"
										stroke-width="1.5"
										viewBox="-2 -2 28 28"
										fill="none"
										xmlns="http://www.w3.org/2000/svg"
									>
										<path
											d="M21.1679 8C19.6247 4.46819 16.1006 2 11.9999 2C6.81459 2 2.55104 5.94668 2.04932 11"
											stroke="currentColor"
											stroke-linecap="round"
											stroke-linejoin="round"
										/>
										<path
											d="M17 8H21.4C21.7314 8 22 7.73137 22 7.4V3"
											stroke="currentColor"
											stroke-linecap="round"
											stroke-linejoin="round"
										/>
										<path
											d="M2.88146 16C4.42458 19.5318 7.94874 22 12.0494 22C17.2347 22 21.4983 18.0533 22 13"
											stroke="currentColor"
											stroke-linecap="round"
											stroke-linejoin="round"
										/>
										<path
											d="M7.04932 16H2.64932C2.31795 16 2.04932 16.2686 2.04932 16.6V21"
											stroke="currentColor"
											stroke-linecap="round"
											stroke-linejoin="round"
										/>
									</svg>
								</button>
							</Tooltip>
						</RegenerateMenu>
					{:else}
						<Tooltip content={$i18n.t('Regenerate')} placement="bottom">
							<button
								type="button"
								aria-label={$i18n.t('Regenerate')}
								class="{isLastMessage || ($settings?.highContrastMode ?? false)
									? 'visible'
									: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition regenerate-response-button"
								onclick={() => {
									regenerateResponse(message);
								}}
							>
								<svg
									class="size-4"
									aria-hidden="true"
									stroke-width="1.5"
									viewBox="-2 -2 28 28"
									fill="none"
									xmlns="http://www.w3.org/2000/svg"
								>
									<path
										d="M21.1679 8C19.6247 4.46819 16.1006 2 11.9999 2C6.81459 2 2.55104 5.94668 2.04932 11"
										stroke="currentColor"
										stroke-linecap="round"
										stroke-linejoin="round"
									/>
									<path
										d="M17 8H21.4C21.7314 8 22 7.73137 22 7.4V3"
										stroke="currentColor"
										stroke-linecap="round"
										stroke-linejoin="round"
									/>
									<path
										d="M2.88146 16C4.42458 19.5318 7.94874 22 12.0494 22C17.2347 22 21.4983 18.0533 22 13"
										stroke="currentColor"
										stroke-linecap="round"
										stroke-linejoin="round"
									/>
									<path
										d="M7.04932 16H2.64932C2.31795 16 2.04932 16.2686 2.04932 16.6V21"
										stroke="currentColor"
										stroke-linecap="round"
										stroke-linejoin="round"
									/>
								</svg>
							</button>
						</Tooltip>
					{/if}
				{/if}
			{/if}
			{#if (!readOnly && (!message.user_id || message.user_id === $user?.id)) || (shareMode === 'continue' && message.user_id === $user?.id)}
				{#if $user?.role === 'admin' || ($user?.permissions?.chat?.delete_message ?? true)}
					{#if (!readOnly || ($user?.role === 'admin' && $config?.features?.enable_admin_chat_access)) && siblings.length > 1}
						<Tooltip content={$i18n.t('Delete')} placement="bottom">
							<button
								type="button"
								aria-label={$i18n.t('Delete')}
								id="delete-response-button"
								class="{isLastMessage || ($settings?.highContrastMode ?? false)
									? 'visible'
									: 'hover-reveal'} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-black/5 dark:hover:bg-white/5 rounded-lg dark:hover:text-gray-400 hover:text-gray-600 transition disabled:opacity-50 disabled:hover:bg-transparent"
								disabled={!allowDelete}
								onclick={(e) => {
									if (!allowDelete) {
										return;
									}
									if (e.shiftKey) {
										deleteMessageHandler();
									} else {
										showDeleteConfirm = true;
									}
								}}
							>
								<TrashIcon />
							</button>
						</Tooltip>
					{/if}
				{/if}
				{#if message.timestamp}
					<Tooltip
						className="flex self-center"
						content={formatMessageTimestampFull(message.timestamp * 1000, $i18n.language)}
						placement="bottom"
					>
						<time
							datetime={new Date(message.timestamp * 1000).toISOString()}
							class="hover-reveal ml-1 shrink-0 whitespace-nowrap text-[0.6875rem] tabular-nums text-gray-400 dark:text-gray-600 select-none"
						>
							{formatMessageTimestamp(message.timestamp * 1000, $i18n.language)}
						</time>
					</Tooltip>
				{/if}
			{/if}
		{/if}
	{/if}
</div>

<style>
	.buttons::-webkit-scrollbar {
		display: none; /* for Chrome, Safari and Opera */
	}
	.buttons {
		-ms-overflow-style: none; /* IE and Edge */
		scrollbar-width: none; /* Firefox */
	}
</style>
