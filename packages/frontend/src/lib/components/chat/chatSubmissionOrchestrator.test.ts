import { describe, expect, it } from 'vitest';
import {
	buildAssistantResponseEntries,
	collectTrackedChatFiles
} from './chatSubmissionOrchestrator';

describe('chatSubmissionOrchestrator', () => {
	it('collects non-image chat files without duplicates', () => {
		const existing = [{ type: 'file', id: 'f1', content_type: 'application/pdf' }];
		const incoming = [
			{ type: 'file', id: 'f1', content_type: 'application/pdf' },
			{ type: 'file', id: 'img1', content_type: 'image/png' },
			{ type: 'doc', id: 'd1' }
		];

		expect(collectTrackedChatFiles(existing, incoming)).toEqual([
			{ type: 'file', id: 'f1', content_type: 'application/pdf' },
			{ type: 'doc', id: 'd1' }
		]);
	});

	it('builds assistant response placeholders and messageIdsList per selected model', () => {
		let seq = 0;
		const result = buildAssistantResponseEntries({
			selectedModelIds: ['m1', 'missing', 'm2'],
			availableModels: [
				{ id: 'm1', name: 'Model One' },
				{ id: 'm2', name: 'Model Two' }
			],
			parentId: 'u1',
			userId: 'user-1',
			createId: () => `resp-${++seq}`,
			timestampSeconds: 12345
		});

		expect(result.responseMessages).toHaveLength(2);
		expect(result.messageIdsList).toEqual([
			{ model_id: 'm1', message_id: 'resp-1', modelIdx: 0 },
			{ model_id: 'm2', message_id: 'resp-2', modelIdx: 2 }
		]);
		expect(result.responseMessageIds).toEqual({
			'm1-0': 'resp-1',
			'm2-2': 'resp-2'
		});
	});
});
