import { describe, expect, it } from 'vitest';
import {
	computeModelBaseDefaults,
	mergeTrackedFiles,
	parseRestoredChatInput,
	partitionPendingOAuthTools
} from './chatLoaderController';

describe('chatLoaderController', () => {
	it('partitions unauthenticated MCP/OAuth tools out of selectedToolIds', () => {
		const { selectedToolIds, pendingOAuthTools } = partitionPendingOAuthTools(
			['builtin_a', 'server:mcp:google-drive'],
			[
				{ id: 'builtin_a', authenticated: true },
				{ id: 'server:mcp:google-drive', name: 'Google Drive', authenticated: false }
			]
		);

		expect(selectedToolIds).toEqual(['builtin_a']);
		expect(pendingOAuthTools).toEqual([
			{
				id: 'server:mcp:google-drive',
				name: 'Google Drive',
				serverId: 'google-drive',
				authType: 'mcp'
			}
		]);
	});

	it('ignores malformed or temporary-chat restored input and parses valid drafts', () => {
		expect(parseRestoredChatInput('{"prompt":"hi"}', true)).toBeNull();
		expect(parseRestoredChatInput('{bad-json', false)).toBeNull();
		expect(
			parseRestoredChatInput(
				JSON.stringify({ prompt: 'hello', webSearchEnabled: true, selectedToolIds: ['t1'] }),
				false
			)
		).toEqual({
			prompt: 'hello',
			files: [],
			selectedToolIds: ['t1'],
			selectedSkillIds: [],
			webSearchEnabled: true,
			codeInterpreterEnabled: false
		});
	});

	it('merges tracked files deduplicated by type and identifier', () => {
		expect(
			mergeTrackedFiles(
				[{ type: 'file', id: 'f1' }, { type: 'file', id: 'f2' }],
				[{ type: 'file', id: 'f1', fresh: true }, { type: 'drive_file', id: 'd1' }]
			)
		).toEqual([
			{ type: 'file', id: 'f1', fresh: true },
			{ type: 'drive_file', id: 'd1' },
			{ type: 'file', id: 'f2' }
		]);
	});

	it('computes model capability-filtered default tools, skills, and features', () => {
		const { defaults } = computeModelBaseDefaults({
			currentModels: [
				{
					id: 'm1',
					info: {
						meta: {
							capabilities: { web_search: true, code_interpreter: false },
							defaultFeatureIds: ['web_search', 'code_interpreter'],
							toolIds: ['t1', 'missing'],
							skillIds: ['s1', 's-inactive']
						}
					}
				}
			],
			availableTools: [{ id: 't1' }],
			availableSkills: [
				{ id: 's1', is_active: true },
				{ id: 's-inactive', is_active: false }
			],
			selectedToolIds: [],
			selectedSkillIds: [],
			settingsTools: [],
			configFeatures: { enable_web_search: true, enable_code_interpreter: true },
			userRole: 'admin',
			userFeaturePermissions: {}
		});

		expect(defaults).toEqual({
			selectedToolIds: ['t1'],
			selectedSkillIds: ['s1'],
			webSearchEnabled: true,
			codeInterpreterEnabled: false
		});
	});
});
