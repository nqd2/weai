<script lang="ts">
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	import { getContext, createEventDispatcher, onMount, onDestroy } from 'svelte';

	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	import ChevronDown from '../icons/ChevronDown.svelte';
	import ChevronRight from '../icons/ChevronRight.svelte';
	import CollapsibleWithSlots from './Collapsible.svelte';
	const Collapsible = CollapsibleWithSlots as unknown as NamedSlotComponent<
		typeof CollapsibleWithSlots,
		'content'
	>;
	import Tooltip from './Tooltip.svelte';
	import Plus from '../icons/Plus.svelte';

	interface Props {
		onImport?: ((event: CustomEvent<any>) => void) | undefined;
		onItemDrop?: ((event: CustomEvent<any>) => void) | undefined;
		open?: boolean;
		id?: string;
		name?: string;
		collapsible?: boolean;
		className?: string;
		buttonClassName?: string;
		chevron?: boolean;
		onAddLabel?: string;
		onAdd?: null | Function;
		dragAndDrop?: boolean;
		children?: import('svelte').Snippet;
	}

	let {
		onImport = undefined,
		onItemDrop = undefined,
		open = $bindable(true),
		id = '',
		name = '',
		collapsible = true,
		className = '',
		buttonClassName = 'text-gray-600 dark:text-gray-400',
		chevron = true,
		onAddLabel = '',
		onAdd = null,
		dragAndDrop = true,
		children
	}: Props = $props();

	let folderElement = $state<HTMLDivElement>();
	let loaded = $state(false);

	let draggedOver = $state(false);

	const onDragOver = (e) => {
		e.preventDefault();
		e.stopPropagation();
		draggedOver = true;
	};

	const onDrop = (e: DragEvent) => {
		e.preventDefault();
		e.stopPropagation();

		if (folderElement.contains(e.target as Node)) {
			console.log('Dropped on the Button');

			if (e.dataTransfer.items && e.dataTransfer.items.length > 0) {
				// Iterate over all items in the DataTransferItemList use functional programming
				for (const item of Array.from(e.dataTransfer.items)) {
					// If dropped items aren't files, reject them
					if (item.kind === 'file') {
						const file = item.getAsFile();
						if (file && file.type === 'application/json') {
							console.log('Dropped file is a JSON file!');

							// Read the JSON file with FileReader
							const reader = new FileReader();
							reader.onload = async function (event) {
								try {
									const fileContent = JSON.parse(String(event.target.result));
									console.log('Parsed JSON Content: ', fileContent);
									open = true;
									notifyImport(fileContent);
								} catch (error) {
									console.error('Error parsing JSON file:', error);
								}
							};

							// Start reading the file
							reader.readAsText(file);
						} else {
							console.error('Only JSON file types are supported.');
						}
					} else {
						open = true;
						try {
							const dataTransfer = e.dataTransfer.getData('text/plain');
							if (dataTransfer) {
								const data = JSON.parse(dataTransfer);
								console.log(data);
								notifyItemDrop(data);
							} else {
								console.log('Dropped text data is empty or not text/plain.');
							}
						} catch (error) {
							console.log(
								'Dropped data is not valid JSON text or is empty. Ignoring drop event for this type of data.'
							);
						} finally {
							draggedOver = false;
						}

						// Only process the first non-file item; all share the same
						// text/plain payload, so continuing would duplicate the drop.
						break;
					}
				}
			}

			draggedOver = false;
		}
	};

	const onDragLeave = (e) => {
		e.preventDefault();
		e.stopPropagation();

		draggedOver = false;
	};

	onMount(() => {
		const state = localStorage.getItem(`${id}-folder-state`);
		if (state !== null) {
			open = state === 'true';
		}

		loaded = true;

		if (!dragAndDrop) {
			return;
		}
		folderElement.addEventListener('dragover', onDragOver);
		folderElement.addEventListener('drop', onDrop);
		folderElement.addEventListener('dragleave', onDragLeave);
	});

	onDestroy(() => {
		if (!dragAndDrop) {
			return;
		}
		folderElement.removeEventListener('dragover', onDragOver);
		folderElement.removeEventListener('drop', onDrop);
		folderElement.removeEventListener('dragleave', onDragLeave);
	});
	const notifyImport = (detail?: any) => {
		if (onImport) onImport(new CustomEvent('import', { detail }));
		else dispatch('import', detail);
	};
	const notifyItemDrop = (detail?: any) => {
		if (onItemDrop) onItemDrop(new CustomEvent('drop', { detail }));
		else dispatch('drop', detail);
	};
</script>

<div bind:this={folderElement} class="relative {className}">
	{#if loaded}
		{#if draggedOver}
			<div
				class="absolute top-0 left-0 w-full h-full rounded-xs bg-gray-100/50 dark:bg-gray-700/20 bg-opacity-50 dark:bg-opacity-10 z-50 pointer-events-none touch-none"
			></div>
		{/if}

		{#if collapsible}
			<Collapsible
				bind:open
				className="w-full "
				buttonClassName="w-full"
				onChange={(state) => {
					dispatch('change', state);
					localStorage.setItem(`${id}-folder-state`, `${state}`);
				}}
			>
				<!-- svelte-ignore a11y_no_static_element_interactions -->
				<div
					id="sidebar-folder-button"
					class=" w-full group rounded-xl relative flex items-center justify-between hover:bg-gray-100 dark:hover:bg-gray-900 transition {buttonClassName}"
				>
					<h3 class="w-full">
						<button class="w-full py-1.5 pl-2 flex items-center gap-1.5 text-xs font-normal">
							{#if chevron}
								<div class=" p-[0.0625rem]">
									{#if open}
										<ChevronDown className=" size-3" strokeWidth="2" />
									{:else}
										<ChevronRight className=" size-3" strokeWidth="2" />
									{/if}
								</div>
							{/if}

							<div class="translate-y-[0.5px] {chevron ? '' : 'pl-0.5'}">
								{name}
							</div>
						</button>
					</h3>

					{#if onAdd}
						<button
							class="absolute z-10 right-2 hover-reveal self-center flex items-center dark:text-gray-300"
							onpointerup={(e) => {
								e.stopPropagation();
							}}
							onclick={(e) => {
								e.stopPropagation();
								onAdd();
							}}
						>
							<Tooltip content={onAddLabel}>
								<button
									class="p-0.5 dark:hover:bg-gray-850 rounded-lg touch-auto"
									onclick={(e) => {}}
								>
									<Plus className=" size-3" strokeWidth="2.5" />
								</button>
							</Tooltip>
						</button>
					{/if}
				</div>

				{#snippet content()}
					<div class="w-full">
						{@render children?.()}
					</div>
				{/snippet}
			</Collapsible>
		{:else}
			{@render children?.()}
		{/if}
	{/if}
</div>
