import { WEAI_API_BASE_URL } from '$lib/constants';
import { GoogleDriveConnectionError } from '$lib/utils/google-drive-picker';

export type DrivePickerView = 'recent' | 'my_drive' | 'shared' | 'shared_drives' | 'starred';
export type DriveFileTypeFilter = 'all' | 'sheets' | 'docs' | 'slides' | 'pdf';
export type DriveOrderBy = 'modified' | 'viewed' | 'name';

export interface DriveFileItem {
	id: string;
	name: string;
	mime_type: string;
	is_folder: boolean;
	is_shared_drive: boolean;
	modified_time: string;
	viewed_time: string;
	size: number | null;
	url: string;
	owner: string;
	starred: boolean;
	shared: boolean;
	drive_id: string | null;
}

export interface DriveFilesResponse {
	items: DriveFileItem[];
	next_page_token: string | null;
	account_email: string;
	scope_profile: string;
}

export interface DrivePickerSession {
	connected: boolean;
	account_email: string;
	app_id: string;
	scope_profile: 'full' | 'drive_file' | string;
}

export const getDrivePickerSession = async (token: string): Promise<DrivePickerSession> => {
	const res = await fetch(`${WEAI_API_BASE_URL}/agent-runtime/drive/picker-token`, {
		method: 'GET',
		headers: {
			Authorization: `Bearer ${token}`
		}
	});

	if (res.status === 401 || res.status === 403) {
		throw new GoogleDriveConnectionError();
	}
	if (!res.ok) {
		const err = await res.json().catch(() => ({}));
		throw new Error(err?.detail || 'Unable to verify Google Drive connection.');
	}

	const data = await res.json();
	if (!data?.connected) {
		throw new GoogleDriveConnectionError();
	}

	return {
		connected: true,
		account_email: data.account_email ?? '',
		app_id: data.app_id ?? '',
		scope_profile: data.scope_profile ?? 'full'
	};
};

export const listGoogleDriveFiles = async (
	token: string,
	params: {
		view?: DrivePickerView;
		folderId?: string | null;
		driveId?: string | null;
		q?: string;
		fileType?: DriveFileTypeFilter;
		orderBy?: DriveOrderBy;
		pageToken?: string | null;
		pageSize?: number;
	} = {}
): Promise<DriveFilesResponse> => {
	const query = new URLSearchParams();
	if (params.view) query.set('view', params.view);
	if (params.folderId) query.set('folder_id', params.folderId);
	if (params.driveId) query.set('drive_id', params.driveId);
	if (params.q && params.q.trim()) query.set('q', params.q.trim());
	if (params.fileType && params.fileType !== 'all') query.set('file_type', params.fileType);
	if (params.orderBy) query.set('order_by', params.orderBy);
	if (params.pageToken) query.set('page_token', params.pageToken);
	if (params.pageSize) query.set('page_size', String(params.pageSize));

	const res = await fetch(
		`${WEAI_API_BASE_URL}/agent-runtime/drive/files?${query.toString()}`,
		{
			method: 'GET',
			headers: {
				Authorization: `Bearer ${token}`
			}
		}
	);

	if (res.status === 401 || res.status === 403) {
		throw new GoogleDriveConnectionError();
	}
	if (!res.ok) {
		const err = await res.json().catch(() => ({}));
		throw new Error(err?.detail || 'Unable to load Google Drive files.');
	}

	return await res.json();
};
