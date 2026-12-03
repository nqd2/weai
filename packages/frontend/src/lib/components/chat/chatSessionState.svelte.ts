import { getContext, setContext } from 'svelte';
import type { Model } from '$lib/stores';

export const CHAT_SESSION_CONTEXT_KEY = Symbol('weai-chat-session');

export interface ChatHistory {
	currentId: string | null;
	messages: Record<string, any>;
}

export interface ComposerHandlers {
	focus: (options?: FocusOptions) => void;
	setText: (text?: string) => void;
	setTextHandler: (text?: string, cb?: (text: string) => void) => Promise<void>;
	showStatus: () => Promise<void>;
	uploadPendingFiles: (sessionId: string) => Promise<boolean>;
}

/**
 * Replaces imperative `bind:this={messageInput}` calls so empty->active
 * transitions never drop or target a stale component reference.
 */
export class ComposerCommandChannel {
	private handlers = $state.raw<ComposerHandlers | null>(null);
	private pendingFocus: FocusOptions | null = null;
	private pendingText: string | null = null;

	register(handlers: ComposerHandlers): () => void {
		this.handlers = handlers;
		if (this.pendingText !== null) {
			const text = this.pendingText;
			this.pendingText = null;
			handlers.setText(text);
		}
		if (this.pendingFocus !== null) {
			const opts = this.pendingFocus;
			this.pendingFocus = null;
			handlers.focus(opts);
		}
		return () => {
			if (this.handlers === handlers) {
				this.handlers = null;
			}
		};
	}

	focus(options: FocusOptions = {}): void {
		if (this.handlers) {
			this.handlers.focus(options);
		} else {
			this.pendingFocus = options;
		}
	}

	setText(text = ''): void {
		if (this.handlers) {
			this.handlers.setText(text);
		} else {
			this.pendingText = text;
		}
	}

	async setTextHandler(text?: string, cb?: (text: string) => void): Promise<void> {
		if (this.handlers) {
			await this.handlers.setTextHandler(text, cb);
		}
	}

	async showStatus(): Promise<void> {
		if (this.handlers) {
			await this.handlers.showStatus();
		}
	}

	async uploadPendingFiles(sessionId: string): Promise<boolean> {
		if (this.handlers) {
			return await this.handlers.uploadPendingFiles(sessionId);
		}
		return false;
	}
}

export interface ChatSessionInit {
	history?: ChatHistory;
	selectedModels?: string[];
	params?: Record<string, any>;
}

/**
 * Shared Svelte 5 Runes session state for Chat, Placeholder, SideChat,
 * ChatComposerHost, ChatModals, and MessageInput sub-components.
 */
export class ChatSessionState {
	// Keep history shallow ($state.raw) to avoid deep-proxy overhead on large message trees.
	history = $state.raw<ChatHistory>({ messages: {}, currentId: null });
	prompt = $state('');
	files = $state<any[]>([]);
	chatFiles = $state<any[]>([]);
	params = $state<Record<string, any>>({});
	selectedModels = $state<string[]>(['']);
	atSelectedModel = $state<Model | undefined>(undefined);
	selectedToolIds = $state<string[]>([]);
	selectedSkillIds = $state<string[]>([]);
	webSearchEnabled = $state(false);
	codeInterpreterEnabled = $state(false);
	autoScroll = $state(true);
	showCommands = $state(false);
	dragged = $state(false);
	chatVariables = $state<Record<string, any>>({});
	showChatVariablesModal = $state(false);

	readonly selectedModelIdx = $derived(Math.max(0, this.selectedModels.length - 1));
	readonly selectedModelIds = $derived(
		this.atSelectedModel !== undefined ? [this.atSelectedModel.id] : this.selectedModels
	);

	readonly composer = new ComposerCommandChannel();

	constructor(init: ChatSessionInit = {}) {
		if (init.history) this.history = init.history;
		if (init.selectedModels) this.selectedModels = init.selectedModels;
		if (init.params) this.params = init.params;
	}

	touchHistory(): void {
		this.history = { ...this.history };
	}
}

export const setChatSessionContext = (session: ChatSessionState): ChatSessionState => {
	setContext(CHAT_SESSION_CONTEXT_KEY, session);
	return session;
};

export const getChatSessionContext = (): ChatSessionState =>
	getContext<ChatSessionState>(CHAT_SESSION_CONTEXT_KEY);
