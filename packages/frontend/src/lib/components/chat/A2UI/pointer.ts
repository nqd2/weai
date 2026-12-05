export const FORBIDDEN_POINTER_SEGMENTS: ReadonlySet<string> = new Set([
	'__proto__',
	'constructor',
	'prototype'
]);

const ARRAY_INDEX_RE = /^(0|[1-9][0-9]*)$/;

export function isPlainObject(value: unknown): value is Record<string, unknown> {
	if (typeof value !== 'object' || value === null || Array.isArray(value)) {
		return false;
	}
	const proto = Object.getPrototypeOf(value);
	return proto === Object.prototype || proto === null;
}

/**
 * RFC 6901 JSON Pointer unescape:
 * MUST replace `~1` -> `/` BEFORE `~0` -> `~` so `~01` becomes `~1` rather than `/`.
 */
export function unescapePointerSegment(segment: string): string {
	return segment.replace(/~1/g, '/').replace(/~0/g, '~');
}

export function escapePointerSegment(segment: string): string {
	return segment.replace(/~/g, '~0').replace(/\//g, '~1');
}

export function isForbiddenPointerSegment(segment: string): boolean {
	return FORBIDDEN_POINTER_SEGMENTS.has(segment);
}

/**
 * Resolve a potentially relative path against an optional List template scope.
 * - Leading `/` resolves from root (ignores scope).
 * - Empty or `.` resolves to `scope` (or `''` at root).
 * - Relative path (no leading `/`) joins under `scope` (or `/` if no scope).
 */
export function resolveScopedPath(path: string, scope?: string): string {
	const trimmed = typeof path === 'string' ? path.trim() : '';
	const normalizedScope =
		typeof scope === 'string' && scope.trim().length > 0
			? scope.trim().replace(/\/+$/, '')
			: '';
	const scopedRoot =
		normalizedScope.length > 0
			? normalizedScope.startsWith('/')
				? normalizedScope
				: `/${normalizedScope}`
			: '';

	if (!trimmed || trimmed === '.') {
		return scopedRoot;
	}
	if (trimmed.startsWith('/')) {
		return trimmed === '/' ? '' : trimmed;
	}
	if (scopedRoot) {
		return `${scopedRoot}/${trimmed}`;
	}
	return `/${trimmed}`;
}

/**
 * Parse a JSON Pointer into unescaped segments, rejecting prototype-pollution segments.
 * Throws if any unescaped segment is `__proto__`, `constructor`, or `prototype`.
 */
export function parsePointerSegments(path: string, scope?: string): string[] {
	const resolved = resolveScopedPath(path, scope);
	if (!resolved || resolved === '/') {
		return [];
	}
	const raw = resolved.startsWith('/') ? resolved.slice(1) : resolved;
	if (!raw) {
		return [];
	}
	const segments = raw.split('/').map(unescapePointerSegment);
	for (const seg of segments) {
		if (isForbiddenPointerSegment(seg)) {
			throw new Error(`Forbidden JSON Pointer segment: "${seg}"`);
		}
	}
	return segments;
}

export function isSafePointerPath(path: string, scope?: string): boolean {
	try {
		parsePointerSegments(path, scope);
		return true;
	} catch {
		return false;
	}
}

export function sanitizeDataValue<T>(value: T): T {
	if (Array.isArray(value)) {
		return value.map((item) => sanitizeDataValue(item)) as unknown as T;
	}
	if (isPlainObject(value)) {
		const out: Record<string, unknown> = {};
		for (const key of Object.keys(value)) {
			if (isForbiddenPointerSegment(key)) {
				continue;
			}
			out[key] = sanitizeDataValue(value[key]);
		}
		return out as T;
	}
	return value;
}

export function getAtPointer(model: unknown, path: string, scope?: string): unknown {
	let segments: string[];
	try {
		segments = parsePointerSegments(path, scope);
	} catch {
		return undefined;
	}
	if (segments.length === 0) {
		return model;
	}

	let current: unknown = model;
	for (const seg of segments) {
		if (current === null || current === undefined) {
			return undefined;
		}
		if (Array.isArray(current)) {
			if (!ARRAY_INDEX_RE.test(seg)) {
				return undefined;
			}
			const idx = Number(seg);
			if (idx < 0 || idx >= current.length) {
				return undefined;
			}
			current = current[idx];
			continue;
		}
		if (typeof current === 'object') {
			if (!Object.prototype.hasOwnProperty.call(current, seg)) {
				return undefined;
			}
			current = (current as Record<string, unknown>)[seg];
			continue;
		}
		return undefined;
	}
	return current;
}

function setSegmentsImmutable(current: unknown, segments: string[], depth: number, value: unknown): unknown {
	if (depth >= segments.length) {
		return sanitizeDataValue(value);
	}

	const seg = segments[depth];
	const nextIsLast = depth === segments.length - 1;

	if (Array.isArray(current) && (ARRAY_INDEX_RE.test(seg) || seg === '-')) {
		const clone = current.slice();
		const idx = seg === '-' ? clone.length : Number(seg);
		clone[idx] = nextIsLast
			? sanitizeDataValue(value)
			: setSegmentsImmutable(clone[idx], segments, depth + 1, value);
		return clone;
	}

	const base: Record<string, unknown> = isPlainObject(current) ? { ...current } : {};
	base[seg] = nextIsLast
		? sanitizeDataValue(value)
		: setSegmentsImmutable(
				Object.prototype.hasOwnProperty.call(base, seg) ? base[seg] : undefined,
				segments,
				depth + 1,
				value
			);
	return base;
}

export function setAtPointer<T extends Record<string, unknown>>(
	model: T,
	path: string,
	value: unknown,
	scope?: string
): T {
	let segments: string[];
	try {
		segments = parsePointerSegments(path, scope);
	} catch {
		return model;
	}

	if (segments.length === 0) {
		if (isPlainObject(value)) {
			return sanitizeDataValue({ ...value }) as T;
		}
		return model;
	}

	return setSegmentsImmutable(model, segments, 0, value) as T;
}

function deleteSegmentsImmutable(current: unknown, segments: string[], depth: number): unknown {
	if (current === null || current === undefined || typeof current !== 'object') {
		return current;
	}

	const seg = segments[depth];
	const isLast = depth === segments.length - 1;

	if (Array.isArray(current)) {
		if (!ARRAY_INDEX_RE.test(seg)) {
			return current;
		}
		const idx = Number(seg);
		if (idx < 0 || idx >= current.length) {
			return current;
		}
		const clone = current.slice();
		if (isLast) {
			clone.splice(idx, 1);
		} else {
			clone[idx] = deleteSegmentsImmutable(clone[idx], segments, depth + 1);
		}
		return clone;
	}

	if (!Object.prototype.hasOwnProperty.call(current, seg)) {
		return current;
	}

	const clone: Record<string, unknown> = { ...(current as Record<string, unknown>) };
	if (isLast) {
		delete clone[seg];
	} else {
		clone[seg] = deleteSegmentsImmutable(clone[seg], segments, depth + 1);
	}
	return clone;
}

export function deleteAtPointer<T extends Record<string, unknown>>(
	model: T,
	path: string,
	scope?: string
): T {
	let segments: string[];
	try {
		segments = parsePointerSegments(path, scope);
	} catch {
		return model;
	}

	if (segments.length === 0) {
		return {} as T;
	}

	return deleteSegmentsImmutable(model, segments, 0) as T;
}
