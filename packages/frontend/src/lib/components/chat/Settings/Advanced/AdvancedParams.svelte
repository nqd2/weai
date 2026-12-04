<script lang="ts">
	import { config } from '$lib/stores';
	import CustomParams from './CustomParams.svelte';
	import ParamSliderRow from './ParamSliderRow.svelte';
	import ParamToggleRow from './ParamToggleRow.svelte';
	import {
		ADVANCED_PARAM_SPECS,
		DEFAULT_ADVANCED_PARAMS,
		type AdvancedParamSpec
	} from './advancedParamSpecs';

	interface Props {
		onChange?: (params: any) => void;
		onParamChange?: (key: string, value: unknown) => void;
		admin?: boolean;
		custom?: boolean;
		layout?: 'stack' | 'grid';
		params?: Record<string, any>;
	}

	let {
		onChange = () => {},
		onParamChange = () => {},
		admin = false,
		custom = false,
		layout = 'stack',
		params = $bindable({ ...DEFAULT_ADVANCED_PARAMS })
	}: Props = $props();

	$effect(() => {
		if (params) {
			onChange(params);
		}
	});

	const visibleSpecs = $derived<AdvancedParamSpec[]>(
		ADVANCED_PARAM_SPECS.filter((spec) => {
			if (spec.adminOnly && !admin) return false;
			if (spec.requiresFeature) {
				const features = $config?.features as Record<string, unknown> | undefined;
				if (!features?.[spec.requiresFeature]) return false;
			}
			return true;
		})
	);
</script>

<div
	class={layout === 'grid'
		? 'grid grid-cols-1 gap-x-5 gap-y-1 pb-safe-bottom text-xs text-gray-900 dark:text-gray-100 sm:grid-cols-2 lg:grid-cols-3'
		: 'space-y-1 pb-safe-bottom text-xs text-gray-900 dark:text-gray-100'}
>
	{#each visibleSpecs as spec (spec.key)}
		{#if spec.kind === 'slider'}
			<ParamSliderRow {spec} bind:params {onParamChange} />
		{:else}
			<ParamToggleRow {spec} bind:params {onParamChange} />
		{/if}
	{/each}

	{#if custom && admin}
		<CustomParams
			bind:value={params.custom_params}
			onChange={(value) => onParamChange('custom_params', value)}
		/>
	{/if}
</div>
