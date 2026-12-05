import { expect, it } from 'vitest';
import { cloneSnapshot } from './clone.svelte';

it('deep-clones objects without aliasing nested values or throwing on plain inputs', () => {
	const original = {
		params: { temperature: 0.7, tags: ['a', 'b'] },
		files: [{ id: 'f1', meta: { size: 12 } }]
	};
	const cloned = cloneSnapshot(original);
	expect(cloned).toEqual(original);
	cloned.params.tags.push('c');
	cloned.files[0].meta.size = 99;
	expect(original.params.tags).toEqual(['a', 'b']);
	expect(original.files[0].meta.size).toBe(12);
});
