import { render } from 'svelte/server';
import { readable } from 'svelte/store';
import { expect, it, vi } from 'vitest';
import ConfirmDialog from './ConfirmDialog.svelte';
import { activateConfirmDialog } from './activateConfirmDialog';
import { createFocusTrap } from 'focus-trap';

vi.mock('focus-trap', () => ({ createFocusTrap: vi.fn() }));

vi.mock('$lib/stores', async () => {
	const { readable } = await import('svelte/store');
	return { settings: readable({}), user: readable(null), config: readable({}) };
});

it('initializes a hidden dialog before its input draft reads the supplied value', () => {
	const context = new Map([['i18n', readable({ t: (key: string) => key })]]);
	const result = render(ConfirmDialog, { props: { show: false, inputValue: 'initial' }, context });
	expect(result.body).not.toContain('role="dialog"');
});

it('activates one trap per open and restores listeners and scroll on close and unmount', () => {
	const body = { style: { overflow: 'scroll' }, appendChild: vi.fn() };
	const windowTarget = new EventTarget();
	const element = { remove: vi.fn() } as unknown as HTMLDivElement;
	const trap = { activate: vi.fn(), deactivate: vi.fn() };
	vi.mocked(createFocusTrap).mockReturnValue(trap as unknown as ReturnType<typeof createFocusTrap>);
	vi.stubGlobal('window', windowTarget);
	vi.stubGlobal('document', { body });
	try {
		const onKeyDown = vi.fn();
		for (let count = 1; count <= 2; count++) {
			const dialog = activateConfirmDialog(element, onKeyDown);
			expect(trap.activate).toHaveBeenCalledTimes(count);
			expect(body.style.overflow).toBe('hidden');
			windowTarget.dispatchEvent(new Event('keydown'));
			expect(onKeyDown).toHaveBeenCalledTimes(count);
			dialog.destroy();
			windowTarget.dispatchEvent(new Event('keydown'));
			expect(onKeyDown).toHaveBeenCalledTimes(count);
			expect(trap.deactivate).toHaveBeenCalledTimes(count);
			expect(element.remove).toHaveBeenCalledTimes(count);
			expect(body.style.overflow).toBe('scroll');
		}
	} finally {
		vi.unstubAllGlobals();
	}
});
