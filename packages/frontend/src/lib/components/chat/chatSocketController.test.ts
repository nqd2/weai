import { describe, expect, it, vi } from 'vitest';
import {
	createTypingPresenceController,
	createWindowPromptMessageHandler
} from './chatSocketController';

describe('chatSocketController', () => {
	it('throttles typing emissions and expires remote typing users after timeout', () => {
		vi.useFakeTimers();
		let nowMs = 10000;
		const emit = vi.fn();
		let latestTyping: any[] = [];

		const ctrl = createTypingPresenceController({
			getSocket: () => ({ connected: true, emit }),
			getJoinedChatId: () => 'c1',
			getCurrentChatId: () => 'c1',
			isReadOnly: () => false,
			getCurrentUserId: () => 'me',
			onTypingUsersChange: (users) => (latestTyping = users),
			onLiveParticipantsChange: vi.fn(),
			now: () => nowMs
		});

		ctrl.emitTyping(true);
		ctrl.emitTyping(true); // throttled within 2000ms
		expect(emit).toHaveBeenCalledTimes(1);

		nowMs += 2500;
		ctrl.emitTyping(false);
		expect(emit).toHaveBeenCalledTimes(2);

		ctrl.handleTypingEvent({
			user: { id: 'other', name: 'Bob' },
			data: { data: { typing: true } }
		});
		expect(latestTyping).toEqual([{ id: 'other', name: 'Bob' }]);

		vi.advanceTimersByTime(5000);
		expect(latestTyping).toEqual([]);
		vi.useRealTimers();
	});

	it('rejects untrusted cross-origin prompt messages and requires confirmation for embed iframes', async () => {
		const submitPrompt = vi.fn();
		let pendingConfirm: (() => Promise<void>) | null = null;
		const confirmEmbedPrompt = vi.fn((_text: string, onConfirm: () => Promise<void>) => {
			pendingConfirm = onConfirm;
		});

		const handler = createWindowPromptMessageHandler({
			getOrigin: () => 'https://app.example.com',
			isOwnEmbed: (src) => src === 'embed-win',
			allowSandboxSameOrigin: () => false,
			getCurrentPrompt: () => 'draft',
			submitPrompt,
			setComposerTextAndFocus: vi.fn(),
			hasChatInputElement: () => true,
			confirmEmbedPrompt,
			waitForRender: vi.fn().mockResolvedValue(undefined)
		});

		await handler({
			origin: 'https://evil.example.com',
			source: 'stranger',
			data: { type: 'input:prompt:submit', text: 'pwn' }
		});
		expect(submitPrompt).not.toHaveBeenCalled();

		await handler({
			origin: 'null',
			source: 'embed-win',
			data: { type: 'input:prompt:submit', text: 'from embed' }
		});
		expect(confirmEmbedPrompt).toHaveBeenCalledTimes(1);
		expect(submitPrompt).not.toHaveBeenCalled();
		await pendingConfirm?.();
		expect(submitPrompt).toHaveBeenCalledWith('from embed');
	});
});
