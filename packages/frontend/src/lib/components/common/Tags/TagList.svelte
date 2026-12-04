<script lang="ts">
	import { createEventDispatcher } from 'svelte';
	import { getContext } from 'svelte';
	const i18n = getContext('i18n');

	import TagItem from './TagItem.svelte';
	const dispatch = createEventDispatcher();

	interface Props {
		onDelete?: ((event: CustomEvent<any>) => void) | undefined;
		tags?: any;
		disabled?: boolean;
	}

	let { onDelete = undefined, tags = [], disabled = false }: Props = $props();
	const notifyDelete = (detail?: any) => {
		if (onDelete) onDelete(new CustomEvent('delete', { detail }));
		else dispatch('delete', detail);
	};
</script>

{#each tags as tag}
	<TagItem
		{tag}
		{disabled}
		onDelete={() => {
			notifyDelete(tag.name);
		}}
	/>
{/each}
