import { describe, expect, it } from 'vitest';
import {
	deleteAtPointer,
	escapePointerSegment,
	getAtPointer,
	isForbiddenPointerSegment,
	isSafePointerPath,
	parsePointerSegments,
	resolveScopedPath,
	setAtPointer,
	unescapePointerSegment
} from './pointer';

describe('A2UI JSON Pointer (RFC 6901)', () => {
	it('unescapes ~1 before ~0 so ~01 becomes ~1 and not /', () => {
		expect(unescapePointerSegment('a~1b')).toBe('a/b');
		expect(unescapePointerSegment('m~0n')).toBe('m~n');
		expect(unescapePointerSegment('~01')).toBe('~1');
		expect(unescapePointerSegment('~10')).toBe('/0');
		expect(escapePointerSegment('a/b~c')).toBe('a~1b~0c');
		expect(unescapePointerSegment(escapePointerSegment('x/~1~0/y'))).toBe('x/~1~0/y');

		const model = {
			'a/b': {
				'~1': 'correct',
				'/': 'wrong'
			},
			'm~n': 42
		};
		expect(getAtPointer(model, '/a~1b/~01')).toBe('correct');
		expect(getAtPointer(model, '/m~0n')).toBe(42);
	});

	it('resolves scoped relative paths inside List templates', () => {
		expect(resolveScopedPath('name', '/items/0')).toBe('/items/0/name');
		expect(resolveScopedPath('nested/price', '/items/2')).toBe('/items/2/nested/price');
		expect(resolveScopedPath('/global/title', '/items/0')).toBe('/global/title');
		expect(resolveScopedPath('.', '/items/1')).toBe('/items/1');
		expect(resolveScopedPath('', '/items/1')).toBe('/items/1');
		expect(resolveScopedPath('query')).toBe('/query');
		expect(resolveScopedPath('/')).toBe('');

		const model = {
			global: { currency: 'USD' },
			items: [
				{ name: 'Alpha', price: 10 },
				{ name: 'Beta', price: 25 }
			]
		};
		expect(getAtPointer(model, 'name', '/items/1')).toBe('Beta');
		expect(getAtPointer(model, '/global/currency', '/items/1')).toBe('USD');
		expect(getAtPointer(model, '.', '/items/0')).toEqual({ name: 'Alpha', price: 10 });
	});

	it('rejects dangerous prototype-pollution segments', () => {
		for (const bad of ['__proto__', 'constructor', 'prototype']) {
			expect(isForbiddenPointerSegment(bad)).toBe(true);
			expect(isSafePointerPath(`/${bad}/polluted`)).toBe(false);
			expect(() => parsePointerSegments(`/${bad}/polluted`)).toThrow(/Forbidden/);
		}

		const original: Record<string, unknown> = { safe: 'ok' };
		expect(getAtPointer(original, '/__proto__/toString')).toBeUndefined();
		expect(getAtPointer(original, '/constructor/prototype')).toBeUndefined();

		const afterProto = setAtPointer(original, '/__proto__/polluted', 'yes');
		expect(afterProto).toBe(original);
		expect(({} as Record<string, unknown>).polluted).toBeUndefined();

		const afterCtor = setAtPointer(original, '/constructor/prototype/polluted', 'yes');
		expect(afterCtor).toBe(original);
		expect(({} as Record<string, unknown>).polluted).toBeUndefined();

		const afterDel = deleteAtPointer(original, '/__proto__/toString');
		expect(afterDel).toBe(original);
	});

	it('performs immutable setAtPointer and deleteAtPointer updates', () => {
		const initial = {
			user: { name: 'Alice', role: 'viewer' },
			items: [{ qty: 1 }, { qty: 2 }],
			untouched: { keep: true }
		};

		const updated = setAtPointer(initial, '/user/role', 'editor');
		expect(updated).not.toBe(initial);
		expect(updated.user).not.toBe(initial.user);
		expect(updated.untouched).toBe(initial.untouched);
		expect(initial.user.role).toBe('viewer');
		expect(updated.user.role).toBe('editor');

		const scopedUpdated = setAtPointer(updated, 'qty', 99, '/items/1');
		expect(scopedUpdated.items[1]).toEqual({ qty: 99 });
		expect(updated.items[1]).toEqual({ qty: 2 });

		const deleted = deleteAtPointer(scopedUpdated, '/user/role');
		expect('role' in deleted.user).toBe(false);
		expect(scopedUpdated.user.role).toBe('editor');

		const arrayDeleted = deleteAtPointer(deleted, '/items/0');
		expect(arrayDeleted.items).toEqual([{ qty: 99 }]);
		expect(deleted.items).toHaveLength(2);
	});
});
