import { apiFetch } from '$lib/apis/httpClient';

export const getChatConfig = async (token: string) =>
	apiFetch('/chats/config', { method: 'GET', token });

export const updateChatConfig = async (token: string, config: object) =>
	apiFetch('/chats/config', { method: 'POST', token, body: config });

export const createNewChat = async (
	token: string,
	chat: object,
	folderId: string | null,
	variables: object | null = null
) =>
	apiFetch('/chats/new', {
		method: 'POST',
		token,
		body: {
			chat,
			...(variables !== null ? { variables } : {}),
			folder_id: folderId ?? null
		}
	});

export const unarchiveAllChats = async (token: string) =>
	apiFetch('/chats/unarchive/all', { method: 'POST', token });

export const importChats = async (token: string, chats: object[]) =>
	apiFetch('/chats/import', { method: 'POST', token, body: { chats } });

export const getChatById = async (token: string, id: string, signal?: AbortSignal) =>
	apiFetch(`/chats/${id}`, { method: 'GET', token, signal });

export const getChatPinnedStatusById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/pinned`, { method: 'GET', token });

export const toggleChatPinnedStatusById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/pin`, { method: 'POST', token });

export const markChatUnreadById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/unread`, { method: 'POST', token });

export const markChatsRead = async (token: string) =>
	apiFetch('/chats/read', { method: 'POST', token });

export const cloneChatById = async (token: string, id: string, title?: string) =>
	apiFetch(`/chats/${id}/clone`, {
		method: 'POST',
		token,
		body: {
			...(title && { title })
		}
	});

export const forkChatById = async (token: string, id: string, messageId?: string | null) =>
	apiFetch(`/chats/${id}/fork`, {
		method: 'POST',
		token,
		body: {
			message_id: messageId ?? null
		}
	});

export const updateChatFolderIdById = async (token: string, id: string, folderId?: string) =>
	apiFetch(`/chats/${id}/folder`, {
		method: 'POST',
		token,
		body: {
			folder_id: folderId
		}
	});

export const archiveChatById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}/archive`, { method: 'POST', token });

export const updateChatById = async (
	token: string,
	id: string,
	chat: object,
	variables: object | null = null
) =>
	apiFetch(`/chats/${id}`, {
		method: 'POST',
		token,
		body: {
			chat,
			...(variables !== null ? { variables } : {})
		}
	});

export const updateChatParams = async (
	token: string,
	id: string,
	params: Record<string, unknown>
) =>
	apiFetch(`/chats/${id}/params`, {
		method: 'PATCH',
		token,
		body: params
	});

export const compactChatById = async (token: string, id: string, model?: string | null) =>
	apiFetch(`/chats/${id}/compact`, {
		method: 'POST',
		token,
		body: { model }
	});

export const deleteChatMessageById = async (token: string, id: string, messageId: string) =>
	apiFetch(`/chats/${id}/messages/${messageId}`, { method: 'DELETE', token });

export const resolveChatMessageToolCall = async (
	token: string,
	id: string,
	messageId: string,
	callId: string,
	action: 'approve' | 'reject' | 'answer',
	options: { answers?: unknown; timed_out?: boolean; reason?: string } = {},
	reason?: string
) => {
	const resolvedReason =
		typeof reason === 'string' && reason.trim().length > 0
			? reason.trim()
			: typeof options?.reason === 'string' && options.reason.trim().length > 0
				? options.reason.trim()
				: undefined;
	const { reason: _ignoredReason, ...restOptions } = options ?? {};

	return apiFetch(`/chats/${id}/messages/${messageId}/resolve`, {
		method: 'POST',
		token,
		body: {
			call_id: callId,
			action,
			...restOptions,
			...(resolvedReason ? { reason: resolvedReason } : {})
		}
	});
};

export const deleteChatById = async (token: string, id: string) =>
	apiFetch(`/chats/${id}`, { method: 'DELETE', token });

export const deleteAllChats = async (token: string) =>
	apiFetch('/chats/', { method: 'DELETE', token });

export const archiveAllChats = async (token: string) =>
	apiFetch('/chats/archive/all', { method: 'POST', token });
