import { WEAI_API_BASE_URL } from '$lib/constants';

export type DocumentItem = {
	id: string;
	filename: string;
	revision: number;
	drive_file_id: string | null;
	sync: { status: string; attempts: number; error: string | null } | null;
};
export type PreviewItem = {
	id: string;
	status: string;
	diff: string | null;
	error: string | null;
	operations: Record<string, any>[];
	base_revision: number;
	base_sha256: string | null;
	artifact_sha256: string | null;
	patch_hash: string | null;
};

export async function documentApi(path: string, init: RequestInit = {}) {
	const response = await fetch(`${WEAI_API_BASE_URL}/agent-runtime${path}`, {
		...init,
		credentials: 'include',
		headers: {
			Authorization: `Bearer ${localStorage.token}`,
			...init.headers
		}
	});
	if (!response.ok) {
		let body: any = {};
		try {
			body = await response.json();
		} catch {
			/* use status text */
		}
		throw new Error(body.detail || response.statusText);
	}
	return response.json();
}
