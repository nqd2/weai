import { WEAI_API_BASE_URL } from '$lib/constants';
import { apiFetch, getErrorDetail } from '$lib/apis/httpClient';

export const exportChatStats = async (token: string, page: number = 1, params: object = {}) => {
	const searchParams = new URLSearchParams();
	searchParams.append('page', `${page}`);

	if (params) {
		for (const [key, value] of Object.entries(params)) {
			searchParams.append(key, `${value}`);
		}
	}

	return apiFetch('/chats/stats/export', {
		method: 'GET',
		token,
		query: searchParams
	});
};

export const exportSingleChatStats = async (token: string, chatId: string) =>
	apiFetch(`/chats/stats/export/${encodeURIComponent(chatId)}`, {
		method: 'GET',
		token
	});

export const downloadChatStats = async (
	token: string = '',
	updated_at: number | null = null
): Promise<[Response | null, AbortController]> => {
	const controller = new AbortController();
	let error = null;

	let url = `${WEAI_API_BASE_URL}/chats/stats/export?stream=true`;
	if (updated_at) url += `&updated_at=${updated_at}`;

	const res = await fetch(url, {
		signal: controller.signal,
		method: 'GET',
		headers: {
			'Content-Type': 'application/json',
			Authorization: `Bearer ${token}`
		}
	}).catch((err) => {
		console.error(err);
		error = getErrorDetail(err);
		return null;
	});

	if (error) {
		throw error;
	}

	return [res, controller];
};
