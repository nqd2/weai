import { apiFetch } from '$lib/apis/httpClient';
import { getTimeRange } from '$lib/utils/dateTime';

export const getAllTags = async (token: string) =>
	apiFetch('/chats/all/tags', { method: 'GET', token });

export const getChatListByTagName = async (token: string = '', tagName: string) => {
	const res = await apiFetch<any[]>('/chats/tags', {
		method: 'POST',
		token,
		body: { name: tagName }
	});

	return (res ?? []).map((chat) => ({
		...chat,
		time_range: getTimeRange(chat.updated_at)
	}));
};

export const getTagsById = async (token: string, id: string, signal?: AbortSignal) =>
	apiFetch(`/chats/${id}/tags`, { method: 'GET', token, signal });

export const addTagById = async (token: string, id: string, tagName: string) =>
	apiFetch(`/chats/${id}/tags`, {
		method: 'POST',
		token,
		body: { name: tagName }
	});

export const deleteTagById = async (token: string, id: string, tagName: string) =>
	apiFetch(`/chats/${id}/tags`, {
		method: 'DELETE',
		token,
		body: { name: tagName }
	});
