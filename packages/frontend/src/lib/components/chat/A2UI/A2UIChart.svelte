<script lang="ts">
	import type { A2UIChartDataset } from './types';

	interface Props {
		chartType?: string;
		title?: string;
		labels?: string[];
		datasets?: A2UIChartDataset[];
		options?: Record<string, unknown>;
		height?: number;
		showLegend?: boolean;
	}

	let {
		chartType = 'bar',
		title = '',
		labels = [],
		datasets = [],
		options = {},
		height = 260,
		showLegend = true
	}: Props = $props();

	const PALETTE = [
		'#2563eb',
		'#10b981',
		'#f59e0b',
		'#ef4444',
		'#8b5cf6',
		'#06b6d4',
		'#ec4899',
		'#84cc16'
	];

	let containerEl = $state<HTMLDivElement | null>(null);
	let canvasEl = $state<HTMLCanvasElement | null>(null);
	let isDark = $state(false);
	let isVisible = $state(true);
	let loadError = $state<string | null>(null);
	let chartInstance: any = null;
	let chartModuleCtor: any = null;

	const normalizedType = $derived.by(() => {
		const raw = String(chartType || 'bar').toLowerCase().trim();
		if (raw === 'area') return 'line';
		if (raw === 'bar' || raw === 'line' || raw === 'pie' || raw === 'doughnut') {
			return raw;
		}
		return 'bar';
	});

	const isArea = $derived(String(chartType || '').toLowerCase().trim() === 'area');
	const isRadial = $derived(normalizedType === 'pie' || normalizedType === 'doughnut');
	const hasData = $derived(
		Array.isArray(datasets) &&
			datasets.some((ds) => Array.isArray(ds?.data) && ds.data.length > 0)
	);

	function hexToRgba(color: string, alpha: number): string {
		if (!color.startsWith('#') || (color.length !== 7 && color.length !== 4)) {
			return color;
		}
		let hex = color.slice(1);
		if (hex.length === 3) {
			hex = hex
				.split('')
				.map((c) => c + c)
				.join('');
		}
		const r = parseInt(hex.slice(0, 2), 16);
		const g = parseInt(hex.slice(2, 4), 16);
		const b = parseInt(hex.slice(4, 6), 16);
		return `rgba(${r}, ${g}, ${b}, ${alpha})`;
	}

	// Track dark mode class on <html>
	$effect(() => {
		if (typeof document === 'undefined') return;
		const root = document.documentElement;
		isDark = root.classList.contains('dark');

		const observer = new MutationObserver(() => {
			isDark = root.classList.contains('dark');
		});
		observer.observe(root, { attributes: true, attributeFilter: ['class'] });

		return () => {
			observer.disconnect();
		};
	});

	// Track visibility (content-visibility: auto in .message-virtualized) and container resize
	$effect(() => {
		if (!containerEl) return;

		let intersectionObserver: IntersectionObserver | null = null;
		let resizeObserver: ResizeObserver | null = null;

		if (typeof IntersectionObserver !== 'undefined') {
			intersectionObserver = new IntersectionObserver(
				(entries) => {
					const entry = entries[0];
					if (!entry) return;
					const visibleNow = entry.isIntersecting;
					isVisible = visibleNow;
					if (visibleNow && chartInstance) {
						chartInstance.resize();
					}
				},
				{ rootMargin: '120px' }
			);
			intersectionObserver.observe(containerEl);
		}

		if (typeof ResizeObserver !== 'undefined') {
			resizeObserver = new ResizeObserver(() => {
				if (chartInstance && isVisible) {
					chartInstance.resize();
				}
			});
			resizeObserver.observe(containerEl);
		}

		return () => {
			intersectionObserver?.disconnect();
			resizeObserver?.disconnect();
		};
	});

	// Render / update Chart.js lazily
	$effect(() => {
		const canvas = canvasEl;
		const visible = isVisible;
		const dark = isDark;
		const type = normalizedType;
		const area = isArea;
		const radial = isRadial;
		const currentLabels = Array.isArray(labels) ? [...labels] : [];
		const currentDatasets = Array.isArray(datasets) ? datasets : [];
		const legendVisible = showLegend;
		const extraOptions = options && typeof options === 'object' ? options : {};

		if (!canvas || !hasData || !visible) {
			return;
		}

		let cancelled = false;

		const renderChart = async () => {
			try {
				if (!chartModuleCtor) {
					const mod = await import('chart.js/auto');
					chartModuleCtor = mod.default;
				}
				if (cancelled || !canvas) return;

				if (chartInstance) {
					chartInstance.destroy();
					chartInstance = null;
				}

				const textColor = dark ? '#d1d5db' : '#374151';
				const mutedColor = dark ? '#9ca3af' : '#6b7280';
				const gridColor = dark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(17, 24, 39, 0.08)';
				const tooltipBg = dark ? 'rgba(17, 24, 39, 0.94)' : 'rgba(17, 24, 39, 0.92)';

				const preparedDatasets = currentDatasets.map((ds, idx) => {
					const baseColor = PALETTE[idx % PALETTE.length];
					if (radial) {
						const sliceColors =
							ds.backgroundColor ??
							(ds.data || []).map((_, i) => PALETTE[i % PALETTE.length]);
						return {
							label: ds.label ?? `Series ${idx + 1}`,
							data: (ds.data || []).map((v) => Number(v) || 0),
							backgroundColor: sliceColors,
							borderColor: ds.borderColor ?? (dark ? '#111827' : '#ffffff'),
							borderWidth: 2
						};
					}

					const fillEnabled = area || Boolean(ds.fill);
					const strokeColor =
						typeof ds.borderColor === 'string' ? ds.borderColor : baseColor;
					const fillColor =
						ds.backgroundColor ??
						(type === 'line'
							? hexToRgba(strokeColor, fillEnabled ? (dark ? 0.28 : 0.18) : 0.1)
							: hexToRgba(strokeColor, dark ? 0.85 : 0.88));

					return {
						label: ds.label ?? `Series ${idx + 1}`,
						data: (ds.data || []).map((v) => Number(v) || 0),
						backgroundColor: fillColor,
						borderColor: strokeColor,
						borderWidth: type === 'line' ? 2 : 0,
						borderRadius: type === 'bar' ? 4 : 0,
						fill: fillEnabled,
						tension: type === 'line' ? 0.3 : 0,
						pointRadius: type === 'line' ? 3 : 0,
						pointHoverRadius: type === 'line' ? 5 : 0
					};
				});

				const baseOptions: Record<string, unknown> = {
					responsive: true,
					maintainAspectRatio: false,
					animation: { duration: 250 },
					plugins: {
						legend: {
							display: legendVisible && (radial || preparedDatasets.length > 1),
							position: radial ? 'bottom' : 'top',
							labels: {
								color: textColor,
								usePointStyle: true,
								boxWidth: 8,
								padding: 12,
								font: { size: 12 }
							}
						},
						tooltip: {
							backgroundColor: tooltipBg,
							titleColor: '#f9fafb',
							bodyColor: '#e5e7eb',
							borderColor: 'rgba(255, 255, 255, 0.12)',
							borderWidth: 1,
							padding: 10
						}
					},
					...(radial
						? {}
						: {
								scales: {
									x: {
										grid: { display: false },
										ticks: { color: mutedColor, font: { size: 11 } },
										border: { color: gridColor }
									},
									y: {
										grid: { color: gridColor },
										ticks: { color: mutedColor, font: { size: 11 } },
										border: { display: false }
									}
								}
							})
				};

				chartInstance = new chartModuleCtor(canvas, {
					type,
					data: {
						labels: currentLabels,
						datasets: preparedDatasets
					},
					options: {
						...baseOptions,
						...extraOptions
					}
				});
				loadError = null;
			} catch (err) {
				if (!cancelled) {
					loadError = err instanceof Error ? err.message : 'Unable to render chart';
				}
			}
		};

		renderChart();

		return () => {
			cancelled = true;
			if (chartInstance) {
				chartInstance.destroy();
				chartInstance = null;
			}
		};
	});
</script>

<div
	bind:this={containerEl}
	class="w-full rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/70 dark:bg-white/[0.02] p-3.5"
>
	{#if title}
		<div class="mb-2.5 text-sm font-medium text-gray-800 dark:text-gray-100">{title}</div>
	{/if}

	{#if loadError}
		<div
			class="flex items-center justify-center rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] p-6 text-xs text-gray-500 dark:text-gray-400"
		>
			{loadError}
		</div>
	{:else if !hasData}
		<div
			class="flex items-center justify-center rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] p-6 text-xs text-gray-500 dark:text-gray-400"
		>
			No chart data available
		</div>
	{:else}
		<div class="relative w-full" style={`height: ${Math.max(140, Math.min(height, 640))}px`}>
			<canvas bind:this={canvasEl}></canvas>
		</div>
	{/if}
</div>
