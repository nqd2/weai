<script lang="ts">
	import { createBubbler } from 'svelte/legacy';

	const bubble = createBubbler();
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';

	interface Props {
		onChange?: ((event: Event) => void) | undefined;
		value?: string | number | boolean;
		id?: string;
		name?: string;
		ariaLabel?: string;
		placeholder?: string;
		required?: boolean;
		disabled?: boolean;
		className?: string;
		selectClassName?: string;
		children?: import('svelte').Snippet;
		[key: string]: any;
	}

	let {
		onChange = undefined,
		value = $bindable(),
		id = '',
		name = '',
		ariaLabel = '',
		placeholder = '',
		required = false,
		disabled = false,
		className = 'w-fit max-w-full',
		selectClassName = '',
		children,
		...rest
	}: Props = $props();
</script>

<div class="relative inline-flex {className}">
	<select
		{...rest}
		bind:value={() => value ?? '', (next) => (value = next)}
		id={id || undefined}
		name={name || undefined}
		aria-label={ariaLabel || undefined}
		title={placeholder || undefined}
		{required}
		{disabled}
		class="h-7 w-full max-w-full appearance-none truncate rounded-lg border border-gray-100/50 !bg-gray-50/40 ps-2.5 pe-8 text-left text-xs text-gray-700 outline-hidden transition-colors ![background-image:none] [appearance:none] [field-sizing:content] [-webkit-appearance:none] focus:border-blue-400 disabled:opacity-50 dark:border-white/[0.04] dark:!bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500 {selectClassName}"
		onchange={onChange ?? bubble('change')}
	>
		{@render children?.()}
	</select>
	<ChevronDown
		className="pointer-events-none absolute end-2 top-1/2 size-3.5 -translate-y-1/2 text-gray-400 dark:text-gray-500"
		strokeWidth="2"
	/>
</div>
