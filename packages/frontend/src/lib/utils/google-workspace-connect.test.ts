import { afterEach, expect, it, vi } from 'vitest';
vi.mock('$lib/constants', () => ({ WEAI_BASE_URL: '', WEAI_API_BASE_URL: '/api/v1' }));
afterEach(() => { vi.unstubAllGlobals(); });

it('connects Picker through shared Drive authorization without requiring an MCP profile', async () => {
	const assign = vi.fn();
	vi.stubGlobal('window', { location: { origin: 'http://localhost:5173', pathname: '/c/existing', assign } });
	vi.stubGlobal('sessionStorage', { setItem: vi.fn() });
	vi.stubGlobal('localStorage', { token: 'weai-session' });
	const fetcher = vi.fn(async () => ({ ok: true, json: async () => ({ authorization_url: 'https://accounts.google.com/consent' }) }));
	vi.stubGlobal('fetch', fetcher);
	const { initiateOAuthRedirect } = await import('$lib/apis/configs');
	await initiateOAuthRedirect({ id: 'server:mcp:google-drive', serverId: 'google-drive', authType: 'google-workspace-picker' });
	expect(fetcher).toHaveBeenCalledWith('/api/v1/agent-runtime/drive/connect?return_to=http%3A%2F%2Flocalhost%3A5173%2Fc%2Fexisting', expect.objectContaining({ credentials: 'include', headers: { Authorization: 'Bearer weai-session' } }));
	expect(assign).toHaveBeenCalledWith('https://accounts.google.com/consent');
});
