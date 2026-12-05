import Sortable from 'sortablejs';

export function useSortableList(
	node: HTMLElement,
	onUpdate: (event: Sortable.SortableEvent) => void
) {
	const sortable = new Sortable(node, { animation: 150, handle: '.model-item-handle', onUpdate });
	return { destroy: () => sortable.destroy() };
}
