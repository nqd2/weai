export const TOKEN_EXPIRY_BUFFER_SECONDS = 60;

export const resolveFetchUrl = (input: RequestInfo | URL, origin: string): URL => {
	if (input instanceof Request) {
		return new URL(input.url, origin);
	}
	return new URL(input instanceof URL ? input.href : String(input), origin);
};

export const resolveFetchHeaders = (input: RequestInfo | URL, init?: RequestInit): Headers => {
	if (init?.headers) {
		return new Headers(init.headers);
	}
	if (input instanceof Request) {
		return input.headers;
	}
	return new Headers();
};

export const isAuthenticatedBackendFetch = (
	input: RequestInfo | URL,
	init: RequestInit | undefined,
	baseUrl: string,
	origin: string
): boolean => {
	try {
		const requestUrl = resolveFetchUrl(input, origin);
		const backendOrigin = new URL(baseUrl || '/', origin).origin;

		return (
			requestUrl.origin === backendOrigin && resolveFetchHeaders(input, init).has('authorization')
		);
	} catch {
		return false;
	}
};

export const isCurrentSessionUnauthorized = async (
	originalFetch: typeof fetch,
	apiBaseUrl: string,
	token: string
): Promise<boolean> => {
	try {
		const res = await originalFetch(`${apiBaseUrl}/auths/`, {
			method: 'GET',
			headers: {
				'Content-Type': 'application/json',
				Authorization: `Bearer ${token}`
			},
			credentials: 'include'
		});
		return res.status === 401;
	} catch {
		return false;
	}
};

export interface FetchSessionGuardDeps {
	baseUrl: string;
	apiBaseUrl: string;
	getOrigin: () => string;
	getToken: () => string | null | undefined;
	getTokenExpiry: () => number | null | undefined;
	onClearSession: () => void;
	onSignOut: () => Promise<unknown>;
	onSessionExpiredToast: () => void;
	onClearTokenTimer?: () => void;
	nowSeconds?: () => number;
}

export interface FetchSessionGuard {
	clearExpiredSession: () => void;
	checkTokenExpiry: () => void;
	install: (target?: Pick<typeof globalThis, 'fetch'>) => () => void;
}

/**
 * Guards authenticated backend requests against expired sessions (401 or JWT exp)
 * and cleans up client auth state once per expiry transition.
 */
export const createFetchSessionGuard = (deps: FetchSessionGuardDeps): FetchSessionGuard => {
	let isAuthRedirectInProgress = false;
	const nowSeconds = deps.nowSeconds ?? (() => Math.floor(Date.now() / 1000));

	const clearExpiredSession = () => {
		if (isAuthRedirectInProgress) {
			return;
		}

		isAuthRedirectInProgress = true;
		deps.onClearTokenTimer?.();
		deps.onClearSession();
		deps.onSignOut().catch((error) => {
			console.error('Error signing out expired session:', error);
		});
		deps.onSessionExpiredToast();
		isAuthRedirectInProgress = false;
	};

	const checkTokenExpiry = () => {
		const exp = deps.getTokenExpiry();
		const now = nowSeconds();

		if (!exp) {
			return;
		}

		if (now >= exp - TOKEN_EXPIRY_BUFFER_SECONDS) {
			clearExpiredSession();
		}
	};

	const install = (target: Pick<typeof globalThis, 'fetch'> = window) => {
		const previousFetch = target.fetch;
		const originalFetch = previousFetch.bind(target);
		const wrappedFetch: typeof fetch = async (input, init) => {
			const response = await originalFetch(input, init);
			const token = deps.getToken();

			if (
				response.status === 401 &&
				token &&
				isAuthenticatedBackendFetch(input, init, deps.baseUrl, deps.getOrigin()) &&
				(await isCurrentSessionUnauthorized(originalFetch, deps.apiBaseUrl, token))
			) {
				clearExpiredSession();
			}

			return response;
		};

		target.fetch = wrappedFetch;

		return () => {
			if (target.fetch === wrappedFetch) {
				target.fetch = previousFetch;
			}
		};
	};

	return {
		clearExpiredSession,
		checkTokenExpiry,
		install
	};
};
