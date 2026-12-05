import { get } from 'svelte/store';
import { mobile, sidebarWidth } from '$lib/stores';

export const MIN_WIDTH = 220;
export const MAX_WIDTH = 480;

export function clampSidebarWidth(width: number) {
	return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, width));
}

export function resizeSidebar(handle: HTMLElement) {
	let pointer: { id: number; x: number; width: number; userSelect: string } | null = null;
	function start(event: PointerEvent) {
		if (get(mobile) || pointer) return;
		event.preventDefault();
		pointer = {
			id: event.pointerId,
			x: event.clientX,
			width: get(sidebarWidth) ?? 245,
			userSelect: document.body.style.userSelect
		};
		handle.setPointerCapture?.(pointer.id);
		document.body.style.userSelect = 'none';
	}
	function move(event: PointerEvent) {
		if (!pointer || event.pointerId !== pointer.id) return;
		sidebarWidth.set(clampSidebarWidth(pointer.width + event.clientX - pointer.x));
	}
	function release() {
		if (!pointer) return;
		if (handle.hasPointerCapture?.(pointer.id)) handle.releasePointerCapture(pointer.id);
		document.body.style.userSelect = pointer.userSelect;
		pointer = null;
	}
	function finish(event: PointerEvent) {
		if (!pointer || event.pointerId !== pointer.id) return;
		release();
		localStorage.setItem('sidebarWidth', String(get(sidebarWidth)));
	}
	function keydown(event: KeyboardEvent) {
		if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
		event.preventDefault();
		const delta = event.key === 'ArrowLeft' ? -10 : 10;
		sidebarWidth.set(clampSidebarWidth((get(sidebarWidth) ?? 245) + delta));
		localStorage.setItem('sidebarWidth', String(get(sidebarWidth)));
	}
	handle.addEventListener('pointerdown', start);
	handle.addEventListener('keydown', keydown);
	window.addEventListener('pointermove', move);
	window.addEventListener('pointerup', finish);
	window.addEventListener('pointercancel', finish);
	return {
		destroy() {
			release();
			handle.removeEventListener('pointerdown', start);
			handle.removeEventListener('keydown', keydown);
			window.removeEventListener('pointermove', move);
			window.removeEventListener('pointerup', finish);
			window.removeEventListener('pointercancel', finish);
		}
	};
}
