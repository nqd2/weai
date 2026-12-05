<script lang="ts">
	import { flyAndScale } from '$lib/utils/transitions';
	import { tick } from 'svelte';
	import { mobile } from '$lib/stores';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import Check from '$lib/components/icons/Check.svelte';

	type SelectItem = { value: any; label: string; disabled?: boolean };

	/** Currently selected value */
	export let value: any = '';

	/** Items array: { value: any, label: string, disabled?: boolean }[] */
	export let items: SelectItem[] = [];

	/** Placeholder text when no value is selected */
	export let placeholder = '';

	/** Callback when value changes */
	export let onChange: (value: any) => void = () => {};

	export let id: string | undefined = undefined;
	export let ariaLabel: string | undefined = undefined;
	export let ariaLabelledby: string | undefined = undefined;
	export let ariaDescribedby: string | undefined = undefined;
	export let disabled = false;
	export let required = false;

	/** CSS classes for the trigger button */
	export let triggerClass = '';

	/** CSS classes for the label inside the trigger */
	export let labelClass = '';

	/** CSS classes for the dropdown content container */
	export let contentClass = 'min-w-[10.625rem]';

	/** Max height for the dropdown content */
	export let maxHeight = '18rem';

	/** CSS classes for each item button */
	export let itemClass =
		'flex h-[1.6875rem] w-full cursor-pointer items-center gap-2 rounded-xl bg-transparent px-2 text-[0.8125rem] hover:bg-gray-50/40 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-45 dark:hover:bg-gray-800/40 dark:hover:text-gray-100';

	/** Alignment of the dropdown: 'start' | 'end' */
	export let align = 'start';

	/** Side to open on: 'bottom' | 'top' */
	export let side = 'bottom';

	/** Callback when dropdown closes */
	export let onClose: () => void = () => {};

	export let open = false;

	const defaultTriggerClass =
		'flex h-8 w-full items-center justify-between gap-2 rounded-xl border border-gray-200 bg-white px-3 text-xs text-gray-800 outline-hidden transition hover:bg-gray-50/60 focus:border-blue-500 disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-200 dark:hover:bg-white/[0.06] dark:focus:border-blue-400';

	let triggerEl: HTMLButtonElement | undefined;
	let contentEl: HTMLDivElement | undefined;
	let resolvedMaxHeight = maxHeight;

	const matchesValue = (a: any, b: any) =>
		a === b || (a != null && b != null && String(a) === String(b));

	$: selectedItem = items.find((i) => matchesValue(i.value, value));
	$: selectedLabel =
		selectedItem?.label ?? (placeholder || (value !== '' && value != null ? String(value) : ''));

	$: if (disabled && open) {
		open = false;
		onClose();
	}

	/** Svelte action: moves the node to document.body (portal) */
	function portal(node: HTMLElement) {
		document.body.appendChild(node);
		return {
			destroy() {
				if (node.parentNode) {
					node.parentNode.removeChild(node);
				}
			}
		};
	}

	function positionContent() {
		if (!triggerEl || !contentEl) return;
		const rect = triggerEl.getBoundingClientRect();

		contentEl.style.position = 'fixed';
		contentEl.style.zIndex = '99999999';
		contentEl.style.minWidth = `${rect.width}px`;

		const contentHeight = contentEl.offsetHeight || 0;
		const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - 12);
		const spaceAbove = Math.max(0, rect.top - 12);

		let openAbove = side === 'top';
		if (side === 'bottom' && spaceBelow < contentHeight && spaceAbove > spaceBelow) {
			openAbove = true;
		} else if (side === 'top' && spaceAbove < contentHeight && spaceBelow > spaceAbove) {
			openAbove = false;
		}

		const available = openAbove ? spaceAbove : spaceBelow;
		resolvedMaxHeight = `min(${maxHeight}, ${Math.max(120, available)}px)`;

		if (openAbove) {
			contentEl.style.bottom = `${window.innerHeight - rect.top + 4}px`;
			contentEl.style.top = 'auto';
		} else {
			contentEl.style.top = `${rect.bottom + 4}px`;
			contentEl.style.bottom = 'auto';
		}

		const contentWidth = contentEl.offsetWidth || 0;

		if (align === 'end') {
			let right = window.innerWidth - rect.right;
			if (right + contentWidth > window.innerWidth) {
				right = window.innerWidth - contentWidth - 16;
			}
			contentEl.style.right = `${Math.max(16, right)}px`;
			contentEl.style.left = 'auto';
		} else {
			let left = rect.left;
			if (left + contentWidth + 16 > window.innerWidth) {
				left = window.innerWidth - contentWidth - 16;
			}
			contentEl.style.left = `${Math.max(16, left)}px`;
			contentEl.style.right = 'auto';
		}
	}

	async function toggleOpen(focusContent = false) {
		if (disabled) return;
		open = !open;
		if (open) {
			await tick();
			positionContent();
			if (focusContent) {
				const selectedOrFirst =
					contentEl?.querySelector<HTMLElement>('[aria-selected="true"]:not([disabled])') ??
					contentEl?.querySelector<HTMLElement>('button:not([disabled]), a[href], input');
				selectedOrFirst?.focus();
			}
		} else {
			onClose();
		}
	}

	function handleTriggerKeydown(event: KeyboardEvent) {
		if (disabled) return;
		if (
			event.target === triggerEl &&
			(event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowDown')
		) {
			event.preventDefault();
			if (!open) void toggleOpen(true);
		}
	}

	function handleWindowClick(event: MouseEvent) {
		if (!open) return;
		const target = event.target as Node | null;
		if (target && triggerEl?.contains(target)) return;
		if (target && contentEl?.contains(target)) return;
		open = false;
		onClose();
	}

	function handleKeydown(event: KeyboardEvent) {
		if (!open) return;

		if (event.key === 'Escape') {
			event.stopPropagation();
			const restoreFocus = contentEl?.contains(document.activeElement);
			open = false;
			onClose();
			if (restoreFocus) triggerEl?.focus();
			return;
		}

		if (
			['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key) &&
			contentEl?.contains(document.activeElement)
		) {
			const optionButtons = [
				...contentEl.querySelectorAll<HTMLElement>('button:not([disabled])')
			].filter((item) => item.getClientRects().length > 0);
			if (!optionButtons.length) return;
			const index = optionButtons.indexOf(document.activeElement as HTMLElement);
			const nextIndex =
				event.key === 'Home'
					? 0
					: event.key === 'End'
						? optionButtons.length - 1
						: (index + (event.key === 'ArrowDown' ? 1 : -1) + optionButtons.length) %
							optionButtons.length;
			event.preventDefault();
			optionButtons[nextIndex]?.focus();
		}
	}

	export function selectItem(item: SelectItem) {
		if (item.disabled) return;
		const restoreFocus = contentEl?.contains(document.activeElement);
		value = item.value;
		open = false;
		onChange(value);
		onClose();
		if (restoreFocus) triggerEl?.focus();
	}
</script>

<svelte:window
	on:click|capture={handleWindowClick}
	on:keydown={handleKeydown}
	on:scroll|capture={positionContent}
	on:resize={positionContent}
/>

<button
	bind:this={triggerEl}
	{id}
	class="focus-ring {triggerClass || defaultTriggerClass}"
	type="button"
	aria-haspopup="listbox"
	aria-expanded={open}
	aria-label={ariaLabel}
	aria-labelledby={ariaLabelledby}
	aria-describedby={ariaDescribedby}
	data-required={required || undefined}
	{disabled}
	on:click={() => toggleOpen(!$mobile)}
	on:keydown={handleTriggerKeydown}
>
	<slot name="trigger" {selectedLabel} {open}>
		<span class="min-w-0 flex-1 truncate text-left {labelClass}">
			{selectedLabel}
		</span>
		<ChevronDown className="size-3.5 shrink-0 text-gray-400 dark:text-gray-500" strokeWidth="2" />
	</slot>
</button>

{#if open}
	<div
		use:portal
		bind:this={contentEl}
		transition:flyAndScale={{ y: side === 'top' ? 6 : -6, start: 0.97, duration: 150 }}
	>
		<DropdownMenu
			role="listbox"
			className={contentClass}
			style={`max-height: ${resolvedMaxHeight}; overflow-y: auto;`}
		>
			<slot {open} {selectItem}>
				{#each items as item}
					{@const isSelected = matchesValue(item.value, value)}
					<button
						class="focus-ring {itemClass}"
						type="button"
						role="option"
						disabled={Boolean(item.disabled)}
						aria-selected={isSelected}
						on:click={() => selectItem(item)}
					>
						<slot name="item" {item} selected={isSelected}>
							<span class="min-w-0 flex-1 truncate text-left">{item.label}</span>
							<Check className="ml-auto size-3.5 shrink-0 {isSelected ? '' : 'invisible'}" />
						</slot>
					</button>
				{/each}
			</slot>
		</DropdownMenu>
	</div>
{/if}
