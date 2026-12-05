<script lang="ts">
	import ArrowDownTray from '$lib/components/icons/ArrowDownTray.svelte';
	import PencilSquare from '$lib/components/icons/PencilSquare.svelte';
	import DocumentPage from '$lib/components/icons/DocumentPage.svelte';
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import DocumentProposalCard from './DocumentProposalCard.svelte';
	let {
		selected,
		previews,
		findText = $bindable(),
		replaceText = $bindable(),
		sheetName = $bindable(),
		cellAddress = $bindable(),
		cellValue = $bindable(),
		busy,
		loadingPreviews,
		inputClass,
		secondaryButtonClass,
		primaryButtonClass,
		statusBadgeMeta,
		describeOperation,
		propose,
		commit,
		retry,
		downloadCurrent,
		downloadPreview
	}: {
		selected: any;
		previews: any;
		findText: any;
		replaceText: any;
		sheetName: any;
		cellAddress: any;
		cellValue: any;
		busy: any;
		loadingPreviews: any;
		inputClass: any;
		secondaryButtonClass: any;
		primaryButtonClass: any;
		statusBadgeMeta: any;
		describeOperation: any;
		propose: any;
		commit: any;
		retry: any;
		downloadCurrent: any;
		downloadPreview: any;
	} = $props();
</script>

<section class="min-w-0">
	{#if selected}
		{@const syncBadge = selected.drive_file_id
			? statusBadgeMeta(selected.sync?.status || 'pending')
			: null}
		<div class="space-y-4">
			<!-- Selected Document Card -->
			<div
				class="rounded-xl border border-gray-200/80 bg-white/70 p-4 dark:border-white/[0.08] dark:bg-white/[0.02]"
			>
				<div class="flex flex-wrap items-start justify-between gap-3">
					<div class="flex min-w-0 flex-1 items-start gap-3">
						<div
							class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-gray-100/80 dark:bg-white/[0.08]"
						>
							<MaterialFileIcon filename={selected.filename} className="size-6" />
						</div>
						<div class="min-w-0 flex-1">
							<div class="flex flex-wrap items-center gap-2">
								<h2 class="min-w-0 break-words text-sm font-semibold text-gray-900 dark:text-white">
									{selected.filename}
								</h2>
								<span
									class="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-medium text-gray-600 dark:bg-white/[0.08] dark:text-gray-300"
								>
									Revision {selected.revision}
								</span>
							</div>
							<div
								class="mt-2 flex flex-wrap items-center gap-2 text-xs text-gray-500 dark:text-gray-400"
							>
								{#if selected.drive_file_id && syncBadge}
									<span
										class="rounded-full px-2 py-0.5 text-[11px] font-medium {syncBadge.className}"
									>
										Drive sync: {selected.sync?.status ? syncBadge.label : 'Not synced yet'}
									</span>
								{:else}
									<span
										class="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-medium text-gray-600 dark:bg-white/[0.06] dark:text-gray-300"
									>
										Local file
									</span>
									<span>Changes are saved here. Download a revision to share it.</span>
								{/if}
							</div>
						</div>
					</div>
					<button type="button" class={secondaryButtonClass} onclick={downloadCurrent}>
						<ArrowDownTray className="size-3.5" />
						<span>Download</span>
					</button>
				</div>
				{#if selected.sync?.error}
					<div
						class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
					>
						<span class="min-w-0 break-words">{selected.sync.error}</span>
						{#if selected.sync?.status === 'failed' && !selected.sync?.error?.includes('Drive conflict:') && !selected.sync?.error?.includes('no longer has edit access')}
							<button
								type="button"
								class="shrink-0 rounded-md border border-rose-500/30 bg-white/80 px-2.5 py-1 text-xs font-medium text-rose-700 transition hover:bg-white disabled:opacity-50 dark:bg-rose-500/20 dark:text-rose-200 dark:hover:bg-rose-500/30"
								onclick={retry}
								disabled={busy}
							>
								Retry sync
							</button>
						{/if}
					</div>
				{/if}
			</div>
			<!-- Propose an Edit Card -->
			{#if !selected.filename.toLowerCase().endsWith('.pdf')}
				<div
					class="rounded-xl border border-gray-200/80 bg-white/70 p-4 dark:border-white/[0.08] dark:bg-white/[0.02]"
				>
					<div class="flex items-center gap-2">
						<PencilSquare className="size-4 text-gray-500 dark:text-gray-400" />
						<h3 class="text-sm font-semibold text-gray-900 dark:text-white">Propose an edit</h3>
					</div>
					<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
						Every edit generates a preview diff first so you can review and approve before saving.
					</p>
					{#if selected.filename.toLowerCase().endsWith('.xlsx')}
						<div class="mt-3 grid gap-3 sm:grid-cols-3">
							<label class="min-w-0 text-xs">
								<span class="mb-1 block font-medium text-gray-600 dark:text-gray-300">
									Sheet name
								</span>
								<input
									class={inputClass}
									aria-label="Sheet name"
									placeholder="Sheet name"
									bind:value={sheetName}
								/>
							</label>
							<label class="min-w-0 text-xs">
								<span class="mb-1 block font-medium text-gray-600 dark:text-gray-300">
									Cell (e.g. B2)
								</span>
								<input
									class={inputClass}
									aria-label="Cell (e.g. B2)"
									placeholder="Cell (e.g. B2)"
									bind:value={cellAddress}
								/>
							</label>
							<label class="min-w-0 text-xs">
								<span class="mb-1 block font-medium text-gray-600 dark:text-gray-300">
									Value or formula
								</span>
								<input
									class={inputClass}
									aria-label="Value or formula"
									placeholder="Value or formula"
									bind:value={cellValue}
								/>
							</label>
						</div>
					{:else}
						<div class="mt-3 grid gap-3 sm:grid-cols-2">
							<label class="min-w-0 text-xs">
								<span class="mb-1 block font-medium text-gray-600 dark:text-gray-300"> Find </span>
								<input
									class={inputClass}
									aria-label="Find"
									placeholder="Exact text to find"
									bind:value={findText}
								/>
							</label>
							<label class="min-w-0 text-xs">
								<span class="mb-1 block font-medium text-gray-600 dark:text-gray-300">
									Replace with
								</span>
								<input
									class={inputClass}
									aria-label="Replace with"
									placeholder="Replacement text"
									bind:value={replaceText}
								/>
							</label>
						</div>
					{/if}
					<div class="mt-3 flex justify-end">
						<button
							type="button"
							class={primaryButtonClass}
							onclick={propose}
							disabled={busy ||
								(selected.filename.toLowerCase().endsWith('.xlsx')
									? !sheetName || !cellAddress
									: !findText)}
						>
							Create preview
						</button>
					</div>
				</div>
			{/if}
			<!-- Previews List -->
			<div>
				<div class="mb-2.5 flex items-center justify-between">
					<h3 class="text-sm font-semibold text-gray-900 dark:text-white">Previews</h3>
					{#if previews.length > 0}
						<span class="text-xs text-gray-500 dark:text-gray-400">
							{previews.length}
							{previews.length === 1 ? 'preview' : 'previews'}
						</span>
					{/if}
				</div>
				{#if loadingPreviews}
					<div
						class="rounded-xl border border-gray-200/80 bg-white/50 p-5 text-center text-xs text-gray-500 dark:border-white/[0.08] dark:bg-white/[0.02] dark:text-gray-400"
						role="status"
					>
						Loading previews…
					</div>
				{:else if previews.length === 0}
					<div
						class="rounded-xl border border-dashed border-gray-200 px-5 py-8 text-center dark:border-white/[0.1]"
					>
						<p class="text-xs font-medium text-gray-700 dark:text-gray-300">No previews yet</p>
						<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
							Propose an edit above or ask WeAI in chat to review changes before saving.
						</p>
					</div>
				{:else}
					<div class="space-y-3">
						{#each previews as preview (preview.id)}
							{@const badge = statusBadgeMeta(preview.status)}
							<DocumentProposalCard
								{selected}
								{busy}
								{secondaryButtonClass}
								{primaryButtonClass}
								{describeOperation}
								{commit}
								{downloadPreview}
								{preview}
								{badge}
							/>
						{/each}
					</div>
				{/if}
			</div>
		</div>
	{:else}
		<div
			class="flex min-h-[260px] flex-col items-center justify-center rounded-xl border border-dashed border-gray-200 bg-gray-50/40 p-8 text-center dark:border-white/[0.1] dark:bg-white/[0.01]"
		>
			<DocumentPage className="size-8 text-gray-400 dark:text-gray-500" />
			<p class="mt-3 text-sm font-medium text-gray-700 dark:text-gray-200">Select a document</p>
			<p class="mt-1 max-w-xs text-xs text-gray-500 dark:text-gray-400">
				Choose a file from the left to download revisions, propose edits, or review pending changes.
			</p>
		</div>
	{/if}
</section>
