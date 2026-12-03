<script lang="ts">
	import AskUserCard from '../AskUserCard.svelte';
	import HITLConfirmationDock from '../HITLConfirmationDock.svelte';
	import type { HITLConfirmationItem } from '../hitlDock';
	import QueuedMessageItem from './QueuedMessageItem.svelte';
	import TaskList from '../Messages/ResponseMessage/TaskList.svelte';

	export interface AskUserPrompt {
		id?: string;
		show: boolean;
		questions: any[];
		allowOther: boolean;
		timeoutMs: number | null;
		onConfirm: (value: any) => void;
		onCancel: () => void;
	}

	interface ComposerDockProps {
		askUser?: AskUserPrompt;
		hitlConfirmation?: HITLConfirmationItem | null;
		isActive?: boolean;
		chatTasks?: any[];
		messageQueue?: { id: string; prompt: string; files: any[]; error?: string }[];
		onQueueSendNow?: (id: string) => void;
		onQueueEdit?: (id: string) => void;
		onQueueDelete?: (id: string) => void;
	}

	let {
		askUser = {
			show: false,
			questions: [],
			allowOther: true,
			timeoutMs: null,
			onConfirm: () => {},
			onCancel: () => {}
		},
		hitlConfirmation = null,
		isActive = false,
		chatTasks = [],
		messageQueue = [],
		onQueueSendNow = () => {},
		onQueueEdit = () => {},
		onQueueDelete = () => {}
	}: ComposerDockProps = $props();
</script>

{#if askUser?.show}
	<div class="mx-1">
		{#key askUser.id}
			{@const activeAskUser = askUser}
			<AskUserCard
				show={askUser.show}
				questions={askUser.questions}
				allowOther={askUser.allowOther}
				timeoutMs={askUser.timeoutMs}
				on:confirm={(e) => {
					activeAskUser.onConfirm(e.detail);
				}}
				on:cancel={() => {
					activeAskUser.onCancel();
				}}
			/>
		{/key}
	</div>
{:else if hitlConfirmation}
	<div class="mx-1">
		<HITLConfirmationDock item={hitlConfirmation} />
	</div>
{/if}

{#if isActive && chatTasks.length > 0}
	<div class="mx-1">
		<TaskList tasks={chatTasks} />
	</div>
{/if}

{#if messageQueue.length > 0}
	<div
		class="mb-1 mx-2 py-0.5 px-1.5 rounded-2xl bg-white dark:bg-gray-900/60 border border-gray-100 dark:border-gray-800/50 overflow-x-hidden overflow-y-auto max-h-[25vh]"
	>
		{#each messageQueue as queuedMessage (queuedMessage.id)}
			<QueuedMessageItem
				id={queuedMessage.id}
				content={queuedMessage.prompt}
				error={queuedMessage.error ?? ''}
				files={queuedMessage.files}
				onSendNow={onQueueSendNow}
				onEdit={onQueueEdit}
				onDelete={onQueueDelete}
			/>
		{/each}
	</div>
{/if}
