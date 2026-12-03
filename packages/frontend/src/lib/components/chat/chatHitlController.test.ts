import { describe, expect, it, vi } from 'vitest';
import {
	createGenericConfirmController,
	normalizeGenericInputOptions,
	selectActiveHitlConfirmation
} from './chatHitlController';

describe('chatHitlController', () => {
	it('normalizes string and object input options', () => {
		expect(normalizeGenericInputOptions([])).toBeUndefined();
		expect(
			normalizeGenericInputOptions(['alpha', { label: 'Beta', value: 'b' }, { bad: true }])
		).toEqual([
			{ label: 'alpha', value: 'alpha' },
			{ label: 'Beta', value: 'b' }
		]);
	});

	it('deduplicates generic confirmations by interactionId and cancels all cleanly', () => {
		const snapshots: number[] = [];
		const ctrl = createGenericConfirmController((q) => snapshots.push(q.length), () => 'gen-1');
		const cb1 = vi.fn();
		const cb2 = vi.fn();

		ctrl.enqueue({ interactionId: 'i1', kind: 'confirmation', title: 'T1', message: 'M1', callback: cb1 });
		ctrl.enqueue({ interactionId: 'i1', kind: 'confirmation', title: 'Dup', message: 'M1', callback: cb1 });
		ctrl.enqueue({ interactionId: null, kind: 'input', title: 'T2', message: 'M2', callback: cb2 });

		expect(ctrl.getQueue()).toHaveLength(2);
		ctrl.cancelAll();
		expect(ctrl.getQueue()).toHaveLength(0);
		expect(cb1).toHaveBeenCalledWith(false);
		expect(cb2).toHaveBeenCalledWith(false);
	});

	it('prioritizes saved tool approvals over socket interactions and generic confirmations', () => {
		const item = selectActiveHitlConfirmation({
			pendingSavedToolApprovalDetails: {
				message: { id: 'msg-1' },
				callId: 'call-1',
				item: { name: 'mcp_drive_edit', arguments: '{"path":"a.md"}' },
				mandatoryConfirm: false,
				queueTotal: 2
			},
			resolvingSavedToolCallId: null,
			browserInteraction: {
				id: 'sock-1',
				messageId: 'msg-sock-1',
				type: 'confirmation',
				data: { tool_call: { name: 'other_tool' } },
				callback: vi.fn()
			},
			browserInteractions: [],
			genericConfirmQueue: [
				{ id: 'c1', interactionId: null, kind: 'confirmation', title: 'C', message: 'M', callback: vi.fn() }
			],
			enableToolPermissions: true,
			translate: (k) => k,
			resolveSavedToolApproval: vi.fn(),
			approveAlwaysInThisChat: vi.fn(),
			resolveBrowserInteraction: vi.fn(),
			resolveGenericConfirm: vi.fn()
		});

		expect(item?.id).toBe('saved:msg-1:call-1');
		expect(item?.kind).toBe('tool_approval');
		if (item?.kind === 'tool_approval') {
			expect(item.source).toBe('saved');
			expect(item.allowChatWideApproval).toBe(true);
		}
	});
});
