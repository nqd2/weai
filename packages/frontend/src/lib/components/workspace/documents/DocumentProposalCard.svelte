<script lang="ts">
	import ArrowDownTray from '$lib/components/icons/ArrowDownTray.svelte';
	import CheckCircle from '$lib/components/icons/CheckCircle.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	let {
		selected,
		busy,
		secondaryButtonClass,
		primaryButtonClass,
		describeOperation,
		commit,
		downloadPreview,
		preview,
		badge
	}: {
		selected: any;
		busy: any;
		secondaryButtonClass: any;
		primaryButtonClass: any;
		describeOperation: any;
		commit: any;
		downloadPreview: any;
		preview: any;
		badge: any;
	} = $props();
</script>

<div
	class="rounded-xl border border-gray-200/80 bg-white/70 p-4 dark:border-white/[0.08] dark:bg-white/[0.02]"
>
	<div class="flex flex-wrap items-center justify-between gap-2">
		<span
			class="inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-medium {badge.className}"
		>
			{badge.label}
		</span>
		<span class="text-[11px] text-gray-500 dark:text-gray-400">
			Base revision {preview.base_revision}
		</span>
	</div>
	{#if Array.isArray(preview.operations) && preview.operations.length > 0}
		<ul class="mt-2.5 space-y-1 text-xs text-gray-700 dark:text-gray-200">
			{#each preview.operations as op}
				<li class="flex items-start gap-2">
					<span class="mt-1.5 size-1.5 shrink-0 rounded-full bg-gray-400 dark:bg-gray-500"></span>
					<span class="min-w-0 break-words">{describeOperation(op)}</span>
				</li>
			{/each}
		</ul>
	{/if}
	{#if preview.diff}
		<pre
			class="mt-3 max-h-64 overflow-auto rounded-lg border border-gray-200/80 bg-gray-50 p-3 font-mono text-[11px] leading-relaxed text-gray-800 dark:border-white/[0.06] dark:bg-black/30 dark:text-gray-200">{preview.diff}</pre>
	{/if}
	{#if preview.error}
		<p
			class="mt-2.5 rounded-lg border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
		>
			{preview.error}
		</p>
	{/if}
	{#if preview.status === 'ready' && preview.base_revision !== selected.revision}
		<p
			class="mt-2.5 rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300"
		>
			This preview is based on an older revision. Create a new preview before saving.
		</p>
	{/if}
	<div class="mt-3 flex flex-wrap items-center justify-between gap-2 pt-1">
		<div class="flex flex-wrap items-center gap-2">
			{#if preview.status === 'ready'}
				<button
					type="button"
					class={primaryButtonClass}
					onclick={() => commit(preview)}
					disabled={busy || preview.base_revision !== selected.revision}
				>
					<CheckCircle className="size-3.5" />
					<span>Confirm and commit</span>
				</button>
			{/if}
			{#if preview.status === 'ready' || preview.status === 'committed'}
				<button
					type="button"
					class={secondaryButtonClass}
					onclick={() => downloadPreview(preview.id)}
				>
					<ArrowDownTray className="size-3.5" />
					<span>Download preview</span>
				</button>
			{/if}
		</div>
		{#if Array.isArray(preview.operations) && preview.operations.length > 0}
			<details class="group text-[11px] text-gray-500 dark:text-gray-400">
				<summary
					class="inline-flex cursor-pointer list-none items-center gap-1 hover:text-gray-800 dark:hover:text-gray-200"
				>
					<span>Technical details</span>
					<ChevronDown className="size-3 transition-transform group-open:rotate-180" />
				</summary>
				<pre
					class="mt-2 max-h-48 overflow-auto rounded-lg border border-gray-200/80 bg-gray-50 p-2.5 font-mono text-[11px] text-gray-600 dark:border-white/[0.06] dark:bg-black/30 dark:text-gray-300">{JSON.stringify(
						preview.operations,
						null,
						2
					)}</pre>
			</details>
		{/if}
	</div>
</div>
