import { WEAI_API_BASE_URL } from '$lib/constants';
import { apiFetch } from '$lib/apis/httpClient';

export const validateKnowledgeUpload = async (
	token: string,
	id: string,
	count: number,
	removedFileIds: string[] = [],
	fileSize?: number
) =>
	apiFetch(`/knowledge/${id}/files/validate`, {
		method: 'POST',
		token,
		body: {
			count,
			removed_file_ids: removedFileIds,
			file_size: fileSize
		}
	});

export const searchKnowledgeFiles = async (
	token: string,
	query?: string | null,
	viewOption?: string | null,
	orderBy?: string | null,
	direction?: string | null,
	page: number = 1,
	includeContent: boolean = false
) => {
	const searchParams = new URLSearchParams();
	if (query) searchParams.append('query', query);
	if (viewOption) searchParams.append('view_option', viewOption);
	if (orderBy) searchParams.append('order_by', orderBy);
	if (direction) searchParams.append('direction', direction);
	searchParams.append('page', page.toString());
	if (includeContent) searchParams.append('include_content', 'true');

	return apiFetch('/knowledge/search/files', {
		method: 'GET',
		token,
		query: searchParams
	});
};

export const searchKnowledgeFilesById = async (
	token: string,
	id: string,
	query?: string | null,
	viewOption?: string | null,
	orderBy?: string | null,
	direction?: string | null,
	page: number = 1,
	directoryId?: string | null,
	includeContent: boolean = false
) => {
	const searchParams = new URLSearchParams();
	if (query) searchParams.append('query', query);
	if (viewOption) searchParams.append('view_option', viewOption);
	if (orderBy) searchParams.append('order_by', orderBy);
	if (direction) searchParams.append('direction', direction);
	searchParams.append('page', page.toString());
	if (directoryId !== undefined) {
		searchParams.append('directory_id', directoryId ?? '');
	}
	if (includeContent) searchParams.append('include_content', 'true');

	return apiFetch(`/knowledge/${id}/files`, {
		method: 'GET',
		token,
		query: searchParams
	});
};

export const getPendingKnowledgeFiles = async (token: string, id: string) =>
	apiFetch(`/knowledge/${id}/files/pending`, { method: 'GET', token });

export const streamPendingKnowledgeFiles = async (token: string, id: string) => {
	const res = await fetch(`${WEAI_API_BASE_URL}/knowledge/${id}/files/pending?stream=true`, {
		method: 'GET',
		headers: {
			Accept: 'text/event-stream',
			authorization: `Bearer ${token}`
		}
	});

	if (!res.ok) {
		throw new Error('Failed to stream pending files');
	}

	return res;
};

export const addFileToKnowledgeById = async (
	token: string,
	id: string,
	fileId: string,
	directoryId?: string | null
) => {
	const body: Record<string, string> = { file_id: fileId };
	if (directoryId) body.directory_id = directoryId;

	return apiFetch(`/knowledge/${id}/file/add`, {
		method: 'POST',
		token,
		body
	});
};

export const updateFileFromKnowledgeById = async (token: string, id: string, fileId: string) =>
	apiFetch(`/knowledge/${id}/file/update`, {
		method: 'POST',
		token,
		body: { file_id: fileId }
	});

export const removeFileFromKnowledgeById = async (token: string, id: string, fileId: string) =>
	apiFetch(`/knowledge/${id}/file/remove`, {
		method: 'POST',
		token,
		body: { file_id: fileId }
	});

export const syncKnowledgeDiff = async (
	token: string,
	id: string,
	manifest: Array<{ filename: string; path: string; checksum: string; size: number }>
) =>
	apiFetch(`/knowledge/${id}/sync/diff`, {
		method: 'POST',
		token,
		body: { manifest }
	});

export const syncKnowledgeCleanup = async (
	token: string,
	id: string,
	fileIds: string[],
	dirIds: string[] = []
) =>
	apiFetch(`/knowledge/${id}/sync/cleanup`, {
		method: 'POST',
		token,
		body: { file_ids: fileIds, dir_ids: dirIds }
	});

export const createKnowledgeDirectory = async (
	token: string,
	id: string,
	name: string,
	parentId?: string | null
) => {
	const body: Record<string, string | null> = { name };
	if (parentId) body.parent_id = parentId;

	return apiFetch(`/knowledge/${id}/dirs/create`, {
		method: 'POST',
		token,
		body
	});
};

export const updateKnowledgeDirectory = async (
	token: string,
	id: string,
	dirId: string,
	form: { name?: string; parent_id?: string | null }
) =>
	apiFetch(`/knowledge/${id}/dirs/${dirId}/update`, {
		method: 'POST',
		token,
		body: form
	});

export const deleteKnowledgeDirectory = async (
	token: string,
	id: string,
	dirId: string,
	moveFiles: boolean = true
) =>
	apiFetch(`/knowledge/${id}/dirs/${dirId}/delete`, {
		method: 'DELETE',
		token,
		query: { move_files: moveFiles }
	});

export const moveFileInKnowledge = async (
	token: string,
	id: string,
	fileId: string,
	directoryId?: string | null
) =>
	apiFetch(`/knowledge/${id}/file/move`, {
		method: 'POST',
		token,
		body: {
			file_id: fileId,
			directory_id: directoryId ?? null
		}
	});
