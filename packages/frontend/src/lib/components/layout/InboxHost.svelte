<script lang="ts">
	import { onMount, onDestroy } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/stores';
	import { socket, user } from '$lib/stores';
	import { refreshInboxCount, setInboxCount } from '$lib/stores/inbox';
	import { inboxRequest, type InboxItem } from '$lib/apis/notifications/inbox';
	import InboxPanel from './InboxPanel.svelte';
	export let panel: InboxPanel | undefined = undefined;
	let alive = true;
	let timer: ReturnType<typeof setTimeout>;
	let connection: import('socket.io-client').Socket | null = null;
	const refresh = async () => {
		if (!alive) return;
		await refreshInboxCount();
		if (alive) panel?.refresh();
	};
	const changed = () => {
		clearTimeout(timer);
		timer = setTimeout(refresh, 150);
	};
	$: if ($socket !== connection) {
		connection?.off('notifications:changed', changed);
		connection?.off('connect', changed);
		connection = $socket;
		connection?.on('notifications:changed', changed);
		connection?.on('connect', changed);
	}
	export const close = () => {
		if (!$page.state.inbox) return;
		replaceState('', { ...$page.state, inbox: false, inboxUserId: undefined });
	};
	export const select = async (item: InboxItem) => {
		await inboxRequest<InboxItem>(`/${encodeURIComponent(item.id)}`, 'PATCH');
		if (!alive) return;
		panel?.refresh();
		void refresh();
	};
	onMount(() => {
		if ($page.state.inbox && $page.state.inboxUserId !== $user?.id)
			replaceState('', { ...$page.state, inbox: false, inboxUserId: undefined });
		void refresh();
	});
	onDestroy(() => {
		alive = false;
		clearTimeout(timer);
		connection?.off('notifications:changed', changed);
		connection?.off('connect', changed);
		setInboxCount(0);
	});
</script>

<svelte:window on:focus={changed} />
