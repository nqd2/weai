import { it, expect } from 'vitest';
import { filterModels, normalizeProvider } from './modelFilterUtils';
const items = [
	{ value: 'chat-a', model: { id: 'chat-a', connection_type: 'local', tags: [{ name: 'Code' }] } },
	{ value: 'chat-b', model: { id: 'chat-b', direct: true, info: { meta: { hidden: true } } } },
	{ value: 'whisper-small', model: { id: 'whisper-small', connection_type: 'local' } }
];
it('combines tags, connection and text capabilities while preserving search rank', () => {
	expect(filterModels(items, 'code', 'local', false)).toEqual([items[0]]);
	expect(filterModels(items, '', 'direct', false)).toEqual([]);
	expect(filterModels(items, '', 'direct', true)).toEqual([items[1]]);
	expect(filterModels(items, '', '', true)).toEqual(items.slice(0, 2));
});
it('normalizes provider aliases used for download discovery', () => {
	expect(normalizeProvider(' LM-Studio ')).toBe('lmstudio');
	expect(normalizeProvider('llama.cpp')).toBe('llama.cpp');
});
