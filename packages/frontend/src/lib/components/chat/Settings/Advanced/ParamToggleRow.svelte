<script lang="ts">
	import type { i18n as i18nType } from 'i18next';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import Switch from '$lib/components/common/Switch.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import UserSettingRow from '../UserSettingRow.svelte';
	import type { ToggleParamSpec } from './advancedParamSpecs';

	interface Props {
		spec: ToggleParamSpec;
		params: Record<string, any>;
		onParamChange: (key: string, value: unknown) => void;
	}

	let { spec, params = $bindable(), onParamChange }: Props = $props();

	const i18n = getContext<Writable<i18nType>>('i18n');

	const currentValue = $derived(params?.[spec.key] ?? null);
	const translatedLabel = $derived($i18n.t(spec.label));

	const buttonLabel = $derived.by(() => {
		if (spec.kind === 'cycle') {
			const match = spec.options.find((opt) => opt.value === currentValue);
			return $i18n.t(match?.label ?? 'Default');
		}
		if (spec.kind === 'tag-pair') {
			if (currentValue === null) return $i18n.t('Default');
			if (currentValue === true) return $i18n.t('Enabled');
			if (currentValue === false) return $i18n.t('Disabled');
			return $i18n.t('Custom');
		}
		return currentValue === null ? $i18n.t('Default') : $i18n.t('Custom');
	});

	const showTagInputs = $derived(
		spec.kind === 'tag-pair' &&
			![true, false, null].includes(currentValue) &&
			Array.isArray(currentValue) &&
			currentValue.length === 2
	);

	function handleToggleClick() {
		if (spec.kind === 'cycle') {
			const idx = spec.options.findIndex((opt) => opt.value === currentValue);
			const nextOption = spec.options[(idx + 1) % spec.options.length];
			params[spec.key] = nextOption.value;
		} else if (spec.kind === 'tag-pair') {
			if (currentValue === null) {
				params[spec.key] = ['', ''];
			} else if (Array.isArray(currentValue) && currentValue.length === 2) {
				params[spec.key] = true;
			} else if (currentValue !== false) {
				params[spec.key] = false;
			} else {
				params[spec.key] = null;
			}
		} else {
			params[spec.key] = currentValue === null ? spec.defaultCustomValue : null;
		}
		onParamChange(spec.key, params[spec.key]);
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
				onclick={handleToggleClick}
			>
				<span class="ml-2 self-center">{buttonLabel}</span>
			</button>
		</UserSettingRow>
	</Tooltip>

	{#if spec.kind === 'switch' && currentValue !== null}
		<UserSettingRow let:labelId className="mt-1">
			<span slot="label">
				{params[spec.key] ? $i18n.t('Enabled') : $i18n.t('Disabled')}
			</span>
			<div class="pr-2">
				<Switch
					ariaLabelledbyId={labelId}
					bind:state={params[spec.key]}
					onChange={(event) => onParamChange(spec.key, event.detail)}
					ariaLabel={translatedLabel}
				/>
			</div>
		</UserSettingRow>
	{:else if spec.kind === 'number' && currentValue !== null}
		<div class="mt-0.5 flex space-x-2">
			<div class="flex-1">
				<input
					class="w-full bg-transparent text-sm font-normal text-gray-900 outline-hidden outline-none dark:text-gray-100"
					type="number"
					aria-label={translatedLabel}
					placeholder={$i18n.t(spec.placeholder)}
					bind:value={params[spec.key]}
					onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
					autocomplete="off"
					min={spec.min}
					step={spec.step}
				/>
			</div>
		</div>
	{:else if spec.kind === 'text' && currentValue !== null}
		<div class="mt-0.5 flex space-x-2">
			<div class="flex-1">
				<input
					class="w-full bg-transparent text-sm font-normal text-gray-900 outline-hidden outline-none dark:text-gray-100"
					type="text"
					aria-label={translatedLabel}
					placeholder={$i18n.t(spec.placeholder)}
					bind:value={params[spec.key]}
					onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
					autocomplete="off"
				/>
			</div>
		</div>
	{:else if showTagInputs && spec.kind === 'tag-pair'}
		<div class="mt-0.5 flex space-x-2">
			<div class="flex-1">
				<input
					class="w-full bg-transparent text-sm font-normal text-gray-900 outline-hidden outline-none dark:text-gray-100"
					type="text"
					aria-label={$i18n.t(spec.startPlaceholder)}
					placeholder={$i18n.t(spec.startPlaceholder)}
					bind:value={params[spec.key][0]}
					onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
					autocomplete="off"
				/>
			</div>
			<div class="flex-1">
				<input
					class="w-full bg-transparent text-sm font-normal text-gray-900 outline-hidden outline-none dark:text-gray-100"
					type="text"
					aria-label={$i18n.t(spec.endPlaceholder)}
					placeholder={$i18n.t(spec.endPlaceholder)}
					bind:value={params[spec.key][1]}
					onchange={() => onParamChange(spec.key, params[spec.key] ?? null)}
					autocomplete="off"
				/>
			</div>
		</div>
	{/if}
</div>
