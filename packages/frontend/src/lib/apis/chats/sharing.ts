import { apiFetch } from '$lib/apis/httpClient';
import { getTimeRange } from '$lib/utils/dateTime';

export const unshareAllChats = async (token: string) =>
	apiFetch('/chats/share/all', { method: 'DELETE', token });

export const getSharedChatList = async (token: string = '', page: number = 1, filter?: object) => {
	const searchParams = new URLSearchParams();
	searchParams.append('page', `${page}`);

	if (filter) {
		Object.entries(filter).forEach(([key, value]) => {
			if (value !== undefined && value !== null) {
				searchParams.append(key, value.toString());
			}
		});
	}

	const res = await apiFetch<any[]>('/chats/shared', {
		method: 'GET',
		token,
		query: searchParams
	});

	return (res ?? []).map((chat) => ({
		...chat,
		time_range: getTimeRange(chat.updated_at)
	}));
};

export const getChatByShareId = async (token: string, share_id: string) =>
	apiFetch(`/chats/share/${share_id}`, { method: 'GET', token });

export const cloneSharedChatById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/clone/shared`, { method: 'POST', token });

export const shareChatById = async (token: string, id: string, shareMode?: 'continue' | null) =>
	apiFetch(`/chats/${id}/share`, {
		method: 'POST',
		token,
		body: { share_mode: shareMode }
	});

export const deleteSharedChatById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/share`, { method: 'DELETE', token });

export const updateChatAccessGrants = async (
	token: string,
	id: string,
	accessGrants: object[],
	shareMode?: 'continue' | null
) =>
	apiFetch(`/chats/shared/${id}/access/update`, {
		method: 'POST',
		token,
		body: {
			access_grants: accessGrants,
			share_mode: shareMode
		}
	});

export const getChatAccessGrants = async (token: string, id: string) =>
	apiFetch(`/chats/shared/${id}/access`, { method: 'GET', token });
