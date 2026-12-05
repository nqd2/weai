import { it, expect } from 'vitest';
import { createValueResolver, normalizeTableColumns, resolveIconPath } from './renderHelpers';
import type { A2UISurfaceState } from './types';
it('reads the current binding context and numeric fallback for every render', () => {
	let value = '7';
	const resolver = createValueResolver(() => ({
		surface: { dataModel: { value } } as unknown as A2UISurfaceState
	}));
	expect(resolver.resolveNumber({ '@path': '/value' }, 3)).toBe(7);
	value = 'bad';
	expect(resolver.resolveNumber({ '@path': '/value' }, 3)).toBe(3);
	expect(resolver.resolveBoolean('false', true)).toBe(true);
});
it('ignores malformed columns and infers keys when a schema is absent', () => {
	expect(normalizeTableColumns([null, 'name', { key: 'id', sortable: false }], [])).toEqual([
		{ key: 'name', label: 'name', sortable: true },
		{ key: 'id', label: 'id', sortable: false, align: 'left', type: undefined }
	]);
	expect(normalizeTableColumns(undefined, [{ name: 'A' }])).toEqual([
		{ key: 'name', label: 'name', sortable: true }
	]);
	expect(resolveIconPath('never-an-svg')).toBe(resolveIconPath('sparkles'));
});
