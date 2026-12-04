<script lang="ts">
	import type { i18n as i18nType } from 'i18next';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import UserSettingRow from '../UserSettingRow.svelte';
	import type { SliderParamSpec } from './advancedParamSpecs';

	interface Props {
		spec: SliderParamSpec;
		params: Record<string, any>;
		onParamChange: (key: string, value: unknown) => void;
	}

	let { spec, params = $bindable(), onParamChange }: Props = $props();

	const i18n = getContext<Writable<i18nType>>('i18n');

	const isDefault = $derived((params?.[spec.key] ?? null) === null);
	const translatedLabel = $derived($i18n.t(spec.label));

	function toggleDefault() {
		params[spec.key] = isDefault ? spec.defaultCustomValue : null;
		onParamChange(spec.key, params[spec.key]);
	}

	function handleStrictIntInput(event: Event) {
		const input = event.currentTarget as HTMLInputElement;
		const rawValue = input.value;
		const numeric = Number(rawValue);

		if (!/^\d+$/.test(rawValue) || numeric < spec.min || numeric > spec.max) {
			input.value = `${params[spec.key] ?? ''}`;
			return;
		}

		params[spec.key] = numeric;
	}
</script>

<div class="w-full justify-between py-0.5">
	<Tooltip content={$i18n.t(spec.tooltip)} placement="top-start" className="inline-tooltip">
		<UserSettingRow
			let:labelId
			className="w-full py-0.5"
			labelClassName="self-center font-normal underline decoration-dotted decoration-gray-400/70 underline-offset-4 dark:decoration-gray-500"
		>
			<span slot="label">
				{translatedLabel}
			</span>
			<button
				id={`${labelId}-control`}
				class="flex shrink-0 rounded-sm p-1 px-3 text-xs font-normal text-gray-900 outline-hidden transition dark:text-gray-100"
				type="button"
				onclick={toggleDefault}
			>
				<span class="ml-2 self-center">
					{isDefault ? $i18n.t('Default') : $i18n.t('Custom')}
				</span>
			</button>
		</UserSettingRow>
	</Tooltip>

	{#if !isDefault}
		<div class="mt-0.5 flex space-x-2">
			<div class="flex-1">
				{#if spec.strictIntRange}
					<input
						type="range"
						aria-label={translatedLabel}
						min={spec.min}
						max={spec.max}
						step={spec.rangeStep}
						value={params[spec.key]}
						oninput={handleStrictIntInput}
						onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
						class="h-2 w-full cursor-pointer appearance-none rounded-lg dark:bg-gray-700"
					/>
				{:else}
					<input
						type="range"
						aria-label={translatedLabel}
						min={spec.min}
						max={spec.max}
						step={spec.rangeStep}
						bind:value={params[spec.key]}
						onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
						class="h-2 w-full cursor-pointer appearance-none rounded-lg dark:bg-gray-700"
					/>
				{/if}
			</div>
			<div>
				{#if spec.strictIntRange}
					<input
						value={params[spec.key]}
						type="number"
						aria-label={translatedLabel}
						class="w-14 bg-transparent text-center"
						min={spec.min}
						max={spec.numberMax}
						step={spec.numberStep ?? 'any'}
						oninput={handleStrictIntInput}
						onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
					/>
				{:else}
					<input
						bind:value={params[spec.key]}
						onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
						type="number"
						aria-label={translatedLabel}
						class="w-14 bg-transparent text-center"
						min={spec.min}
						max={spec.numberMax}
						step={spec.numberStep ?? 'any'}
					/>
				{/if}
			</div>
		</div>
	{/if}
</div>
