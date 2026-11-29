type DraftStorage = Pick<Storage, 'setItem' | 'removeItem'>;

export function prepareChatInputDraft<T extends { files: any[] }>(input: T): T {
	return {
		...input,
		files: input.files
			.filter((file) => file.type !== 'image' && !(file.file instanceof File))
			.map((file) => ({ ...file, user: undefined, access_grants: undefined }))
	};
}

/** Explicit navigation preserves uploaded attachments, including images. */
export function prepareOAuthChatInputDraft<T extends { files: any[] }>(input: T): T {
	return { ...input, files: input.files.map((item) => {
		const { file, user, access_grants, headers, ...reference } = item;
		const stable = reference.id || reference.file_id || (reference.url && !reference.url.startsWith('blob:'));
		if (reference.status === 'uploading' || reference.status === 'processing' ||
			((reference.type === 'image' || (typeof File !== 'undefined' && file instanceof File)) && !stable)) {
			throw new Error('Finish uploading attachments before connecting Google Drive. Your draft is still here.');
		}
		return reference;
	}) };
}

export function createChatDraftController(storage: DraftStorage) {
	let pendingWrite: ReturnType<typeof setTimeout> | null = null;

	function cancelPendingWrite() {
		if (pendingWrite) clearTimeout(pendingWrite);
		pendingWrite = null;
	}

	function keyFor(chatId: string | null) {
		return `chat-input${chatId ? `-${chatId}` : ''}`;
	}

	async function save(draft: { prompt: string | null }, chatId: string | null = null, debounce = true) {
		cancelPendingWrite();
		const key = keyFor(chatId);
		if (draft.prompt !== null && draft.prompt.length < 5000) {
			const write = () => storage.setItem(key, JSON.stringify(draft));
			if (debounce) pendingWrite = setTimeout(write, 500);
			else write();
		} else {
			storage.removeItem(key);
		}
	}

	async function clear(chatId: string | null = null) {
		cancelPendingWrite();
		storage.removeItem(keyFor(chatId));
	}

	async function saveForOAuth(draft: { prompt: string | null }, chatId: string | null = null) {
		cancelPendingWrite();
		const serialized = JSON.stringify(draft);
		if (serialized.length > 95_000) throw new Error('This draft is too large to preserve while connecting. Shorten it before continuing.');
		storage.setItem(keyFor(chatId), serialized);
	}

	return { save, clear, saveForOAuth };
}
