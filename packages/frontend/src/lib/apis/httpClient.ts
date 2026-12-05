import { WEAI_API_BASE_URL } from '$lib/constants';

export type ApiResponseType = 'json' | 'blob' | 'raw';

export type ApiFetchOptions = {
	method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
	token?: string;
	body?: unknown;
	query?: URLSearchParams | Record<string, string | number | boolean | null | undefined>;
	headers?: Record<string, string>;
	signal?: AbortSignal;
	responseType?: ApiResponseType;
	baseUrl?: string;
};

export const getErrorDetail = (err: unknown): unknown => {
	const candidate = err as { detail?: unknown } | null | undefined;
	if (Array.isArray(candidate?.detail)) {
		return candidate.detail
			.map((entry: { msg?: string }) => entry?.msg || JSON.stringify(entry))
			.join(', ');
	}

	return candidate?.detail ?? err;
};

const buildUrl = (
	pathOrUrl: string,
	baseUrl: string,
	query?: ApiFetchOptions['query']
): string => {
	const fullUrl =
		pathOrUrl.startsWith('http://') || pathOrUrl.startsWith('https://')
			? pathOrUrl
			: `${baseUrl}${pathOrUrl}`;

	if (!query) {
		return fullUrl;
	}

	const searchParams =
		query instanceof URLSearchParams ? query : new URLSearchParams();

	if (!(query instanceof URLSearchParams)) {
		for (const [key, value] of Object.entries(query)) {
			if (value !== undefined && value !== null) {
				searchParams.append(key, String(value));
			}
		}
	}

	const queryString = searchParams.toString();
	if (!queryString) {
		return fullUrl;
	}

	return `${fullUrl}${fullUrl.includes('?') ? '&' : '?'}${queryString}`;
};

export const apiFetch = async <T = any>(
	pathOrUrl: string,
	options: ApiFetchOptions = {}
): Promise<T> => {
	const {
		method = 'GET',
		token,
		body,
		query,
		headers = {},
		signal,
		responseType = 'json',
		baseUrl = WEAI_API_BASE_URL
	} = options;

	const url = buildUrl(pathOrUrl, baseUrl, query);
	const requestHeaders: Record<string, string> =
		responseType === 'blob'
			? {
					...(token ? { authorization: `Bearer ${token}` } : {}),
					...headers
				}
			: {
					Accept: 'application/json',
					'Content-Type': 'application/json',
					...(token ? { authorization: `Bearer ${token}` } : {}),
					...headers
				};

	try {
		const res = await fetch(url, {
			method,
			signal,
			headers: requestHeaders,
			...(body !== undefined ? { body: JSON.stringify(body) } : {})
		});

		if (!res.ok) {
			let errorPayload: unknown;
			try {
				errorPayload = await res.json();
			} catch {
				errorPayload = res.statusText || `HTTP ${res.status}`;
			}
			throw errorPayload;
		}

		if (responseType === 'raw') {
			return res as unknown as T;
		}

		if (responseType === 'blob') {
			return (await res.blob()) as unknown as T;
		}

		return (await res.json()) as T;
	} catch (err) {
		if (signal?.aborted) {
			return null as T;
		}
		console.error(err);
		throw getErrorDetail(err);
	}
};
