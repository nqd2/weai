import { describe, expect, it, vi } from 'vitest';
import { createA2UIActionHandler, extractChronologicalA2UIPayloads } from './chatA2UIController';

describe('chatA2UIController', () => {
	it('extracts A2UI embeds along the active message branch in chronological order', () => {
		const history = {
			currentId: 'm2',
			messages: {
				m1: {
					id: 'm1',
					parentId: null,
					childrenIds: ['m2', 'm-alt'],
					output: [
						{ embeds: { type: 'a2ui', surfaceId: 's1', messages: [{ beginRendering: { surfaceId: 's1' } }] } }
					]
				},
				'm-alt': {
					id: 'm-alt',
					parentId: 'm1',
					childrenIds: [],
					output: [{ embeds: { type: 'a2ui', surfaceId: 'ignored', messages: [{ id: 'x' }] } }]
				},
				m2: {
					id: 'm2',
					parentId: 'm1',
					childrenIds: [],
					output: [{ embeds: [{ type: 'other' }, { type: 'a2ui', surface_id: 's2', messages: [{ id: 'y' }] }] }]
				}
			}
		};

		const payloads = extractChronologicalA2UIPayloads(history);
		expect(payloads).toEqual([
			{ surfaceId: 's1', messages: [{ beginRendering: { surfaceId: 's1' } }] },
			{ surfaceId: 's2', messages: [{ id: 'y' }] }
		]);
	});

	it('queues A2UI actions while generating and blocks forbidden action names', async () => {
		const enqueueMessage = vi.fn();
		const submitPrompt = vi.fn().mockResolvedValue(undefined);
		const showError = vi.fn();

		const handler = createA2UIActionHandler({
			isReadOnly: () => false,
			getSelectedModels: () => ['gpt-4o'],
			setSelectedModels: vi.fn(),
			getAvailableModelIds: () => ['gpt-4o'],
			getHistory: () => ({
				currentId: 'a1',
				messages: { a1: { id: 'a1', role: 'assistant', done: false } }
			}),
			isMessageQueueEnabled: () => true,
			getChatId: () => 'chat-1',
			enqueueMessage,
			stopResponse: vi.fn().mockResolvedValue(undefined),
			waitForRender: vi.fn().mockResolvedValue(undefined),
			submitPrompt,
			showError,
			translate: (k) => k
		});

		await handler({
			name: 'revision.approve',
			surfaceId: 's1',
			sourceComponentId: 'btn',
			timestamp: '2026-01-01T00:00:00Z',
			context: {}
		});
		expect(showError).toHaveBeenCalledTimes(1);
		expect(enqueueMessage).not.toHaveBeenCalled();

		await handler({
			name: 'submit_filter',
			surfaceId: 's1',
			sourceComponentId: 'btn',
			timestamp: '2026-01-01T00:00:01Z',
			context: { q: 'hi' }
		});
		expect(enqueueMessage).toHaveBeenCalledTimes(1);
		expect(submitPrompt).not.toHaveBeenCalled();
	});
});
