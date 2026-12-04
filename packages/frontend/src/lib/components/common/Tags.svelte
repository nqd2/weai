<script lang="ts">
	import TagList from './Tags/TagList.svelte';
	import { getContext, createEventDispatcher, tick } from 'svelte';
	import { v4 as uuidv4 } from 'uuid';
	const dispatch = createEventDispatcher();

	const i18n = getContext('i18n');

	type Tag = { name: string };

	interface Props {
		onDelete?: ((event: CustomEvent<any>) => void) | undefined;
		onAdd?: ((event: CustomEvent<any>) => void) | undefined;
		tags?: Tag[];
		suggestionTags?: (Tag | string | null | undefined)[];
		disabled?: boolean;
	}

	let {
		onDelete = undefined,
		onAdd = undefined,
		tags = [],
		suggestionTags = [],
		disabled = false
	}: Props = $props();

	let inputValue = $state('');
	let inputElement: HTMLInputElement | null = $state(null);
	let popupElement: HTMLDivElement | null = $state(null);
	let suggestionsOpen = $state(false);
	let suggestionIndex = $state(-1);
	const listboxId = `tag-suggestions-${uuidv4()}`;

	const portal = (node: HTMLElement) => {
		document.body.appendChild(node);
		return {
			destroy() {
				node.remove();
			}
		};
	};

	const positionPopup = () => {
		if (!inputElement || !popupElement) return;
		const rect = inputElement.getBoundingClientRect();
		popupElement.style.top = `${rect.bottom + 4}px`;
		popupElement.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - popupElement.offsetWidth - 8))}px`;
	};

	const addTag = (tagName = inputValue) => {
		const value = tagName.trim();
		if (value !== '') {
			if (!tagNames.has(value.toLowerCase())) {
				notifyAdd(value);
			}
			inputValue = '';
		}

		suggestionsOpen = false;
	};

	const handlePointerDown = (event: PointerEvent) => {
		if (!suggestionsOpen) return;

		const target = event.target as Node;
		if (inputElement?.contains(target) || popupElement?.contains(target)) {
			return;
		}

		suggestionsOpen = false;
	};
	const notifyDelete = (detail?: any) => {
		if (onDelete) onDelete(new CustomEvent('delete', { detail }));
		else dispatch('delete', detail);
	};
	const notifyAdd = (detail?: any) => {
		if (onAdd) onAdd(new CustomEvent('add', { detail }));
		else dispatch('add', detail);
	};
	let tagNames = $derived(new Set((tags ?? []).map((tag) => tag.name.toLowerCase())));
	let filteredSuggestionTags = $derived(
		(suggestionTags ?? [])
			.map((tag) => (typeof tag === 'string' ? tag : (tag?.name ?? '')).trim())
			.filter(
				(name) =>
					name &&
					!tagNames.has(name.toLowerCase()) &&
					name.toLowerCase().includes(inputValue.trim().toLowerCase())
			)
			.slice(0, 8)
	);
	$effect(() => {
		if (suggestionsOpen && filteredSuggestionTags.length > 0) {
			tick().then(positionPopup);
		}
	});
</script>

<svelte:window
	onpointerdown={handlePointerDown}
	onscrollcapture={positionPopup}
	onresize={positionPopup}
/>

<div class="flex flex-wrap items-center gap-1 w-full">
	<TagList
		{tags}
		{disabled}
		onDelete={(e) => {
			notifyDelete(e.detail);
		}}
	/>

	{#if !disabled}
		<div class="flex-1 min-w-24">
			<input
				bind:this={inputElement}
				bind:value={inputValue}
				class="w-full {tags.length > 0
					? 'px-0.5'
					: ''} text-xs bg-transparent outline-hidden placeholder:text-gray-400 dark:placeholder:text-gray-500"
				placeholder={$i18n.t('Add a tag...')}
				aria-label={$i18n.t('Add a tag')}
				role="combobox"
				aria-autocomplete="list"
				aria-controls={listboxId}
				aria-expanded={suggestionsOpen && filteredSuggestionTags.length > 0}
				aria-activedescendant={suggestionsOpen && filteredSuggestionTags[suggestionIndex]
					? `${listboxId}-${suggestionIndex}`
					: undefined}
				autocomplete="off"
				onfocus={() => {
					suggestionsOpen = true;
					suggestionIndex = -1;
					positionPopup();
				}}
				oninput={() => {
					suggestionsOpen = true;
					suggestionIndex = -1;
					positionPopup();
				}}
				onkeydown={(event) => {
					if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
						if (filteredSuggestionTags.length === 0) return;
						event.preventDefault();
						suggestionsOpen = true;
						suggestionIndex = Math.max(
							0,
							Math.min(
								filteredSuggestionTags.length - 1,
								suggestionIndex + (event.key === 'ArrowDown' ? 1 : -1)
							)
						);
						tick().then(() =>
							document
								.getElementById(`${listboxId}-${suggestionIndex}`)
								?.scrollIntoView({ block: 'nearest' })
						);
					} else if (event.key === 'Enter' || event.key === ' ') {
						event.preventDefault();
						addTag(
							event.key === 'Enter' && suggestionsOpen && filteredSuggestionTags[suggestionIndex]
								? filteredSuggestionTags[suggestionIndex]
								: inputValue
						);
						suggestionIndex = -1;
					} else if (event.key === 'Escape') {
						suggestionsOpen = false;
						suggestionIndex = -1;
					}
				}}
				onblur={() => {
					setTimeout(() => {
						if (!popupElement?.contains(document.activeElement)) {
							suggestionsOpen = false;
						}
					}, 0);
				}}
			/>

			{#if suggestionsOpen && filteredSuggestionTags.length > 0}
				<div
					use:portal
					bind:this={popupElement}
					id={listboxId}
					class="fixed w-48 max-h-48 overflow-y-auto rounded-2xl border border-gray-200 bg-white p-0.5 shadow-lg dark:border-gray-800 dark:bg-gray-850"
					role="listbox"
					style="z-index: 9999; top: 0; left: 0;"
				>
					{#each filteredSuggestionTags as tag, index (tag)}
						<button
							type="button"
							id="{listboxId}-{index}"
							class="flex w-full items-center rounded-xl px-2 py-[0.3125rem] text-left text-xs text-gray-700 transition-colors hover:bg-gray-50 dark:text-gray-200 dark:hover:bg-gray-800 {suggestionIndex ===
							index
								? 'bg-gray-50 dark:bg-gray-800'
								: ''}"
							role="option"
							aria-selected={suggestionIndex === index}
							tabindex="-1"
							onmousedown={(event) => {
								event.preventDefault();
							}}
							onclick={() => {
								addTag(tag);
							}}
						>
							<span class="truncate">{tag}</span>
						</button>
					{/each}
				</div>
			{/if}
		</div>
	{/if}
</div>
