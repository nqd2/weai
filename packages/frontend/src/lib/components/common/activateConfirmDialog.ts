import { createFocusTrap } from 'focus-trap';

/** The dialog's DOM lifetime owns its portal, focus trap, and global listeners. */
export function activateConfirmDialog(
	element: HTMLDivElement,
	onKeyDown: (event: KeyboardEvent) => void
) {
	let returnFocusTarget: HTMLElement | null = null;
	const onFocusOutside = (event: FocusEvent) => {
		const target = event.target;
		if (
			target instanceof HTMLElement &&
			!element.contains(target) &&
			!target.closest('[role="menu"], [role="listbox"]')
		) {
			returnFocusTarget = target;
		}
	};
	document.body.appendChild(element);
	const trap = createFocusTrap(element, {
		setReturnFocus: (previous) =>
			previous.isConnected ? previous : (returnFocusTarget ?? previous)
	});
	trap.activate();
	const previousOverflow = document.body.style.overflow;
	document.body.style.overflow = 'hidden';
	window.addEventListener('keydown', onKeyDown);
	window.addEventListener('focusin', onFocusOutside, true);
	return {
		destroy() {
			window.removeEventListener('keydown', onKeyDown);
			window.removeEventListener('focusin', onFocusOutside, true);
			document.body.style.overflow = previousOverflow;
			trap.deactivate();
			element.remove();
		}
	};
}
