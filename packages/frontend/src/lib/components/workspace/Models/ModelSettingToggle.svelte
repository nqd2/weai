<script lang="ts">
	import { createEventDispatcher } from 'svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';

	interface Props {
		onChange?: ((event: CustomEvent<any>) => void) | undefined;
		label?: string;
		description?: string;
		checked?: boolean;
		disabled?: boolean;
	}

	let {
		onChange = undefined,
		label = '',
		description = '',
		checked = $bindable(),
		disabled = false
	}: Props = $props();
	const dispatch = createEventDispatcher<{ change: boolean }>();
	const change = (value: boolean) => {
		if (disabled) return;
		checked = value;
		notifyChange(checked);
	};
	const notifyChange = (detail?: any) => {
		if (onChange) onChange(new CustomEvent('change', { detail }));
		else dispatch('change', detail);
	};
</script>

<div
	class="flex min-h-8 items-center justify-between gap-3 px-1 text-xs font-normal text-gray-900 dark:text-gray-100"
>
	<Tooltip content={description} placement="top-start">
		<button
			type="button"
			class="text-left font-normal disabled:cursor-default disabled:opacity-50"
			{disabled}
			onclick={() => change(!checked)}>{label}</button
		>
	</Tooltip>
	<Switch
		state={checked ?? false}
		{disabled}
		ariaLabel={label}
		onChange={(e) => change(e.detail)}
	/>
</div>
