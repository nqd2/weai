import { describe, expect, it, vi } from 'vitest';
import { flyAndScale } from './index';

describe('flyAndScale transition', () => {
	it('returns animated CSS transform + opacity config when motion is allowed', () => {
		const el = { style: {} } as Element;
		vi.stubGlobal('getComputedStyle', () => ({ transform: 'none' }));
		vi.stubGlobal('window', {
			matchMedia: vi.fn().mockReturnValue({ matches: false })
		});
		try {
			const config = flyAndScale(el, { x: -4, y: 8, start: 0.96, duration: 160 });
			expect(config.duration).toBe(160);
			const midCss = config.css?.(0.5, 0.5) ?? '';
			expect(midCss).toContain('translate3d(-2px, 4px, 0) scale(0.98)');
			expect(midCss).toContain('opacity:0.5');
		} finally {
			vi.unstubAllGlobals();
		}
	});

	it('respects prefers-reduced-motion by returning duration 0', () => {
		const el = { style: {} } as Element;
		vi.stubGlobal('window', {
			matchMedia: vi.fn().mockReturnValue({ matches: true })
		});
		try {
			const config = flyAndScale(el, { duration: 200 });
			expect(config.duration).toBe(0);
		} finally {
			vi.unstubAllGlobals();
		}
	});
});
