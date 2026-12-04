import { autoUpdate, computePosition, flip, offset, shift, size } from '@floating-ui/dom';

export const usePortal = (
	node: HTMLElement,
	options: () => {
		trigger: HTMLElement;
		placement: 'top' | 'bottom' | 'auto';
		align: 'start' | 'end';
	}
) => {
	document.body.appendChild(node);
	const panel = node.firstElementChild as HTMLElement;
	const cleanup = autoUpdate(options().trigger, node, () => {
		// Let flip measure the full list after content or viewport changes.
		panel.style.maxHeight = '';
		const { trigger, placement, align } = options();
		computePosition(trigger, node, {
			strategy: 'fixed',
			placement: `${placement === 'auto' ? 'bottom' : placement}-${align}`,
			middleware: [
				offset(2),
				placement === 'auto' && flip({ padding: 8, crossAxis: false }),
				shift({ padding: 8 }),
				size({
					padding: 8,
					apply({ availableHeight, availableWidth }) {
						panel.style.maxHeight = `${Math.max(0, availableHeight)}px`;
						panel.style.maxWidth = `${Math.max(0, availableWidth)}px`;
					}
				})
			]
		}).then(({ x, y }) => {
			node.style.left = `${x}px`;
			node.style.top = `${y}px`;
		});
	});

	return {
		destroy() {
			cleanup();
			node.remove();
		}
	};
};
