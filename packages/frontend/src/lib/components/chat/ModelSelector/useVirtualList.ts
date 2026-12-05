export const ITEM_HEIGHT = 32;
const OVERSCAN = 10;

export const trackListViewport = (node: HTMLElement, onHeight: (height: number) => void) => {
	const updateHeight = () => {
		onHeight(node.clientHeight || 288);
	};

	updateHeight();

	if (!('ResizeObserver' in window)) {
		return { destroy() {} };
	}

	const observer = new ResizeObserver(updateHeight);
	observer.observe(node);

	return {
		destroy() {
			observer.disconnect();
		}
	};
};

export function listWindow(count: number, scrollTop: number, viewportHeight: number) {
	return {
		visibleStart: Math.max(0, Math.floor(scrollTop / ITEM_HEIGHT) - OVERSCAN),
		visibleEnd: Math.min(count, Math.ceil((scrollTop + viewportHeight) / ITEM_HEIGHT) + OVERSCAN)
	};
}

export function selectedScrollTop(index: number) {
	return Math.max(0, index * ITEM_HEIGHT - 128 + ITEM_HEIGHT / 2);
}
