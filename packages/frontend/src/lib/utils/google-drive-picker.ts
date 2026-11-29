import { WEAI_API_BASE_URL, WEAI_BASE_URL } from '$lib/constants';

declare const gapi: { load: (module: string, callback: () => void) => void };

export interface PickedDriveFile {
	id: string;
	name: string;
	mimeType: string;
	url: string;
}

const DEFAULT_MIME_TYPES =
	'application/pdf,text/plain,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.openxmlformats-officedocument.presentationml.presentation,application/vnd.google-apps.document,application/vnd.google-apps.spreadsheet,application/vnd.google-apps.presentation';

export class GoogleDriveConnectionError extends Error {
	readonly code = 'reconnect_required';
	constructor(message = 'Connect Google Drive before choosing a file.') { super(message); }
}

// Only public configuration may be cached. Every Picker session resolves the
// authenticated user's current server-side connection; no browser OAuth client.
let pickerApiLoading: Promise<void> | undefined;
export const loadGoogleDriveApi = (): Promise<void> => {
	if (!pickerApiLoading) {
		pickerApiLoading = new Promise<void>((resolve, reject) => {
			const ready = () => gapi.load('picker', () => resolve());
			if (typeof gapi !== 'undefined') { ready(); return; }
			const script = document.createElement('script');
			script.src = 'https://apis.google.com/js/api.js';
			script.onload = ready;
			script.onerror = () => reject(new Error('Unable to load Google Picker.'));
			document.body.appendChild(script);
		}).catch((error) => { pickerApiLoading = undefined; throw error; });
	}
	return pickerApiLoading;
};

const pickerCredentials = async () => {
	const principal = localStorage.token;
	if (!principal) throw new GoogleDriveConnectionError();
	const response = await fetch(`${WEAI_API_BASE_URL}/agent-runtime/drive/picker-token`, {
		headers: { Authorization: `Bearer ${principal}` }, credentials: 'include'
	});
	if (!response.ok) throw new GoogleDriveConnectionError();
	const grant = await response.json();
	if (!grant.connected || !grant.access_token || !Number.isFinite(grant.expires_at) || grant.expires_at * 1000 <= Date.now() + 5000) {
		throw new GoogleDriveConnectionError();
	}
	const configResponse = await fetch(`${WEAI_BASE_URL}/api/config`, { credentials: 'include' });
	if (!configResponse.ok) throw new Error('Unable to load Google Picker configuration.');
	const config = (await configResponse.json()).google_drive;
	if (!config?.api_key || !/^\d+$/.test(String(config?.app_id ?? ''))) {
		throw new Error('Google Picker API key and project number must be configured.');
	}
	if (localStorage.token !== principal) throw new GoogleDriveConnectionError('Your account changed. Open Google Picker again.');
	return { token: grant.access_token as string, apiKey: config.api_key as string, appId: String(config.app_id), principal };
};

const openPickerSession = async (options?: {
	multiselect?: boolean;
	mimeTypes?: string;
}): Promise<{ token: string; docs: any[] } | null> => {
	const { token, apiKey, appId, principal } = await pickerCredentials();
	await loadGoogleDriveApi();
	if (localStorage.token !== principal) throw new GoogleDriveConnectionError();

	return new Promise((resolve, reject) => {
		try {
			const builder = new google.picker.PickerBuilder()
				.enableFeature(google.picker.Feature.NAV_HIDDEN);
			if (options?.multiselect !== false) {
				builder.enableFeature(google.picker.Feature.MULTISELECT_ENABLED);
			}
			const picker = builder
				.addView(
					new google.picker.DocsView()
						.setMode(google.picker.DocsViewMode.LIST)
						.setIncludeFolders(false)
						.setSelectFolderEnabled(false)
						.setMimeTypes(options?.mimeTypes ?? DEFAULT_MIME_TYPES)
				)
				.setOAuthToken(token)
				.setDeveloperKey(apiKey)
				// drive.file only grants access to picked files when the picker knows the project number
				.setAppId(appId)
				.setOrigin(window.location.origin)
				.setCallback((data: any) => {
					if (localStorage.token !== principal) { reject(new GoogleDriveConnectionError()); return; }
					if (data[google.picker.Response.ACTION] === google.picker.Action.PICKED) {
						resolve({
							token,
							docs: data[google.picker.Response.DOCUMENTS] ?? []
						});
					} else if (data[google.picker.Response.ACTION] === google.picker.Action.CANCEL) {
						resolve(null);
					}
				})
				.build();
			picker.setVisible(true);
		} catch (error) {
			reject(error);
		}
	});
};

export const pickDriveFiles = async (options?: {
	multiselect?: boolean;
	mimeTypes?: string;
}): Promise<PickedDriveFile[] | null> => {
	const session = await openPickerSession(options);
	if (!session || session.docs.length === 0) {
		return null;
	}
	return session.docs.map((doc: any) => ({
		id: doc[google.picker.Document.ID],
		name: doc[google.picker.Document.NAME],
		mimeType: doc[google.picker.Document.MIME_TYPE] ?? '',
		url: doc[google.picker.Document.URL] ?? ''
	}));
};
