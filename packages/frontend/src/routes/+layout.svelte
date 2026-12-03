<script lang="ts">
	import type { Snippet } from 'svelte';
	import { onMount, setContext } from 'svelte';
	import { Toaster } from 'svelte-sonner';
	import { beforeNavigate } from '$app/navigation';
	import { updated } from '$app/state';

	import '../tailwind.css';
	import '../app.css';
	import 'tippy.js/dist/tippy.css';

	import i18n from '$lib/i18n';
	import { WEAI_BASE_URL } from '$lib/constants';
	import { WEAI_NAME, config, settings, theme } from '$lib/stores';
	import { bootstrapApp } from '$lib/runtime/appBootstrap';
	import { unregisterServiceWorkers } from '$lib/runtime/socketBootstrap';
	import MfaManagement, { type MfaManagementFlow } from '$lib/components/auth/MfaManagement.svelte';
	import SyncStatsModal from '$lib/components/chat/Settings/SyncStatsModal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';

	let { children }: { children?: Snippet } = $props();

	let loaded = $state(false);
	let showRefresh = $state(false);
	let showSyncStatsModal = $state(false);
	let syncStatsEventData = $state<any>(null);
	let mfaManagement = $state<MfaManagementFlow | null>(null);

	setContext('i18n', i18n);
	setContext('showMfaManagement', (flow: MfaManagementFlow) => {
		mfaManagement = flow;
	});

	beforeNavigate(async ({ willUnload, to }) => {
		if (updated.current && !mfaManagement && !willUnload && to?.url) {
			await unregisterServiceWorkers();
			location.href = to.url.href;
		}
	});

	$effect(() => {
		if (typeof document === 'undefined') return;

		const highContrast = $settings?.highContrastMode ?? false;
		document.documentElement.classList.toggle('high-contrast', highContrast);

		const viewport = document.querySelector('meta[name="viewport"]') as HTMLMetaElement | null;
		if (viewport) {
			viewport.content = viewport.content.replace(
				/maximum-scale=[\d.]+/,
				`maximum-scale=${highContrast ? 5 : 1}`
			);
		}
	});

	onMount(() => {
		let cleanup: (() => void) | undefined;
		let disposed = false;

		void bootstrapApp({
			isMfaActive: () => Boolean(mfaManagement),
			translate: (key: string) => $i18n.t(key),
			setLoaded: (value: boolean) => {
				loaded = value;
			},
			getShowRefresh: () => showRefresh,
			setShowRefresh: (value: boolean) => {
				showRefresh = value;
			},
			onShowSyncStats: (eventData: any) => {
				if (eventData !== null) {
					syncStatsEventData = eventData;
				}
				showSyncStatsModal = true;
			}
		}).then((fn) => {
			if (disposed) {
				fn();
			} else {
				cleanup = fn;
			}
		});

		return () => {
			disposed = true;
			cleanup?.();
		};
	});

	const resolvedToasterTheme = $derived(
		$theme.includes('dark')
			? 'dark'
			: $theme === 'system'
				? typeof window !== 'undefined' && window.matchMedia('(prefers-color-scheme: dark)').matches
					? 'dark'
					: 'light'
				: 'light'
	);
</script>

<svelte:head>
	<title>{$WEAI_NAME}</title>
	<link crossorigin="anonymous" rel="icon" href="{WEAI_BASE_URL}/static/favicon.png" />

	<meta name="apple-mobile-web-app-title" content={$WEAI_NAME} />
	<meta name="description" content={$WEAI_NAME} />
	<link
		rel="search"
		type="application/opensearchdescription+xml"
		title={$WEAI_NAME}
		href="/opensearch.xml"
		crossorigin="use-credentials"
	/>
</svelte:head>

<a
	href="#main-content"
	class="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-[9999] focus:rounded-lg focus:bg-white focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-gray-900 focus:shadow-lg dark:focus:bg-gray-800 dark:focus:text-gray-100"
>
	{$i18n.t('Skip to main content')}
</a>

{#if showRefresh}
	<div class=" py-5">
		<Spinner variant="brand" size="page" />
	</div>
{/if}

{#if loaded}
	<div class="flex h-dvh w-full overflow-hidden">
		<div class="min-w-0 flex-1">
			{#if mfaManagement}
				<MfaManagement flow={mfaManagement} onClose={() => (mfaManagement = null)} />
			{:else}
				{@render children?.()}
			{/if}
		</div>
	</div>
{/if}

{#if $config?.features.enable_community_sharing}
	<SyncStatsModal bind:show={showSyncStatsModal} eventData={syncStatsEventData} />
{/if}

<div aria-live="polite">
	<Toaster
		theme={resolvedToasterTheme}
		richColors
		position="top-right"
		closeButton
		toastOptions={{
			classes: {
				closeButton:
					'!bg-white/80 !text-gray-500 !border-gray-200 hover:!bg-gray-50 hover:!text-gray-700 dark:!bg-gray-850 dark:!text-gray-400 dark:!border-gray-700 dark:hover:!bg-gray-800 dark:hover:!text-gray-200'
			}
		}}
	/>
</div>
