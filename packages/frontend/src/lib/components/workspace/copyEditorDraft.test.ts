import { expect, it } from 'vitest';
import { copyEditorDraft } from './copyEditorDraft.svelte';

it('keeps independent permission drafts when opening share and restoring a failed save', () => {
	const grants = new Proxy([new Proxy({ permission: 'read' }, {})], {});
	const saved = copyEditorDraft(grants);
	grants[0].permission = 'write';
	const restored = copyEditorDraft(saved);
	expect(restored).toEqual([{ permission: 'read' }]);
	restored[0].permission = 'write';
	expect(saved[0].permission).toBe('read');
});

it('preserves custom titles when toggling prompt suggestions to defaults and back', () => {
	const title = new Proxy(['Welcome', 'Start here'], {});
	const suggestions = new Proxy([{ content: 'Hello', title }], {});
	const custom = copyEditorDraft(suggestions);
	title[0] = 'Updated';
	expect(custom).toEqual([{ content: 'Hello', title: ['Welcome', 'Start here'] }]);
});
