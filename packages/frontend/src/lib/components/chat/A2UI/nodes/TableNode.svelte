<script lang="ts">
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import { isPlainObject } from '../pointer';
	import type { A2UIComponentNode } from '../types';
	import { type NodeProps, createValueResolver, normalizeTableColumns } from '../renderHelpers';
	let { node, surface, scope, itemIndex }: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString } = createValueResolver(() => ({ surface, scope, itemIndex }));
	let tableSearch = $state('');
	let tableSortKey = $state<string | null>(null);
	let tableSortDir = $state<'asc' | 'desc'>('asc');
	function normalizeTableRows(comp: A2UIComponentNode): Record<string, unknown>[] {
		const rawRows = resolveProp(comp.rows ?? comp.data);
		if (!Array.isArray(rawRows)) return [];
		return rawRows.map((row) => {
			if (isPlainObject(row)) return row;
			if (Array.isArray(row)) {
				const mapped: Record<string, unknown> = {};
				row.forEach((cell, i) => {
					mapped[String(i)] = cell;
				});
				return mapped;
			}
			return { value: row };
		});
	}
	function toggleTableSort(key: string) {
		if (tableSortKey === key) {
			tableSortDir = tableSortDir === 'asc' ? 'desc' : 'asc';
		} else {
			tableSortKey = key;
			tableSortDir = 'asc';
		}
	}
</script>

{#if node.component === 'Table'}
	{@const rawRows = normalizeTableRows(node)}
	{@const columns = normalizeTableColumns(resolveProp(node.columns), rawRows)}
	{@const tableTitle = resolveString(node.title, '')}
	{@const searchable =
		node.searchable === true || (node.searchable !== false && rawRows.length > 5)}
	{@const filteredRows = (() => {
		const q = tableSearch.trim().toLowerCase();
		const base = q
			? rawRows.filter((row) =>
					columns.some((col) =>
						String(row[col.key] ?? '')
							.toLowerCase()
							.includes(q)
					)
				)
			: rawRows;
		if (!tableSortKey) return base;
		const key = tableSortKey;
		const dir = tableSortDir === 'asc' ? 1 : -1;
		return [...base].sort((a, b) => {
			const av = a[key];
			const bv = b[key];
			const an = typeof av === 'number' ? av : Number(av);
			const bn = typeof bv === 'number' ? bv : Number(bv);
			if (Number.isFinite(an) && Number.isFinite(bn) && av !== '' && bv !== '') {
				return (an - bn) * dir;
			}
			return String(av ?? '').localeCompare(String(bv ?? '')) * dir;
		});
	})()}
	<div
		class="w-full overflow-hidden rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/70 dark:bg-white/[0.02]"
	>
		{#if tableTitle || searchable}
			<div
				class="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200/80 dark:border-white/[0.08] px-3.5 py-2.5"
			>
				{#if tableTitle}
					<div class="text-sm font-medium text-gray-800 dark:text-gray-100">{tableTitle}</div>
				{/if}
				{#if searchable}
					<input
						type="search"
						value={tableSearch}
						oninput={(e) => (tableSearch = (e.currentTarget as HTMLInputElement).value)}
						placeholder="Filter rows..."
						class="w-full sm:w-52 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs text-gray-800 placeholder-gray-400 focus:border-blue-500 focus:outline-none dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
					/>
				{/if}
			</div>
		{/if}
		<div class="overflow-x-auto">
			<table class="w-full border-collapse text-left text-xs">
				<thead>
					<tr
						class="border-b border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02]"
					>
						{#each columns as col (col.key)}
							{@const colLabel = resolveString(col.label, col.key)}
							{@const alignClass =
								col.align === 'right'
									? 'text-right'
									: col.align === 'center'
										? 'text-center'
										: 'text-left'}
							<th
								class={`px-3 py-2 font-semibold text-gray-600 dark:text-gray-300 whitespace-nowrap ${alignClass}`}
							>
								{#if col.sortable !== false}
									<button
										type="button"
										onclick={() => toggleTableSort(col.key)}
										class="inline-flex items-center gap-1 hover:text-gray-900 dark:hover:text-white transition"
									>
										<span>{colLabel}</span>
										{#if tableSortKey === col.key}
											<span class="text-[10px]">{tableSortDir === 'asc' ? '▲' : '▼'}</span>
										{/if}
									</button>
								{:else}
									{colLabel}
								{/if}
							</th>
						{/each}
					</tr>
				</thead>
				<tbody class="divide-y divide-gray-200/70 dark:divide-white/[0.06]">
					{#if filteredRows.length === 0}
						<tr>
							<td
								colspan={Math.max(columns.length, 1)}
								class="px-3 py-5 text-center text-xs text-gray-500 dark:text-gray-400"
							>
								No matching rows
							</td>
						</tr>
					{:else}
						{#each filteredRows as row, rIdx (rIdx)}
							<tr class="hover:bg-gray-50/70 dark:hover:bg-white/[0.02] transition-colors">
								{#each columns as col (col.key)}
									{@const cellVal = row[col.key]}
									{@const alignClass =
										col.align === 'right'
											? 'text-right tabular-nums'
											: col.align === 'center'
												? 'text-center'
												: 'text-left'}
									<td
										class={`px-3 py-2 whitespace-nowrap text-gray-800 dark:text-gray-200 ${alignClass}`}
									>
										{#if col.type === 'file' && typeof cellVal === 'string' && cellVal}
											<span class="inline-flex items-center gap-1.5">
												<MaterialFileIcon filename={cellVal} className="size-4" />
												<span>{cellVal}</span>
											</span>
										{:else}
											{cellVal === null || cellVal === undefined ? '—' : String(cellVal)}
										{/if}
									</td>
								{/each}
							</tr>
						{/each}
					{/if}
				</tbody>
			</table>
		</div>
	</div>
{/if}
