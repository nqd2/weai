export type WebConfigRecord = Record<string, any>;

export interface SafeJsonParseResult<T> {
	ok: boolean;
	value: T;
	error?: string;
}

export interface SerializeWebConfigResult {
	ok: boolean;
	payload?: WebConfigRecord;
	error?: string;
}

export function parseCsvToArray(value: unknown): string[] {
	if (typeof value === 'string') {
		return value
			.split(',')
			.map((item) => item.trim())
			.filter((item) => item.length > 0);
	}
	if (Array.isArray(value)) {
		return value
			.map((item) => String(item).trim())
			.filter((item) => item.length > 0);
	}
	return [];
}

export function formatArrayToCsv(value: unknown): string {
	if (Array.isArray(value)) {
		return value.join(',');
	}
	if (typeof value === 'string') {
		return value;
	}
	return '';
}

export function parseJsonObjectSafely(
	raw: unknown,
	fallback: Record<string, unknown> = {}
): SafeJsonParseResult<Record<string, unknown>> {
	if (raw == null) {
		return { ok: true, value: { ...fallback } };
	}

	if (typeof raw === 'object' && !Array.isArray(raw)) {
		return { ok: true, value: raw as Record<string, unknown> };
	}

	if (typeof raw !== 'string') {
		return {
			ok: false,
			value: { ...fallback },
			error: 'Expected a JSON object.'
		};
	}

	const trimmed = raw.trim();
	if (trimmed === '') {
		return { ok: true, value: { ...fallback } };
	}

	try {
		const parsed: unknown = JSON.parse(trimmed);
		if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
			return {
				ok: false,
				value: { ...fallback },
				error: 'JSON value must be an object.'
			};
		}
		return { ok: true, value: parsed as Record<string, unknown> };
	} catch (err) {
		const message = err instanceof Error ? err.message : 'Invalid JSON syntax.';
		return {
			ok: false,
			value: { ...fallback },
			error: message
		};
	}
}

function parseTimeoutForForm(value: unknown): unknown {
	if (typeof value === 'string' && value.trim() !== '') {
		const parsed = parseInt(value, 10);
		if (!Number.isNaN(parsed)) {
			return parsed;
		}
	}
	return value;
}

function formatTimeoutForApi(value: unknown): unknown {
	if (typeof value === 'number') {
		return value.toString();
	}
	return value;
}

/**
 * Normalizes a backend `res.web` config object into form-friendly values
 * (CSV strings for list fields, numeric timeouts, formatted JSON string for Linkup params).
 */
export function deserializeWebConfig(raw: WebConfigRecord): WebConfigRecord {
	const next: WebConfigRecord = { ...raw };

	next.WEB_SEARCH_DOMAIN_FILTER_LIST = formatArrayToCsv(raw.WEB_SEARCH_DOMAIN_FILTER_LIST);
	next.YOUTUBE_LOADER_LANGUAGE = formatArrayToCsv(raw.YOUTUBE_LOADER_LANGUAGE);
	next.FIRECRAWL_TIMEOUT = parseTimeoutForForm(raw.FIRECRAWL_TIMEOUT);
	next.PLAYWRIGHT_TIMEOUT = parseTimeoutForForm(raw.PLAYWRIGHT_TIMEOUT);

	if (typeof raw.LINKUP_SEARCH_PARAMS === 'object') {
		next.LINKUP_SEARCH_PARAMS = JSON.stringify(raw.LINKUP_SEARCH_PARAMS ?? {}, null, 2);
	} else {
		next.LINKUP_SEARCH_PARAMS = raw.LINKUP_SEARCH_PARAMS ?? '';
	}

	return next;
}

/**
 * Serializes form state into the backend `updateRAGConfig` payload without mutating
 * the caller's form object. Safely parses JSON fields and reports errors cleanly.
 */
export function serializeWebConfig(formConfig: WebConfigRecord): SerializeWebConfigResult {
	const linkupParsed = parseJsonObjectSafely(formConfig.LINKUP_SEARCH_PARAMS, {});
	if (!linkupParsed.ok) {
		return {
			ok: false,
			error: `Invalid Linkup search parameters JSON: ${linkupParsed.error}`
		};
	}

	const payload: WebConfigRecord = {
		...formConfig,
		WEB_SEARCH_DOMAIN_FILTER_LIST: parseCsvToArray(formConfig.WEB_SEARCH_DOMAIN_FILTER_LIST),
		YOUTUBE_LOADER_LANGUAGE: parseCsvToArray(formConfig.YOUTUBE_LOADER_LANGUAGE),
		FIRECRAWL_TIMEOUT: formatTimeoutForApi(formConfig.FIRECRAWL_TIMEOUT),
		PLAYWRIGHT_TIMEOUT: formatTimeoutForApi(formConfig.PLAYWRIGHT_TIMEOUT),
		EXA_MAX_CONTENT_LENGTH: formConfig.EXA_MAX_CONTENT_LENGTH ?? null,
		LINKUP_SEARCH_PARAMS: linkupParsed.value
	};

	return { ok: true, payload };
}
