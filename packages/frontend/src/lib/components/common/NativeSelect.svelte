<script lang="ts">
	import { createEventDispatcher } from 'svelte';
	import Select from '$lib/components/common/Select.svelte';

	const dispatch = createEventDispatcher();

	export let value = '';
	export let options: ({ label?: string; value: string } | string)[] = [];
	export let placeholder = '';
	export let className = '';
	export let required = false;

	$: items = options.map((option) =>
		typeof option === 'object' && option !== null
			? { value: option.value, label: option.label ?? option.value }
			: { value: option, label: option }
	);
</script>

<Select
	bind:value
	{items}
	{placeholder}
	{required}
	triggerClass={className ||
		'flex w-full items-center justify-between gap-2 rounded-lg py-2 px-3 text-sm dark:text-gray-300 dark:bg-gray-900 outline-hidden'}
	onChange={() => {
		dispatch('change', value);
	}}
/>
