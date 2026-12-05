<script lang="ts">
	import { getContext } from 'svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	interface ChatStatusPopoverProps {
		show?: boolean;
		chatId?: string;
		contextValue?: string;
		contextHasThreshold?: boolean;
		contextBarPercent?: number;
		messageQueueCount?: number;
		chatTasksCount?: number;
	}

	let {
		show = $bindable(false),
		chatId = '',
		contextValue = '',
		contextHasThreshold = false,
		contextBarPercent = 0,
		messageQueueCount = 0,
		chatTasksCount = 0
	}: ChatStatusPopoverProps = $props();

	let copiedStatusChatId = $state(false);

	const copyStatusChatId = async () => {
		if (!chatId) return;
		await navigator.clipboard.writeText(chatId);
		copiedStatusChatId = true;
		setTimeout(() => {
			copiedStatusChatId = false;
		}, 1600);
	};
</script>

{#if show}
	<div class="mx-1 rounded-2xl bg-white text-xs dark:bg-gray-900">
		<div class="flex items-center justify-between px-3 py-1.5">
			<div class="flex items-center gap-1.5 text-xs text-gray-700 dark:text-gray-300">
				<span>{$i18n.t('Status')}</span>
			</div>

			<button
				type="button"
				class="text-xs text-gray-400 transition-colors hover:text-gray-600 dark:hover:text-gray-300"
				onclick={() => {
					show = false;
				}}
			>
				{$i18n.t('Close')}
			</button>
		</div>

		<div class="space-y-0.5 px-3 pb-2">
			<div class="rounded-xl py-0.5 text-gray-600 dark:text-gray-400">
				<div class="flex min-h-4 items-center gap-3">
					<span class="min-w-0 flex-1 truncate">{$i18n.t('Context usage')}</span>
					<span class="shrink-0 font-mono text-[0.625rem] text-gray-400 dark:text-gray-600">
						{contextValue}
					</span>
				</div>
				{#if contextHasThreshold}
					<div class="mt-1.5 h-0.5 overflow-hidden rounded-full bg-gray-100 dark:bg-white/8">
						<div
							class="h-full rounded-full bg-gray-300 dark:bg-white/20"
							style={`width: ${contextBarPercent}%`}
						></div>
					</div>
				{/if}
			</div>

			{#if messageQueueCount > 0}
				<div class="flex min-h-5 items-center gap-3 text-gray-600 dark:text-gray-400">
					<span class="min-w-0 flex-1 truncate">{$i18n.t('Queued messages')}</span>
					<span class="font-mono text-[0.625rem] text-gray-400 dark:text-gray-600">
						{messageQueueCount}
					</span>
				</div>
			{/if}

			{#if chatTasksCount > 0}
				<div class="flex min-h-5 items-center gap-3 text-gray-600 dark:text-gray-400">
					<span class="min-w-0 flex-1 truncate">{$i18n.t('Tasks')}</span>
					<span class="font-mono text-[0.625rem] text-gray-400 dark:text-gray-600">
						{chatTasksCount}
					</span>
				</div>
			{/if}

			<div class="flex min-h-5 items-center gap-3 text-gray-600 dark:text-gray-400">
				<span class="min-w-0 flex-1 truncate">{$i18n.t('Chat ID')}</span>
				{#if chatId}
					<button
						type="button"
						class="min-w-0 max-w-[18rem] truncate font-mono text-[0.625rem] text-gray-400 underline-offset-2 transition-colors duration-75 hover:text-gray-700 hover:underline dark:text-gray-600 dark:hover:text-gray-200"
						onclick={copyStatusChatId}
					>
						{copiedStatusChatId ? $i18n.t('Copied') : chatId}
					</button>
				{:else}
					<span class="font-mono text-[0.625rem] text-gray-400 dark:text-gray-600">none</span>
				{/if}
			</div>
		</div>
	</div>
{/if}
