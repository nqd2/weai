import { describe, expect, it } from 'vitest';
import { decode } from 'html-entities';
import {
	buildOutputDisplayItems,
	extractA2UIEmbedsFromOutput,
	type OutputItem
} from './structuredOutput';
import { processResponseContent, replaceOutsideCode, replaceTokens } from '$lib/utils/markdown';

const sampleSurfaceMessage = {
	version: '1.0',
	createSurface: {
		surfaceId: 'cluster_health',
		components: [{ id: 'root', component: 'Text', text: 'Cluster OK' }]
	}
};

describe('structuredOutput A2UI wiring', () => {
	it('hides render_a2ui tool pill on success and extracts an a2ui display item with a stable key', () => {
		const output: OutputItem[] = [
			{
				type: 'function_call',
				id: 'fc_1',
				call_id: 'call_a2ui_1',
				name: 'render_a2ui',
				arguments: '{"surface_id":"cluster_health"}',
				status: 'completed'
			},
			{
				type: 'function_call_output',
				id: 'fco_1',
				call_id: 'call_a2ui_1',
				status: 'completed',
				output: [{ type: 'input_text', text: '{"status":"rendered","surface_id":"cluster_health"}' }],
				embeds: [
					{
						type: 'a2ui',
						version: '1.0',
						surfaceId: 'cluster_health',
						title: 'Cluster Health',
						messages: [sampleSurfaceMessage]
					}
				]
			},
			{
				type: 'message',
				id: 'msg_1',
				content: [{ type: 'output_text', text: 'Here is your interactive dashboard.' }]
			}
		];

		const items = buildOutputDisplayItems(output);
		expect(items.some((item) => item.type === 'detail_single' || item.type === 'detail_group')).toBe(
			false
		);

		expect(items).toHaveLength(2);
		expect(items[0]).toEqual({
			type: 'a2ui',
			id: 'a2ui-cluster_health-call_a2ui_1',
			surfaceId: 'cluster_health',
			title: 'Cluster Health',
			messages: [sampleSurfaceMessage]
		});
		expect(items[1]).toEqual({
			type: 'message',
			id: 'msg_1',
			text: 'Here is your interactive dashboard.'
		});
	});

	it('keeps the a2ui display item key stable when streaming appends or inserts items', () => {
		const baseCall: OutputItem = {
			type: 'function_call',
			id: 'fc_1',
			call_id: 'call_stable_42',
			name: 'render_a2ui',
			status: 'completed'
		};
		const baseOutput: OutputItem = {
			type: 'function_call_output',
			id: 'fco_1',
			call_id: 'call_stable_42',
			status: 'completed',
			embeds: [
				{
					type: 'a2ui',
					surfaceId: 'intake_form',
					title: 'Intake Form',
					messages: [
						{
							version: '1.0',
							createSurface: {
								surfaceId: 'intake_form',
								components: [{ id: 'root', component: 'TextField', label: 'Name' }]
							}
						}
					]
				}
			]
		};

		const initialItems = buildOutputDisplayItems([baseCall, baseOutput]);
		const streamedItems = buildOutputDisplayItems([
			{ type: 'reasoning', id: 'r_1', status: 'completed', content: [{ text: 'Thinking' }] },
			baseCall,
			baseOutput,
			{ type: 'message', id: 'm_1', content: [{ type: 'output_text', text: 'Streaming...' }] }
		]);

		const initialA2UI = initialItems.find((i) => i.type === 'a2ui');
		const streamedA2UI = streamedItems.find((i) => i.type === 'a2ui');
		expect(initialA2UI?.id).toBe('a2ui-intake_form-call_stable_42');
		expect(streamedA2UI?.id).toBe(initialA2UI?.id);
	});

	it('keeps render_a2ui tool pill visible on function_call status=failed', () => {
		const output: OutputItem[] = [
			{
				type: 'function_call',
				id: 'fc_err',
				call_id: 'call_err_1',
				name: 'render_a2ui',
				arguments: '{"surface_id":"bad"}',
				status: 'failed'
			}
		];

		const items = buildOutputDisplayItems(output);
		expect(items).toHaveLength(1);
		expect(items[0].type).toBe('detail_single');
		if (items[0].type === 'detail_single') {
			expect(items[0].token.attributes.name).toBe('render_a2ui');
			expect(items[0].token.attributes.status).toBe('failed');
		}
	});

	it('keeps render_a2ui tool pill visible when matching output has status=validation_error', () => {
		const output: OutputItem[] = [
			{
				type: 'function_call',
				id: 'fc_val',
				call_id: 'call_val_1',
				name: 'render_a2ui',
				arguments: '{"surface_id":"bad"}',
				status: 'completed'
			},
			{
				type: 'function_call_output',
				id: 'fco_val',
				call_id: 'call_val_1',
				status: 'completed',
				output: [
					{
						type: 'input_text',
						text: JSON.stringify({
							status: 'validation_error',
							message: 'Unsupported component',
							errors: ['Unknown component ScriptTag']
						})
					}
				]
			}
		];

		const items = buildOutputDisplayItems(output);
		expect(items).toHaveLength(1);
		expect(items[0].type).toBe('detail_single');
		if (items[0].type === 'detail_single') {
			expect(items[0].token.attributes.name).toBe('render_a2ui');
			expect(items[0].token.text).toContain('validation_error');
		}
	});

	it('excludes a2ui embeds from attributes.embeds so MCPApp never receives them', () => {
		const mcpEmbed = { type: 'mcp_app', server_id: 'srv1', resource_uri: 'ui://app' };
		const a2uiEmbed = {
			type: 'a2ui',
			surfaceId: 'mixed_surface',
			title: 'Mixed Surface',
			messages: [sampleSurfaceMessage]
		};

		const output: OutputItem[] = [
			{
				type: 'function_call',
				id: 'fc_mix',
				call_id: 'call_mix',
				name: 'custom_dashboard_tool',
				status: 'completed'
			},
			{
				type: 'function_call_output',
				id: 'fco_mix',
				call_id: 'call_mix',
				status: 'completed',
				embeds: [mcpEmbed, a2uiEmbed]
			},
			{
				type: 'function_call',
				id: 'fc_only_a2ui',
				call_id: 'call_only_a2ui',
				name: 'another_tool',
				status: 'completed'
			},
			{
				type: 'function_call_output',
				id: 'fco_only_a2ui',
				call_id: 'call_only_a2ui',
				status: 'completed',
				embeds: [a2uiEmbed]
			}
		];

		const items = buildOutputDisplayItems(output);
		const detailItems = items.filter((item) => item.type === 'detail_single');
		expect(detailItems).toHaveLength(2);

		if (detailItems[0].type === 'detail_single') {
			const decodedEmbeds = JSON.parse(decode(detailItems[0].token.attributes.embeds ?? ''));
			expect(decodedEmbeds).toEqual([mcpEmbed]);
		}
		if (detailItems[1].type === 'detail_single') {
			expect(detailItems[1].token.attributes.embeds).toBe('');
		}

		const a2uiItems = items.filter((item) => item.type === 'a2ui');
		expect(a2uiItems).toHaveLength(2);
	});

	it('extractA2UIEmbedsFromOutput returns chronologically ordered A2UI embeds only', () => {
		const msg1 = {
			version: '1.0',
			createSurface: {
				surfaceId: 's_first',
				components: [{ id: 'root', component: 'Text', text: 'First' }]
			}
		};
		const msg2 = {
			version: '1.0',
			updateDataModel: {
				surfaceId: 's_first',
				path: '/count',
				value: 2
			}
		};
		const msg3 = {
			version: '1.0',
			createSurface: {
				surfaceId: 's_second',
				components: [{ id: 'root', component: 'Text', text: 'Second' }]
			}
		};

		const output: OutputItem[] = [
			{
				type: 'function_call_output',
				call_id: 'c1',
				embeds: [
					{ type: 'mcp_app', server_id: 'ignore_me' },
					{ type: 'a2ui', surfaceId: 's_first', title: 'First Card', messages: [msg1] }
				]
			},
			{
				type: 'message',
				content: [{ type: 'output_text', text: 'Updated!' }]
			},
			{
				type: 'function_call_output',
				call_id: 'c2',
				embeds: { type: 'a2ui', messages: [msg2] }
			},
			{
				type: 'function_call_output',
				call_id: 'c3',
				embeds: [{ type: 'a2ui', surfaceId: 's_second', messages: [msg3] }]
			}
		];

		expect(extractA2UIEmbedsFromOutput(output)).toEqual([
			{ surfaceId: 's_first', title: 'First Card', messages: [msg1] },
			{ surfaceId: 's_first', messages: [msg2] },
			{ surfaceId: 's_second', messages: [msg3] }
		]);
	});

	it('guards unclosed streaming a2ui fences from replaceOutsideCode, replaceTokens, and processResponseContent', () => {
		const streamingWithTokens =
			'Hi {{user}}\n```a2ui\n{"createSurface":{"surfaceId":"s1","dataModel":{"greeting":"Hello {{user}}"}}';
		const replaced = replaceTokens(streamingWithTokens, 'Assistant', 'Alice');
		expect(replaced).toBe(
			'Hi Alice\n```a2ui\n{"createSurface":{"surfaceId":"s1","dataModel":{"greeting":"Hello {{user}}"}}'
		);

		const streamingJsonl =
			'Hi {{char}}\n```a2ui-jsonl\n{"updateDataModel":{"surfaceId":"s1","value":"`{{char}}`"}}';
		expect(
			replaceOutsideCode(streamingJsonl, (seg) => seg.replaceAll('{{char}}', 'Bot'))
		).toBe('Hi Bot\n```a2ui-jsonl\n{"updateDataModel":{"surfaceId":"s1","value":"`{{char}}`"}}');

		const chineseStreamingA2UI =
			'**中文名（English）**中文内容\n```a2ui\n{"createSurface":{"surfaceId":"cn","components":[{"id":"root","component":"Text","text":"**中文名（English）**中文内容"}]}}';
		const processed = processResponseContent(chineseStreamingA2UI);
		const [outsideLine, ...fenceLines] = processed.split('\n');
		expect(outsideLine).toBe('**中文名（English）** 中文内容');
		expect(fenceLines.join('\n')).toBe(
			'```a2ui\n{"createSurface":{"surfaceId":"cn","components":[{"id":"root","component":"Text","text":"**中文名（English）**中文内容"}]}}'
		);
	});
});
