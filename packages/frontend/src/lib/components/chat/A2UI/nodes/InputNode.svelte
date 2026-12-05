<script lang="ts">
	import { evaluateChecks } from '../parser';
	import { isPlainObject } from '../pointer';
	import type { A2UIChoiceOption, A2UIComponentNode } from '../types';
	import { type NodeProps, createValueResolver, getBoundInputPath } from '../renderHelpers';
	import Select from '$lib/components/common/Select.svelte';
	let {
		node,
		surface,
		scope,
		itemIndex,
		readOnly,
		disabled,
		onDataChange
	}: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString, resolveNumber } = createValueResolver(() => ({
		surface,
		scope,
		itemIndex
	}));
	const isInteractionDisabled = $derived(readOnly || disabled);
	let obscuredVisible = $state(false);
	let choiceSearch = $state('');
	let localUnboundValue = $state<unknown>(undefined);
	function getBoundInputValue(comp: A2UIComponentNode, fallback: unknown): unknown {
		const path = getBoundInputPath(comp);
		if (path !== null) {
			const resolved = resolveProp({ '@path': path });
			return resolved === undefined ? fallback : resolved;
		}
		if (localUnboundValue !== undefined) {
			return localUnboundValue;
		}
		const literal = resolveProp(comp.value ?? comp.text);
		return literal === undefined ? fallback : literal;
	}
	function handleInputUpdate(comp: A2UIComponentNode, nextVal: unknown) {
		if (isInteractionDisabled) return;
		const path = getBoundInputPath(comp);
		if (path !== null && onDataChange) {
			onDataChange(path, nextVal, scope);
		} else {
			localUnboundValue = nextVal;
		}
	}
	function normalizeChoiceOptions(comp: A2UIComponentNode): A2UIChoiceOption[] {
		const rawOpts = resolveProp(comp.options);
		if (!Array.isArray(rawOpts)) return [];
		return rawOpts
			.map((opt): A2UIChoiceOption | null => {
				if (typeof opt === 'string' || typeof opt === 'number') {
					return { label: String(opt), value: String(opt) };
				}
				if (isPlainObject(opt) && opt.value !== undefined) {
					return {
						label: (opt.label ?? opt.value) as any,
						value: String(opt.value),
						description: opt.description as any
					};
				}
				return null;
			})
			.filter((o): o is A2UIChoiceOption => o !== null);
	}
</script>

{#if node.component === 'TextField'}
	{@const label = resolveString(node.label, '')}
	{@const placeholder = resolveString(node.placeholder, '')}
	{@const variant = resolveString(node.variant, 'shortText').toLowerCase()}
	{@const currentVal = getBoundInputValue(node, '')}
	{@const strVal = currentVal === null || currentVal === undefined ? '' : String(currentVal)}
	{@const checkRes = evaluateChecks(
		node['@checks'],
		currentVal,
		surface?.dataModel ?? {},
		scope,
		itemIndex
	)}
	{@const inputId = `a2ui-${surface.surfaceId}-${node.id}-${itemIndex ?? 0}`}
	<div class="flex flex-col gap-1.5">
		{#if label}
			<label for={inputId} class="text-xs font-medium text-gray-700 dark:text-gray-300">
				{label}
			</label>
		{/if}
		{#if variant === 'longtext'}
			<textarea
				id={inputId}
				rows={resolveNumber(node.rows, 3)}
				value={strVal}
				{placeholder}
				disabled={isInteractionDisabled}
				aria-invalid={!checkRes.valid}
				oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLTextAreaElement).value)}
				class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			></textarea>
		{:else if variant === 'obscured'}
			<div class="relative flex items-center">
				<input
					id={inputId}
					type={obscuredVisible ? 'text' : 'password'}
					value={strVal}
					{placeholder}
					disabled={isInteractionDisabled}
					aria-invalid={!checkRes.valid}
					oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).value)}
					class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 pr-14 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
				/>
				<button
					type="button"
					onclick={() => (obscuredVisible = !obscuredVisible)}
					class="absolute right-2 rounded-md px-2 py-0.5 text-[11px] font-medium text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
				>
					{obscuredVisible ? 'Hide' : 'Show'}
				</button>
			</div>
		{:else}
			<input
				id={inputId}
				type={variant === 'number' ? 'number' : 'text'}
				value={strVal}
				{placeholder}
				disabled={isInteractionDisabled}
				aria-invalid={!checkRes.valid}
				oninput={(e) => {
					const raw = (e.currentTarget as HTMLInputElement).value;
					handleInputUpdate(node, variant === 'number' && raw !== '' ? Number(raw) : raw);
				}}
				class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			/>
		{/if}
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'CheckBox'}
	{@const label = resolveString(node.label, '')}
	{@const checked = Boolean(getBoundInputValue(node, false))}
	{@const checkRes = evaluateChecks(
		node['@checks'],
		checked,
		surface?.dataModel ?? {},
		scope,
		itemIndex
	)}
	<div class="flex flex-col gap-1">
		<label
			class="inline-flex items-center gap-2 text-sm text-gray-800 dark:text-gray-200 cursor-pointer select-none"
		>
			<input
				type="checkbox"
				{checked}
				disabled={isInteractionDisabled}
				onchange={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).checked)}
				class="size-4 rounded border-gray-300 text-gray-900 focus:ring-blue-500 dark:border-white/[0.15] dark:bg-white/[0.04]"
			/>
			<span>{label}</span>
		</label>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'ChoicePicker'}
	{@const label = resolveString(node.label, '')}
	{@const variant = resolveString(node.variant, 'checkbox').toLowerCase()}
	{@const options = normalizeChoiceOptions(node)}
	{@const maxSel = resolveNumber(node.maxAllowedSelections, variant === 'dropdown' ? 1 : 0)}
	{@const isSingle =
		maxSel === 1 ||
		resolveString(node.selectionMode, '').toLowerCase() === 'single' ||
		variant === 'dropdown'}
	{@const rawVal = getBoundInputValue(node, isSingle ? '' : [])}
	{@const selectedList = Array.isArray(rawVal)
		? rawVal.map((v) => String(v))
		: rawVal !== null && rawVal !== undefined && rawVal !== ''
			? [String(rawVal)]
			: []}
	{@const filterable = Boolean(node.filterable)}
	{@const visibleOptions =
		filterable && choiceSearch.trim()
			? options.filter((o) =>
					resolveString(o.label, o.value).toLowerCase().includes(choiceSearch.trim().toLowerCase())
				)
			: options}
	{@const checkRes = evaluateChecks(
		node['@checks'],
		rawVal,
		surface?.dataModel ?? {},
		scope,
		itemIndex
	)}
	{@const toggleChoice = (val: string) => {
		if (isInteractionDisabled) return;
		if (isSingle) {
			handleInputUpdate(node, Array.isArray(rawVal) ? [val] : val);
			return;
		}
		const exists = selectedList.includes(val);
		let next: string[];
		if (exists) {
			next = selectedList.filter((item) => item !== val);
		} else {
			if (maxSel > 0 && selectedList.length >= maxSel) return;
			next = [...selectedList, val];
		}
		handleInputUpdate(node, next);
	}}
	<div class="flex flex-col gap-2">
		{#if label}
			<div class="text-xs font-medium text-gray-700 dark:text-gray-300">{label}</div>
		{/if}
		{#if filterable && variant !== 'dropdown'}
			<input
				type="search"
				value={choiceSearch}
				oninput={(e) => (choiceSearch = (e.currentTarget as HTMLInputElement).value)}
				placeholder="Filter options..."
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-800 placeholder-gray-400 focus:border-blue-500 focus:outline-none dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			/>
		{/if}
		{#if variant === 'dropdown'}
			<Select
				value={selectedList[0] ?? ''}
				placeholder="Select an option..."
				disabled={isInteractionDisabled}
				onChange={(nextValue) => {
					const val = typeof nextValue === 'string' ? nextValue : String(nextValue ?? '');
					if (val !== (selectedList[0] ?? '')) toggleChoice(val);
				}}
				triggerClass="flex w-full items-center justify-between gap-2 rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-gray-900 dark:text-gray-100 dark:focus:border-blue-400"
				items={visibleOptions.map((opt) => ({
					value: opt.value,
					label: resolveString(opt.label, opt.value)
				}))}
			/>
		{:else if variant === 'chips'}
			<div class="flex flex-wrap gap-1.5">
				{#each visibleOptions as opt (opt.value)}
					{@const active = selectedList.includes(opt.value)}
					<button
						type="button"
						disabled={isInteractionDisabled}
						onclick={() => toggleChoice(opt.value)}
						class={`rounded-full border px-3 py-1 text-xs font-medium transition disabled:opacity-50 ${
							active
								? 'border-gray-900 bg-gray-900 text-white dark:border-white dark:bg-white dark:text-gray-950'
								: 'border-gray-200 bg-white text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]'
						}`}
					>
						{resolveString(opt.label, opt.value)}
					</button>
				{/each}
			</div>
		{:else}
			<div class="flex flex-col gap-1.5">
				{#each visibleOptions as opt (opt.value)}
					{@const active = selectedList.includes(opt.value)}
					<label
						class="flex items-start gap-2 rounded-lg border border-gray-200/80 dark:border-white/[0.08] bg-white/60 dark:bg-white/[0.02] px-3 py-2 text-xs cursor-pointer hover:bg-gray-50 dark:hover:bg-white/[0.04] transition"
					>
						<input
							type={isSingle ? 'radio' : 'checkbox'}
							checked={active}
							disabled={isInteractionDisabled}
							onchange={() => toggleChoice(opt.value)}
							class="mt-0.5 size-3.5 rounded border-gray-300 text-gray-900 focus:ring-blue-500 dark:border-white/[0.15]"
						/>
						<span class="flex flex-col">
							<span class="font-medium text-gray-800 dark:text-gray-100">
								{resolveString(opt.label, opt.value)}
							</span>
							{#if opt.description}
								<span class="text-gray-500 dark:text-gray-400">
									{resolveString(opt.description, '')}
								</span>
							{/if}
						</span>
					</label>
				{/each}
			</div>
		{/if}
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'Slider'}
	{@const label = resolveString(node.label, '')}
	{@const min = resolveNumber(node.min ?? node.minValue, 0)}
	{@const max = resolveNumber(node.max ?? node.maxValue, 100)}
	{@const step = resolveNumber(node.step, 1)}
	{@const currentVal = resolveNumber(getBoundInputValue(node, min), min)}
	{@const checkRes = evaluateChecks(
		node['@checks'],
		currentVal,
		surface?.dataModel ?? {},
		scope,
		itemIndex
	)}
	<div class="flex flex-col gap-1.5">
		<div class="flex items-center justify-between text-xs">
			<span class="font-medium text-gray-700 dark:text-gray-300">{label}</span>
			<span class="font-mono tabular-nums text-gray-600 dark:text-gray-300">{currentVal}</span>
		</div>
		<input
			type="range"
			{min}
			{max}
			{step}
			value={currentVal}
			disabled={isInteractionDisabled}
			oninput={(e) => handleInputUpdate(node, Number((e.currentTarget as HTMLInputElement).value))}
			class="w-full accent-gray-900 dark:accent-white"
		/>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'DateTimeInput'}
	{@const label = resolveString(node.label, '')}
	{@const enableDate = node.enableDate !== false}
	{@const enableTime = Boolean(node.enableTime)}
	{@const inputType = enableDate && enableTime ? 'datetime-local' : enableTime ? 'time' : 'date'}
	{@const currentVal = resolveString(getBoundInputValue(node, ''), '')}
	{@const checkRes = evaluateChecks(
		node['@checks'],
		currentVal,
		surface?.dataModel ?? {},
		scope,
		itemIndex
	)}
	{@const dtId = `a2ui-dt-${surface.surfaceId}-${node.id}-${itemIndex ?? 0}`}
	<div class="flex flex-col gap-1.5">
		{#if label}
			<label for={dtId} class="text-xs font-medium text-gray-700 dark:text-gray-300">{label}</label>
		{/if}
		<input
			id={dtId}
			type={inputType}
			value={currentVal}
			min={node.min ? resolveString(node.min) : undefined}
			max={node.max ? resolveString(node.max) : undefined}
			disabled={isInteractionDisabled}
			oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).value)}
			class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
		/>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{/if}
