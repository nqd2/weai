<script lang="ts">
	import A2UIChart from '../A2UIChart.svelte';
	import { isPlainObject } from '../pointer';
	import type { A2UIChartDataset, A2UIComponentNode } from '../types';
	import { type NodeProps, createValueResolver } from '../renderHelpers';
	let { node, surface, scope, itemIndex }: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString, resolveNumber } = createValueResolver(() => ({
		surface,
		scope,
		itemIndex
	}));
	function normalizeChartProps(comp: A2UIComponentNode): {
		labels: string[];
		datasets: A2UIChartDataset[];
	} {
		const resolvedLabels = resolveProp(comp.labels);
		const resolvedDatasets = resolveProp(comp.datasets);
		if (Array.isArray(resolvedDatasets) && resolvedDatasets.length > 0) {
			return {
				labels: Array.isArray(resolvedLabels) ? resolvedLabels.map((l) => String(l ?? '')) : [],
				datasets: resolvedDatasets
					.filter((ds): ds is Record<string, unknown> => isPlainObject(ds))
					.map((ds) => ({
						label: ds.label !== undefined ? String(ds.label) : undefined,
						data: Array.isArray(ds.data) ? ds.data.map((v) => Number(v) || 0) : [],
						backgroundColor: ds.backgroundColor as string | string[] | undefined,
						borderColor: ds.borderColor as string | string[] | undefined,
						fill: typeof ds.fill === 'boolean' ? ds.fill : undefined
					}))
			};
		}
		// Shorthand data: { labels: [...], datasets: [...] } or [{ label: "Jan", value: 42 }, ...]
		const shorthandData = resolveProp(comp.data);
		if (
			isPlainObject(shorthandData) &&
			Array.isArray(shorthandData.datasets) &&
			shorthandData.datasets.length > 0
		) {
			const nestedLabels = Array.isArray(shorthandData.labels)
				? shorthandData.labels
				: Array.isArray(resolvedLabels)
					? resolvedLabels
					: [];
			return {
				labels: nestedLabels.map((l) => String(l ?? '')),
				datasets: shorthandData.datasets
					.filter((ds): ds is Record<string, unknown> => isPlainObject(ds))
					.map((ds) => ({
						label: ds.label !== undefined ? String(ds.label) : undefined,
						data: Array.isArray(ds.data) ? ds.data.map((v) => Number(v) || 0) : [],
						backgroundColor: ds.backgroundColor as string | string[] | undefined,
						borderColor: ds.borderColor as string | string[] | undefined,
						fill: typeof ds.fill === 'boolean' ? ds.fill : undefined
					}))
			};
		}
		if (Array.isArray(shorthandData) && shorthandData.length > 0) {
			const labels: string[] = [];
			const values: number[] = [];
			for (const item of shorthandData) {
				if (isPlainObject(item)) {
					labels.push(String(item.label ?? item.name ?? item.x ?? ''));
					values.push(Number(item.value ?? item.y ?? 0) || 0);
				} else {
					labels.push(String(labels.length + 1));
					values.push(Number(item) || 0);
				}
			}
			return {
				labels,
				datasets: [{ label: resolveString(comp.seriesLabel, 'Value'), data: values }]
			};
		}
		return { labels: [], datasets: [] };
	}
</script>

{#if node.component === 'Chart'}
	{@const chartData = normalizeChartProps(node)}
	{@const chartType = resolveString(node.chartType ?? node.type ?? node.variant, 'bar')}
	{@const chartTitle = resolveString(node.title, '')}
	{@const chartHeight = resolveNumber(node.height, 260)}
	{@const showLegend = node.showLegend !== false}
	{@const chartOptions = isPlainObject(node.options)
		? (resolveProp(node.options) as Record<string, unknown>)
		: {}}
	<A2UIChart
		{chartType}
		title={chartTitle}
		labels={chartData.labels}
		datasets={chartData.datasets}
		options={chartOptions}
		height={chartHeight}
		{showLegend}
	/>
{/if}
