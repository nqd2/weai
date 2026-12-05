export interface TypingUser {
	id: string;
	name: string;
}

export interface TypingPresenceDeps {
	getSocket: () => any;
	getJoinedChatId: () => string;
	getCurrentChatId: () => string;
	isReadOnly: () => boolean;
	getCurrentUserId: () => string | undefined;
	onTypingUsersChange: (users: TypingUser[]) => void;
	onLiveParticipantsChange: (users: TypingUser[]) => void;
	now?: () => number;
}

export const createTypingPresenceController = (deps: TypingPresenceDeps) => {
	const now = deps.now ?? (() => Date.now());
	let typingUsers: TypingUser[] = [];
	let typingUsersTimeout: Record<string, ReturnType<typeof setTimeout>> = {};
	let lastTypingEmit = 0;

	const setTypingUsers = (next: TypingUser[]) => {
		typingUsers = next;
		deps.onTypingUsersChange(typingUsers);
	};

	const emitTyping = (typing: boolean) => {
		const socket = deps.getSocket();
		const joinedChatId = deps.getJoinedChatId();
		if (!socket?.connected || !joinedChatId) return;
		if (typing && (joinedChatId !== deps.getCurrentChatId() || deps.isReadOnly())) return;
		if (typing ? now() - lastTypingEmit < 2000 : !lastTypingEmit) return;
		lastTypingEmit = typing ? now() : 0;
		socket.emit('events:chat', {
			chat_id: joinedChatId,
			data: { type: 'typing', data: { typing } }
		});
	};

	const removeTypingUser = (id: string) => {
		clearTimeout(typingUsersTimeout[id]);
		delete typingUsersTimeout[id];
		setTypingUsers(typingUsers.filter((user) => user.id !== id));
	};

	const clearTyping = () => {
		emitTyping(false);
		Object.values(typingUsersTimeout).forEach(clearTimeout);
		typingUsersTimeout = {};
		setTypingUsers([]);
		lastTypingEmit = 0;
	};

	const clearPresence = () => {
		deps.onLiveParticipantsChange([]);
	};

	const handlePresenceEvent = (event: any) => {
		const socket = deps.getSocket();
		if (
			!socket?.connected ||
			event.chat_id !== deps.getCurrentChatId() ||
			event.chat_id !== deps.getJoinedChatId()
		) {
			return;
		}
		const currentUserId = deps.getCurrentUserId();
		deps.onLiveParticipantsChange(
			(event.data?.data?.users ?? []).filter((person: TypingUser) => person.id !== currentUserId)
		);
	};

	const handleTypingEvent = (event: any) => {
		const sender = event.user;
		if (!sender?.id || sender.id === deps.getCurrentUserId() || deps.isReadOnly()) return;

		if (event.data?.data?.typing) {
			if (!typingUsers.some((entry) => entry.id === sender.id)) {
				setTypingUsers([...typingUsers, { id: sender.id, name: sender.name }]);
			}
			clearTimeout(typingUsersTimeout[sender.id]);
			typingUsersTimeout[sender.id] = setTimeout(() => removeTypingUser(sender.id), 5000);
		} else {
			removeTypingUser(sender.id);
		}
	};

	return {
		emitTyping,
		removeTypingUser,
		clearTyping,
		clearPresence,
		handlePresenceEvent,
		handleTypingEvent
	};
};

export interface WindowPromptMessageDeps {
	getOrigin: () => string;
	isOwnEmbed: (source: unknown) => boolean;
	allowSandboxSameOrigin: () => boolean;
	getCurrentPrompt: () => string;
	submitPrompt: (text: string) => Promise<unknown> | void;
	setComposerTextAndFocus: (text?: string) => void;
	hasChatInputElement: () => boolean;
	confirmEmbedPrompt: (text: string, onConfirm: () => Promise<void>) => void;
	waitForRender: () => Promise<void>;
}

const PROMPT_MESSAGE_TYPES = ['input:prompt', 'input:prompt:submit', 'action:submit'];

export const createWindowPromptMessageHandler = (deps: WindowPromptMessageDeps) => {
	return async (event: {
		origin: string;
		source: unknown;
		data: {
			type: string;
			text?: string;
			toolId?: string;
			error?: string | null;
		};
	}): Promise<void> => {
		const isSameOrigin = event.origin === deps.getOrigin();
		const type = event.data?.type;
		const isTrusted =
			isSameOrigin || deps.isOwnEmbed(event.source) || deps.allowSandboxSameOrigin();

		if (!isSameOrigin && !PROMPT_MESSAGE_TYPES.includes(type)) {
			return;
		}
		if (PROMPT_MESSAGE_TYPES.includes(type) && !isTrusted) {
			return;
		}

		if (type === 'action:submit') {
			const prompt = deps.getCurrentPrompt();
			if (prompt !== '') {
				if (isSameOrigin) {
					await deps.waitForRender();
					await deps.submitPrompt(prompt);
				} else {
					deps.confirmEmbedPrompt(prompt, async () => {
						await deps.waitForRender();
						await deps.submitPrompt(prompt);
					});
				}
			}
		}

		if (type === 'input:prompt') {
			if (deps.hasChatInputElement()) {
				deps.setComposerTextAndFocus(event.data.text);
			}
		}

		if (type === 'input:prompt:submit') {
			if (event.data.text !== '') {
				const embedText = event.data.text ?? '';
				if (isSameOrigin) {
					await deps.waitForRender();
					await deps.submitPrompt(embedText);
				} else {
					deps.confirmEmbedPrompt(embedText, async () => {
						await deps.waitForRender();
						await deps.submitPrompt(embedText);
					});
				}
			}
		}
	};
};
