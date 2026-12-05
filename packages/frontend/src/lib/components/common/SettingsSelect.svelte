<script lang="ts">
	import { createEventDispatcher, onMount } from 'svelte';
	import Select from '$lib/components/common/Select.svelte';

	const dispatch = createEventDispatcher();

	interface Props {
		onChange?: ((event: Event) => void) | undefined;
		value?: string | number | boolean | null;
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
		children
	}: Props = $props();

	let sourceSelect = $state<HTMLSelectElement | null>(null);
	let items = $state<{ value: any; label: string; disabled?: boolean }[]>([]);

	const syncOptions = () => {
		if (!sourceSelect) return;
		items = Array.from(sourceSelect.options).map((option) => ({
			value: '__value' in option ? (option as HTMLOptionElement & { __value: any }).__value : option.value,
			label: (option.textContent ?? option.label ?? '').trim(),
			disabled: option.disabled
		}));
	};

	onMount(() => {
		syncOptions();
		if (!sourceSelect) return;
		const observer = new MutationObserver(syncOptions);
		observer.observe(sourceSelect, {
			childList: true,
			subtree: true,
			characterData: true,
			attributes: true
		});
		return () => observer.disconnect();
	});

	$effect(() => {
		children;
		syncOptions();
	});

	const handleChange = (nextValue: any) => {
		value = nextValue;
		const syntheticEvent = new Event('change', { bubbles: true });
		Object.defineProperty(syntheticEvent, 'target', {
			value: { value: nextValue },
			configurable: true
		});
		Object.defineProperty(syntheticEvent, 'currentTarget', {
			value: { value: nextValue },
			configurable: true
		});
		if (onChange) {
			onChange(syntheticEvent);
		} else {
			dispatch('change', nextValue);
		}
	};
</script>

<div class="relative inline-flex {className}">
	{#if name}
		<input type="hidden" {name} value={value ?? ''} />
	{/if}
	<select bind:this={sourceSelect} class="hidden" tabindex="-1" aria-hidden="true">
		{@render children?.()}
	</select>
	<Select
		id={id || undefined}
		bind:value
		{items}
		{placeholder}
		ariaLabel={ariaLabel || placeholder || undefined}
		{required}
		{disabled}
		align="end"
		triggerClass="flex h-7 w-full max-w-full items-center justify-between gap-2 rounded-lg border border-gray-100/50 bg-gray-50/40 ps-2.5 pe-2 text-left text-xs text-gray-700 outline-hidden transition-colors hover:bg-gray-100/60 focus:border-blue-400 disabled:opacity-50 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.06] dark:focus:border-blue-500 {selectClassName}"
		onChange={handleChange}
	/>
</div>
