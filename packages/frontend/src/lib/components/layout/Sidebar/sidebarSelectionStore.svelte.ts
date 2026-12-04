import { get, writable } from 'svelte/store';

export function createSidebarSelection(getNav: () => HTMLElement | undefined) {
	const selectedChatIds = writable(new Set<string>());
	const selectionBusy = writable(false);
	let selectionAnchor: string | null = null;
	const chatSelection = {
		ids: selectedChatIds,
		busy: selectionBusy,
		setAnchor(id: string) {
			if (!get(selectionBusy)) selectionAnchor = id;
		},
		clear() {
			if (get(selectionBusy)) return;
			selectedChatIds.set(new Set());
			selectionAnchor = null;
		},
		select(id: string, shift = false) {
			if (get(selectionBusy)) return;
			const visible = [
				...new Set(
					Array.from(getNav()?.querySelectorAll<HTMLElement>('[data-sidebar-chat-id]') ?? [])
						.filter(
							(element) =>
								element.getClientRects().length > 0 &&
								element.dataset.sidebarChatReadonly !== 'true'
						)
						.map((element) => element.dataset.sidebarChatId!)
				)
			];
			const index = visible.indexOf(id);
			if (index < 0) return;
			const next = new Set([...get(selectedChatIds)].filter((id) => visible.includes(id)));
			const remove = next.has(id);
			const start = selectionAnchor === null ? -1 : visible.indexOf(selectionAnchor);
			if (shift && !remove && start >= 0) {
				for (const id of visible.slice(Math.min(start, index), Math.max(start, index) + 1)) {
					next.add(id);
				}
			} else if (remove) {
				next.delete(id);
			} else {
				next.add(id);
			}
			if (!shift || start < 0) selectionAnchor = id;
			selectedChatIds.set(next);
		}
	};
	return { selectedChatIds, selectionBusy, chatSelection };
}
