import { get } from 'svelte/store';
import { expect, it, vi } from 'vitest';
import { sidebarWidth } from '$lib/stores';
import { resizeSidebar } from './sidebarResize';

vi.mock('$lib/stores', async () => {
	const { writable } = await import('svelte/store');
	return { mobile: writable(false), sidebarWidth: writable(245) };
});

it('resizes for the captured pointer and releases selection and listeners when the handle disappears', () => {
	const handle = Object.assign(new EventTarget(), {
		hasPointerCapture: () => true,
		setPointerCapture: vi.fn(),
		releasePointerCapture: vi.fn()
	});
	const windowTarget = new EventTarget();
	const body = { style: { userSelect: 'text' } };
	const setItem = vi.fn();
	vi.stubGlobal('window', windowTarget);
	vi.stubGlobal('document', { body });
	vi.stubGlobal('localStorage', { setItem });
	const pointer = (type: string, pointerId: number, clientX: number) =>
		Object.assign(new Event(type, { cancelable: true }), { pointerId, clientX });
	try {
		sidebarWidth.set(245);
		const action = resizeSidebar(handle as unknown as HTMLElement);
		handle.dispatchEvent(pointer('pointerdown', 1, 200));
		windowTarget.dispatchEvent(pointer('pointermove', 2, 500));
		expect(get(sidebarWidth)).toBe(245);
		windowTarget.dispatchEvent(pointer('pointermove', 1, 500));
		expect(get(sidebarWidth)).toBe(480);
		expect(body.style.userSelect).toBe('none');
		windowTarget.dispatchEvent(pointer('pointerup', 1, 500));
		expect(setItem).toHaveBeenCalledWith('sidebarWidth', '480');
		handle.dispatchEvent(Object.assign(new Event('keydown'), { key: 'ArrowLeft' }));
		expect(get(sidebarWidth)).toBe(470);
		handle.dispatchEvent(pointer('pointerdown', 3, 500));
		action.destroy();
		windowTarget.dispatchEvent(pointer('pointermove', 3, 30));
		expect(get(sidebarWidth)).toBe(470);
		expect(body.style.userSelect).toBe('text');
		expect(handle.releasePointerCapture).toHaveBeenCalledWith(3);
	} finally {
		vi.unstubAllGlobals();
	}
});
