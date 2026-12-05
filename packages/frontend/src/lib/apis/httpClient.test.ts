import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiFetch, getErrorDetail } from './httpClient';

function mockResponse(body: unknown, ok = true, status = ok ? 200 : 400, statusText = 'Bad Request') {
	return {
		ok,
		status,
		statusText,
		json: async () => body,
		blob: async () => body
	};
}

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('getErrorDetail', () => {
	it('returns string detail when present', () => {
		expect(getErrorDetail({ detail: 'Chat not found' })).toBe('Chat not found');
	});

	it('joins FastAPI validation error arrays using msg or JSON fallback', () => {
		expect(
			getErrorDetail({
				detail: [{ msg: 'field required' }, { loc: ['body', 'name'] }]
			})
		).toBe('field required, {"loc":["body","name"]}');
	});

	it('returns raw error when detail is absent', () => {
		const err = new Error('Network down');
		expect(getErrorDetail(err)).toBe(err);
		expect(getErrorDetail('plain failure')).toBe('plain failure');
	});
});

describe('apiFetch', () => {
	it('sends JSON request with auth header, query params, and body', async () => {
		const fetchMock = vi.fn().mockResolvedValue(mockResponse({ id: '123' }));
		vi.stubGlobal('fetch', fetchMock);

		const result = await apiFetch<{ id: string }>('/chats/new', {
			method: 'POST',
			token: 'secret-token',
			query: { page: 2, empty: null, skipped: undefined, flag: true },
			body: { title: 'Hello' }
		});

		expect(result).toEqual({ id: '123' });
		const [url, init] = fetchMock.mock.calls[0];
		const parsed = new URL(url, 'http://example.invalid');
		expect(parsed.pathname).toBe('/api/v1/chats/new');
		expect(Object.fromEntries(parsed.searchParams)).toEqual({ page: '2', flag: 'true' });
		expect(init.method).toBe('POST');
		expect(init.headers.authorization).toBe('Bearer secret-token');
		expect(init.headers['Content-Type']).toBe('application/json');
		expect(JSON.parse(init.body)).toEqual({ title: 'Hello' });
	});

	it('propagates structured API error detail on non-ok response', async () => {
		const fetchMock = vi
			.fn()
			.mockResolvedValue(mockResponse({ detail: 'Forbidden resource' }, false, 403));
		vi.stubGlobal('fetch', fetchMock);
		vi.spyOn(console, 'error').mockImplementation(() => {});

		await expect(apiFetch('/chats/1', { token: 't' })).rejects.toBe('Forbidden resource');
	});

	it('falls back to statusText when error body is not JSON', async () => {
		const fetchMock = vi.fn().mockResolvedValue({
			ok: false,
			status: 502,
			statusText: 'Bad Gateway',
			json: async () => {
				throw new SyntaxError('Unexpected token <');
			}
		});
		vi.stubGlobal('fetch', fetchMock);
		vi.spyOn(console, 'error').mockImplementation(() => {});

		await expect(apiFetch('/chats/1')).rejects.toBe('Bad Gateway');
	});

	it('returns null without throwing when AbortSignal is aborted', async () => {
		const controller = new AbortController();
		const fetchMock = vi.fn().mockImplementation(async () => {
			controller.abort();
			throw new DOMException('Aborted', 'AbortError');
		});
		vi.stubGlobal('fetch', fetchMock);
		const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

		const result = await apiFetch('/chats/1', { signal: controller.signal });
		expect(result).toBeNull();
		expect(errorSpy).not.toHaveBeenCalled();
	});

	it('supports blob responseType without forcing JSON content-type', async () => {
		const fakeBlob = new Blob(['hello'], { type: 'application/zip' });
		const fetchMock = vi.fn().mockResolvedValue(mockResponse(fakeBlob));
		vi.stubGlobal('fetch', fetchMock);

		const result = await apiFetch<Blob>('/knowledge/k1/export', {
			token: 't',
			responseType: 'blob'
		});
		expect(result).toBe(fakeBlob);
		const [, init] = fetchMock.mock.calls[0];
		expect(init.headers).toEqual({ authorization: 'Bearer t' });
	});
});
