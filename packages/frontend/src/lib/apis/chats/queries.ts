import { WEAI_API_BASE_URL } from '$lib/constants';
import { apiFetch } from '$lib/apis/httpClient';
import { getTimeRange } from '$lib/utils/dateTime';

const withTimeRange = (chats: any[] | null) => {
	if (!chats) {
		return [];
	}

	return chats.map((chat) => ({
		...chat,
		time_range: getTimeRange(chat.updated_at)
	}));
};

const buildPagedFilterParams = (page: number, filter?: object): URLSearchParams => {
	const searchParams = new URLSearchParams();
	searchParams.append('page', `${page}`);

	if (filter) {
		Object.entries(filter).forEach(([key, value]) => {
			if (value !== undefined && value !== null) {
				searchParams.append(key, value.toString());
			}
		});
	}

	return searchParams;
};

export const getChatList = async (
	token: string = '',
	page: number | null = null,
	include_pinned: boolean = false,
	include_folders: boolean = false
) => {
	const searchParams = new URLSearchParams();

	if (page !== null) {
		searchParams.append('page', `${page}`);
	}

	if (include_folders) {
		searchParams.append('include_folders', 'true');
	}

	if (include_pinned) {
		searchParams.append('include_pinned', 'true');
	}

	const res = await apiFetch<any[]>('/chats/', {
		method: 'GET',
		token,
		query: searchParams
	});

	return withTimeRange(res);
};

export const getChatListByUserId = async (
	token: string = '',
	userId: string,
	page: number = 1,
	filter?: object
) => {
	const res = await apiFetch<any[]>(`/chats/list/user/${userId}`, {
		method: 'GET',
		token,
		query: buildPagedFilterParams(page, filter)
	});

	return withTimeRange(res);
};

export const getArchivedChatList = async (
	token: string = '',
	page: number = 1,
	filter?: object
) => {
	const res = await apiFetch<any[]>('/chats/archived', {
		method: 'GET',
		token,
		query: buildPagedFilterParams(page, filter)
	});

	return withTimeRange(res);
};

export const getArchivedChatCount = async (token: string = '') =>
	apiFetch('/chats/archived/count', { method: 'GET', token });

export const getAllChats = async (token: string) => {
	const res = await fetch(`${WEAI_API_BASE_URL}/chats/all`, {
		method: 'GET',
		headers: {
			Accept: 'application/x-ndjson',
			...(token && { authorization: `Bearer ${token}` })
		}
	});

	if (!res.ok) {
		const err = await res.json();
		console.error(err);
		throw err;
	}

	const reader = res.body?.getReader();
	if (!reader) {
		throw new Error('Response body is not readable');
	}

	const decoder = new TextDecoder();
	const chats: object[] = [];
	let buffer = '';

	while (true) {
		const { done, value } = await reader.read();
		if (done) break;

		buffer += decoder.decode(value, { stream: true });
		const lines = buffer.split('\n');
		buffer = lines.pop() ?? '';

		for (const line of lines) {
			const trimmed = line.trim();
			if (trimmed) {
				chats.push(JSON.parse(trimmed));
			}
		}
	}

	const remaining = buffer.trim();
	if (remaining) {
		chats.push(JSON.parse(remaining));
	}

	return chats;
};

export const getChatSearchSnippet = async (token: string, id: string, text: string) =>
	apiFetch<string | null>(`/chats/${id}/search/snippet`, {
		method: 'GET',
		token,
		query: { text }
	});

export const getChatListBySearchText = async (token: string, text: string, page: number = 1) => {
	const res = await apiFetch<any[]>('/chats/search', {
		method: 'GET',
		token,
		query: { text, page }
	});

	return withTimeRange(res);
};

export const getChatsByFolderId = async (token: string, folderId: string) =>
	apiFetch(`/chats/folder/${folderId}`, { method: 'GET', token });

export const getChatListByFolderId = async (token: string, folderId: string, page: number = 1) => {
	const searchParams = new URLSearchParams();
	if (page !== null) {
		searchParams.append('page', `${page}`);
	}

	return apiFetch(`/chats/folder/${folderId}/list`, {
		method: 'GET',
		token,
		query: searchParams
	});
};

export const getAllArchivedChats = async (token: string) =>
	apiFetch('/chats/all/archived', { method: 'GET', token });

export const getAllUserChats = async (token: string) =>
	apiFetch('/chats/all/db', { method: 'GET', token });

export const getPinnedChatList = async (token: string = '') => {
	const res = await apiFetch<any[]>('/chats/pinned', { method: 'GET', token });
	return withTimeRange(res);
};
