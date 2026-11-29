import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/constants', () => ({ WEAI_BASE_URL: '', WEAI_API_BASE_URL: '/api/v1' }));

describe('Google Picker uses the signed-in Workspace connection', () => {
	let builders: any[];
	let tokenResponses: any[];
	beforeEach(() => {
		vi.resetModules();
		builders = [];
		tokenResponses = [];
		vi.stubGlobal('localStorage', { token: 'user-a-session' });
		vi.stubGlobal('window', { location: { origin: 'http://localhost:5173' } });
		vi.stubGlobal('gapi', { load: (_: string, ready: () => void) => ready() });
		class Builder {
			callback: any;
			token: any;
			appId: any;
			constructor() { builders.push(this); }
			enableFeature() { return this; }
			addView() { return this; }
			setOAuthToken(token: string) { this.token = token; return this; }
			setDeveloperKey() { return this; }
			setAppId(appId: string) { this.appId = appId; return this; }
			setOrigin() { return this; }
			setCallback(callback: any) { this.callback = callback; return this; }
			build() { return this; }
			setVisible() { this.callback({ action: 'picked', docs: [{ id: 'Ab_C-123', name: 'Budget', mimeType: 'application/vnd.google-apps.spreadsheet' }] }); }
		}
		class View {
			setMode() { return this; }
			setIncludeFolders() { return this; }
			setSelectFolderEnabled() { return this; }
			setMimeTypes() { return this; }
		}
		vi.stubGlobal('google', { picker: {
			PickerBuilder: Builder, DocsView: View, DocsViewMode: { LIST: 'list' }, Feature: {},
			Response: { ACTION: 'action', DOCUMENTS: 'docs' }, Action: { PICKED: 'picked', CANCEL: 'cancel' },
			Document: { ID: 'id', NAME: 'name', MIME_TYPE: 'mimeType', URL: 'url' }
		} });
		vi.stubGlobal('fetch', vi.fn(async (url: string) => {
			if (url === '/api/config') return { ok: true, json: async () => ({ google_drive: { api_key: 'public-key', client_id: 'wrong-derived-client', app_id: '990347055283' } }) };
			const result = tokenResponses.shift();
			return { ok: result.status === 200, status: result.status, json: async () => result.body };
		}));
	});
	afterEach(() => { vi.unstubAllGlobals(); });
	const grant = (token: string) => ({ status: 200, body: { connected: true, access_token: token, expires_at: Math.floor(Date.now() / 1000) + 3600 } });
	it('keeps exact file IDs, uses explicit project ID and fetches a fresh token for each session', async () => {
		tokenResponses.push(grant('first-token'), grant('second-token'));
		const { pickDriveFiles } = await import('./google-drive-picker');
		expect(await pickDriveFiles()).toEqual([{ id: 'Ab_C-123', name: 'Budget', mimeType: 'application/vnd.google-apps.spreadsheet', url: '' }]);
		await pickDriveFiles();
		expect(builders.map((b) => b.token)).toEqual(['first-token', 'second-token']);
		expect(builders.map((b) => b.appId)).toEqual(['990347055283', '990347055283']);
	});
	it.each([401, 403])('requires backend authorization after HTTP %s, without opening Picker or a second OAuth flow', async (status) => {
		tokenResponses.push({ status, body: { detail: 'reconnect_required' } });
		const { pickDriveFiles } = await import('./google-drive-picker');
		await expect(pickDriveFiles()).rejects.toMatchObject({ code: 'reconnect_required' });
		expect(builders).toHaveLength(0);
	});
	it('rejects expired grants before showing files', async () => {
		tokenResponses.push({ status: 200, body: { connected: true, access_token: 'expired', expires_at: 1 } });
		const { pickDriveFiles } = await import('./google-drive-picker');
		await expect(pickDriveFiles()).rejects.toMatchObject({ code: 'reconnect_required' });
		expect(builders).toHaveLength(0);
	});
});
