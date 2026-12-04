import { apiFetch } from '$lib/apis/httpClient';

export type KnowledgeMeta = {
	max_file_count: number | null;
	max_file_size: number | null;
};

export type KnowledgeUpdateForm = {
	meta?: KnowledgeMeta;
	name?: string;
	description?: string;
	data?: object;
};

export const createNewKnowledge = async (
	token: string,
	name: string,
	description: string,
	accessGrants: object[],
	meta?: KnowledgeMeta
) =>
	apiFetch('/knowledge/create', {
		method: 'POST',
		token,
		body: {
			name,
			description,
			access_grants: accessGrants,
			meta
		}
	});

export const getKnowledgeBases = async (token: string = '', page: number | null = null) => {
	const searchParams = new URLSearchParams();
	if (page) searchParams.append('page', page.toString());

	return apiFetch('/knowledge/', {
		method: 'GET',
		token,
		query: searchParams
	});
};

export const searchKnowledgeBases = async (
	token: string = '',
	query: string | null = null,
	viewOption: string | null = null,
	page: number | null = null,
	source: string | null = null,
	orderBy: string | null = null,
	direction: string | null = null,
	signal?: AbortSignal
) => {
	const searchParams = new URLSearchParams();
	if (query) searchParams.append('query', query);
	if (viewOption) searchParams.append('view_option', viewOption);
	if (source) searchParams.append('source', source);
	if (page) searchParams.append('page', page.toString());
	if (orderBy) searchParams.append('order_by', orderBy);
	if (direction) searchParams.append('direction', direction);

	return apiFetch('/knowledge/search', {
		method: 'GET',
		token,
		signal,
		query: searchParams
	});
};

export const getKnowledgeById = async (token: string, id: string) =>
	apiFetch(`/knowledge/${id}`, { method: 'GET', token });

export const updateKnowledgeById = async (
	token: string,
	id: string,
	form: KnowledgeUpdateForm
) =>
	apiFetch(`/knowledge/${id}/update`, {
		method: 'POST',
		token,
		body: {
			name: form?.name ? form.name : undefined,
			description: form?.description ? form.description : undefined,
			data: form?.data ? form.data : undefined,
			meta: form.meta
		}
	});

export const updateKnowledgeAccessGrants = async (
	token: string,
	id: string,
	accessGrants: any[]
) =>
	apiFetch(`/knowledge/${id}/access/update`, {
		method: 'POST',
		token,
		body: { access_grants: accessGrants }
	});

export const resetKnowledgeById = async (token: string, id: string) =>
	apiFetch(`/knowledge/${id}/reset`, { method: 'POST', token });

export const deleteKnowledgeById = async (token: string, id: string) =>
	apiFetch(`/knowledge/${id}/delete`, { method: 'DELETE', token });

export const reindexKnowledgeFiles = async (token: string) =>
	apiFetch('/knowledge/reindex', { method: 'POST', token });

export const reindexKnowledgeMetadata = async (token: string) =>
	apiFetch('/knowledge/metadata/reindex', { method: 'POST', token });

export const exportKnowledgeById = async (token: string, id: string) =>
	apiFetch<Blob>(`/knowledge/${id}/export`, {
		method: 'GET',
		token,
		responseType: 'blob'
	});
