import { describe, expect, it, vi } from 'vitest';
import {
	TOKEN_EXPIRY_BUFFER_SECONDS,
	createFetchSessionGuard,
	isAuthenticatedBackendFetch,
	isCurrentSessionUnauthorized,
	resolveFetchHeaders,
	resolveFetchUrl
} from './fetchInterceptor';

describe('fetchInterceptor', () => {
	it('resolves relative and Request URLs against the current origin', () => {
		expect(resolveFetchUrl('/api/v1/chats', 'https://app.example.com').href).toBe(
			'https://app.example.com/api/v1/chats'
		);
		const req = new Request('https://api.example.com/v1/models');
		expect(resolveFetchUrl(req, 'https://app.example.com').href).toBe(
			'https://api.example.com/v1/models'
		);
	});

	it('extracts headers from init or Request without mutating input', () => {
		const req = new Request('https://app.example.com/api/test', {
			headers: { Authorization: 'Bearer req-token' }
		});
		expect(resolveFetchHeaders(req).get('authorization')).toBe('Bearer req-token');
		expect(
			resolveFetchHeaders(req, { headers: { Authorization: 'Bearer init-token' } }).get(
				'authorization'
			)
		).toBe('Bearer init-token');
	});

	it('identifies authenticated backend fetches by backend origin and authorization header', () => {
		expect(
			isAuthenticatedBackendFetch(
				'/api/v1/chats',
				{ headers: { Authorization: 'Bearer abc' } },
				'',
				'https://app.example.com'
			)
		).toBe(true);

		expect(
			isAuthenticatedBackendFetch(
				'https://third-party.example.com/data',
				{ headers: { Authorization: 'Bearer abc' } },
				'https://api.example.com',
				'https://app.example.com'
			)
		).toBe(false);

		expect(
			isAuthenticatedBackendFetch('/api/v1/chats', undefined, '', 'https://app.example.com')
		).toBe(false);
	});

	it('checks /auths/ with original fetch and handles network failure safely', async () => {
		const fetch401 = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
		expect(await isCurrentSessionUnauthorized(fetch401, 'https://app.example.com/api/v1', 'tok')).toBe(
			true
		);
		expect(fetch401).toHaveBeenCalledWith('https://app.example.com/api/v1/auths/', {
			method: 'GET',
			headers: {
				'Content-Type': 'application/json',
				Authorization: 'Bearer tok'
			},
			credentials: 'include'
		});

		const fetchErr = vi.fn().mockRejectedValue(new Error('offline'));
		expect(await isCurrentSessionUnauthorized(fetchErr, 'https://app.example.com/api/v1', 'tok')).toBe(
			false
		);
	});

	it('installs fetch guard, clears expired session only on verified backend 401, and restores fetch', async () => {
		const originalFetch = vi.fn(async (input: RequestInfo | URL) => {
			const url = typeof input === 'string' ? input : input.toString();
			if (url.endsWith('/auths/')) {
				return new Response(null, { status: 401 });
			}
			return new Response(null, { status: 401 });
		});

		const target = { fetch: originalFetch as unknown as typeof fetch };
		const onClearSession = vi.fn();
		const onSignOut = vi.fn().mockResolvedValue(undefined);
		const onSessionExpiredToast = vi.fn();
		const onClearTokenTimer = vi.fn();

		const guard = createFetchSessionGuard({
			baseUrl: '',
			apiBaseUrl: '/api/v1',
			getOrigin: () => 'https://app.example.com',
			getToken: () => 'secret-token',
			getTokenExpiry: () => 1000,
			onClearSession,
			onSignOut,
			onSessionExpiredToast,
			onClearTokenTimer,
			nowSeconds: () => 1000 - TOKEN_EXPIRY_BUFFER_SECONDS
		});

		const uninstall = guard.install(target);

		// Unauthenticated external 401 should NOT trigger session clear
		await target.fetch('https://other.example.com/resource', {
			headers: { Authorization: 'Bearer other' }
		});
		expect(onClearSession).not.toHaveBeenCalled();

		// Authenticated backend 401 triggers /auths/ check and clears session
		await target.fetch('/api/v1/chats', {
			headers: { Authorization: 'Bearer secret-token' }
		});
		expect(onClearTokenTimer).toHaveBeenCalledTimes(1);
		expect(onClearSession).toHaveBeenCalledTimes(1);
		expect(onSignOut).toHaveBeenCalledTimes(1);
		expect(onSessionExpiredToast).toHaveBeenCalledTimes(1);

		// Token expiry check clears when inside buffer
		guard.checkTokenExpiry();
		expect(onClearSession).toHaveBeenCalledTimes(2);

		uninstall();
		expect(target.fetch).toBe(originalFetch);
	});
});
