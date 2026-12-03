import { describe, expect, it } from 'vitest';
import {
	formatHitlToolName,
	formatRawToolArguments,
	isMandatoryConfirmToolCall,
	resolveDockKeyAction,
	summarizeToolArguments,
	type DockKeyContext
} from './hitlDock';
import { findPendingToolApproval, findPendingToolApprovalDetails } from './chatToolApproval';

describe('formatHitlToolName', () => {
	it('strips technical prefixes and converts snake_case to Title Case', () => {
		expect(formatHitlToolName('run_workspace_command')).toBe('Run Workspace Command');
		expect(formatHitlToolName('mcp_create_issue')).toBe('Create Issue');
		expect(formatHitlToolName('mcp__github__create_pull_request')).toBe('Create Pull Request');
		expect(formatHitlToolName('gworkspace_sheets_mutate')).toBe('Sheets Mutate');
		expect(formatHitlToolName('writeFile')).toBe('Write File');
		expect(formatHitlToolName('')).toBe('Tool');
	});
});

describe('summarizeToolArguments', () => {
	it('detects filenames for MaterialFileIcon and marks command/code fields as code', () => {
		const rows = summarizeToolArguments(
			'run_workspace_command',
			JSON.stringify({
				command: 'python scripts/export.py --out work/q4_report.xlsx',
				file_path: 'work/reports/q4_report.xlsx',
				timeout_seconds: 60
			})
		);

		expect(rows).toEqual([
			{
				label: 'Command',
				value: 'python scripts/export.py --out work/q4_report.xlsx',
				code: true
			},
			{
				label: 'File Path',
				value: 'work/reports/q4_report.xlsx',
				filename: 'q4_report.xlsx'
			},
			{
				label: 'Timeout Seconds',
				value: '60'
			}
		]);
	});

	it('summarizes nested objects and arrays cleanly without raw JSON blobs', () => {
		const rows = summarizeToolArguments('gsheets_mutate', {
			command: 'batch',
			args: ['-f', 'work/ops.json', '--spreadsheet', 'abc123'],
			metadata: { sheet: 'Revenue', dryRun: false, nested: { a: 1, b: 2 } },
			operations: [
				{ range: 'A1:C5', op: 'set' },
				{ range: 'D1:D5', op: 'clear' }
			]
		});

		const argsRow = rows.find((r) => r.label === 'Args');
		expect(argsRow).toEqual({
			label: 'Args',
			value: '-f work/ops.json --spreadsheet abc123',
			code: true
		});

		const metaRow = rows.find((r) => r.label === 'Metadata');
		expect(metaRow?.value).toBe('3 fields (sheet, dryRun, nested)');
		expect(metaRow?.value).not.toContain('{');

		const opsRow = rows.find((r) => r.label === 'Operations');
		expect(opsRow?.value).toBe('2 items (A1:C5, D1:D5)');
		expect(opsRow?.value).not.toContain('{');
	});

	it('unwraps double-encoded JSON arguments and truncates overly long values', () => {
		const longNote = 'x'.repeat(300);
		const doubleEncoded = JSON.stringify(JSON.stringify({ note: longNote, url: 'https://example.com/a.pdf' }));
		const rows = summarizeToolArguments('notify_user', doubleEncoded);

		expect(rows).toHaveLength(2);
		const urlRow = rows.find((r) => r.label === 'Url');
		expect(urlRow?.filename).toBeUndefined();

		const noteRow = rows.find((r) => r.label === 'Note');
		expect(noteRow?.value.length).toBeLessThanOrEqual(160);
		expect(noteRow?.value.endsWith('…')).toBe(true);
	});

	it('formats raw arguments cleanly for expandable disclosure', () => {
		expect(formatRawToolArguments('{"a":1}')).toBe('{\n  "a": 1\n}');
		expect(formatRawToolArguments(null)).toBe('');
	});
});

describe('isMandatoryConfirmToolCall', () => {
	it('returns true for Workspace/MCP mutations and proposal-bound tool calls', () => {
		expect(isMandatoryConfirmToolCall({ name: 'gworkspace_update' })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'mcp_drive_delete' })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'gsheets_mutate' })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'write_file', workspace_batch_preview: { risk_level: 'high' } })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'write_file', workspace_target: { service: 'sheets' } })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'write_file', workspace_proposal: { token: 'sig' } })).toBe(true);
		expect(isMandatoryConfirmToolCall({ name: 'custom_tool', requires_approval: true })).toBe(true);
	});

	it('returns false for ordinary workspace/local tools without mandatory flags', () => {
		expect(isMandatoryConfirmToolCall({ name: 'run_workspace_command' })).toBe(false);
		expect(isMandatoryConfirmToolCall({ name: 'write_file', requires_approval: false })).toBe(false);
		expect(isMandatoryConfirmToolCall(null)).toBe(false);
	});
});

describe('findPendingToolApproval & findPendingToolApprovalDetails', () => {
	const msg = (id: string, userId: string, output: Record<string, any>[]) => ({
		id,
		user_id: userId,
		role: 'assistant',
		output
	});

	it('preserves backward-compatible findPendingToolApproval shape and exposes full details + queueTotal', () => {
		const pendingItem = {
			type: 'function_call',
			call_id: 'call-1',
			name: 'gsheets_mutate',
			status: 'pending',
			arguments: '{"command":"batch"}',
			workspace_batch_preview: {
				risk_level: 'high',
				destructive: true,
				operation_count: 3,
				file: 'work/batch.json',
				ranges: ['A1:B2']
			}
		};
		const queuedItem = {
			type: 'function_call',
			call_id: 'call-2',
			name: 'write_file',
			status: 'queued',
			arguments: '{"path":"work/out.txt"}'
		};
		const askUserItem = {
			type: 'function_call',
			call_id: 'call-ask',
			name: 'ask_user',
			status: 'pending'
		};
		const completedItem = {
			type: 'function_call',
			call_id: 'call-done',
			name: 'read_file',
			status: 'pending'
		};
		const completedOutput = {
			type: 'function_call_output',
			call_id: 'call-done'
		};

		const message = msg('m-1', 'user-1', [
			completedItem,
			completedOutput,
			askUserItem,
			pendingItem,
			queuedItem
		]);

		expect(findPendingToolApproval([message], 'user-1', 'user-1')).toEqual({
			message,
			callId: 'call-1'
		});

		const details = findPendingToolApprovalDetails([message], 'user-1', 'user-1');
		expect(details).toEqual({
			message,
			callId: 'call-1',
			item: pendingItem,
			queueTotal: 2,
			mandatoryConfirm: true
		});
	});

	it('marks non-mandatory local tools as mandatoryConfirm=false', () => {
		const pendingItem = {
			type: 'function_call',
			call_id: 'call-local',
			name: 'run_workspace_command',
			status: 'requires_approval',
			arguments: '{"command":"ls"}'
		};
		const message = msg('m-2', 'user-1', [pendingItem]);
		const details = findPendingToolApprovalDetails([message], 'user-1');
		expect(details?.queueTotal).toBe(1);
		expect(details?.mandatoryConfirm).toBe(false);
	});
});

describe('resolveDockKeyAction', () => {
	const baseCtx: DockKeyContext = {
		optionCount: 3,
		selectedIndex: 0,
		modalOpen: false,
		isComposing: false,
		hasModifier: false,
		inTextInput: false,
		inDock: false
	};

	it('handles 1/2/3 selection, ArrowUp/ArrowDown wrap-around, Enter, and Escape', () => {
		expect(resolveDockKeyAction('1', baseCtx)).toEqual({ type: 'select', index: 0 });
		expect(resolveDockKeyAction('2', baseCtx)).toEqual({ type: 'select', index: 1 });
		expect(resolveDockKeyAction('3', baseCtx)).toEqual({ type: 'select', index: 2 });
		expect(resolveDockKeyAction('4', baseCtx)).toBeNull();
		expect(resolveDockKeyAction('3', { ...baseCtx, optionCount: 2 })).toBeNull();

		expect(resolveDockKeyAction('ArrowDown', { ...baseCtx, selectedIndex: 0 })).toEqual({
			type: 'move',
			index: 1
		});
		expect(resolveDockKeyAction('ArrowDown', { ...baseCtx, selectedIndex: 2 })).toEqual({
			type: 'move',
			index: 0
		});
		expect(resolveDockKeyAction('ArrowUp', { ...baseCtx, selectedIndex: 0 })).toEqual({
			type: 'move',
			index: 2
		});
		expect(resolveDockKeyAction('Enter', { ...baseCtx, selectedIndex: 1 })).toEqual({
			type: 'select',
			index: 1
		});
		expect(resolveDockKeyAction('Escape', baseCtx)).toEqual({ type: 'cancel' });
	});

	it('blocks all keys when a modal is open, IME is composing, or modifiers are held', () => {
		for (const key of ['1', 'ArrowDown', 'Enter', 'Escape']) {
			expect(resolveDockKeyAction(key, { ...baseCtx, modalOpen: true })).toBeNull();
			expect(resolveDockKeyAction(key, { ...baseCtx, isComposing: true })).toBeNull();
			expect(resolveDockKeyAction(key, { ...baseCtx, hasModifier: true })).toBeNull();
		}
	});

	it('blocks all keys when focus is in an external text input (#chat-input / textarea)', () => {
		const externalInputCtx: DockKeyContext = {
			...baseCtx,
			inTextInput: true,
			inDock: false
		};
		for (const key of ['1', '2', '3', 'ArrowUp', 'ArrowDown', 'Enter', 'Escape']) {
			expect(resolveDockKeyAction(key, externalInputCtx)).toBeNull();
		}
	});

	it('allows Escape inside dock text inputs while preventing digits/Enter from hijacking typing', () => {
		const dockInputCtx: DockKeyContext = {
			...baseCtx,
			inTextInput: true,
			inDock: true
		};
		expect(resolveDockKeyAction('Escape', dockInputCtx)).toEqual({ type: 'cancel' });
		expect(resolveDockKeyAction('1', dockInputCtx)).toBeNull();
		expect(resolveDockKeyAction('2', dockInputCtx)).toBeNull();
		expect(resolveDockKeyAction('Enter', dockInputCtx)).toBeNull();
		expect(resolveDockKeyAction('ArrowDown', dockInputCtx)).toBeNull();
	});

	it('handles all shortcuts when focus is on a non-input element inside the dock', () => {
		const dockButtonCtx: DockKeyContext = {
			...baseCtx,
			inTextInput: false,
			inDock: true
		};
		expect(resolveDockKeyAction('1', dockButtonCtx)).toEqual({ type: 'select', index: 0 });
		expect(resolveDockKeyAction('ArrowDown', dockButtonCtx)).toEqual({ type: 'move', index: 1 });
		expect(resolveDockKeyAction('Enter', dockButtonCtx)).toEqual({ type: 'select', index: 0 });
		expect(resolveDockKeyAction('Escape', dockButtonCtx)).toEqual({ type: 'cancel' });
	});
});
