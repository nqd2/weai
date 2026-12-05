import { describe, expect, it } from 'vitest';
import {
	evaluateChecks,
	formatA2UIActionMessage,
	isForbiddenA2UIAction,
	normalizeA2UIMessage,
	parseA2UIPayload,
	reduceA2UISurfaces,
	resolveDynamicValue,
	sanitizeA2UIUrl
} from './parser';
import { createA2UISurfaceRegistry } from './surfaceStore';
import { WEAI_CATALOG_ID, type A2UISurfaceState } from './types';

describe('A2UI Parser, Normalizer & Reducer', () => {
	it('parses single JSON object, JSON array, embed wrapper, and streaming JSONL with partial tail', () => {
		const single = parseA2UIPayload(
			JSON.stringify({
				version: '1.0',
				createSurface: {
					surfaceId: 's1',
					components: [{ id: 'root', component: 'Text', text: 'Hello' }]
				}
			})
		);
		expect(single.partial).toBe(false);
		expect(single.errors).toEqual([]);
		expect(single.messages).toHaveLength(1);
		expect(single.messages[0].createSurface?.surfaceId).toBe('s1');

		const arrayRes = parseA2UIPayload([
			{ createSurface: { surfaceId: 's2', components: [{ id: 'root', component: 'Text', text: 'A' }] } },
			{ updateDataModel: { surfaceId: 's2', path: '/count', value: 5 } }
		]);
		expect(arrayRes.partial).toBe(false);
		expect(arrayRes.messages).toHaveLength(2);

		const streamingJsonl = [
			'{"createSurface":{"surfaceId":"stream1","components":[{"id":"root","component":"Text","text":"Line 1"}]}}',
			'{"updateDataModel":{"surfaceId":"stream1","path":"/progress","value":40}}',
			'{"updateDataModel":{"surfaceId":"stream1","path":"/progr'
		].join('\n');

		const parsedStream = parseA2UIPayload(streamingJsonl);
		expect(parsedStream.partial).toBe(true);
		expect(parsedStream.errors).toEqual([]);
		expect(parsedStream.messages).toHaveLength(2);
		expect(parsedStream.messages[1].updateDataModel?.value).toBe(40);

		const partialMultiline = '{\n  "createSurface": {\n    "surfaceId": "multi"';
		const parsedMulti = parseA2UIPayload(partialMultiline);
		expect(parsedMulti.partial).toBe(true);
		expect(parsedMulti.messages).toEqual([]);
	});

	it('normalizes v0.8/v0.9 aliases into canonical v1.0 messages', () => {
		const beginRes = normalizeA2UIMessage({
			beginRendering: {
				surfaceId: 'legacy_surface',
				root: 'main_col'
			}
		});
		expect(beginRes.errors).toEqual([]);
		expect(beginRes.message?.createSurface?.surfaceId).toBe('legacy_surface');
		expect(beginRes.rootHint).toBe('main_col');

		const updateRes = normalizeA2UIMessage(
			{
				surfaceUpdate: {
					surfaceId: 'legacy_surface',
					components: [
						{
							id: 'main_col',
							component: 'Column',
							children: ['kpi', 'notes', 'picker', 'tabs', 'div', 'submit']
						},
						{
							id: 'kpi',
							component: 'Stat',
							label: { literalString: 'Revenue' },
							value: { path: '/revenue' }
						},
						{
							id: 'notes',
							component: 'TextArea',
							label: 'Notes',
							value: { path: '/notes' },
							checks: [
								{
									condition: { call: 'required', args: { value: { path: '/notes' } } },
									message: 'Required'
								}
							]
						},
						{
							id: 'picker',
							component: 'Select',
							options: [{ label: 'APAC', value: 'apac' }],
							value: { path: '/region' }
						},
						{
							id: 'tabs',
							component: 'Tabs',
							tabItems: [{ title: 'Overview', child: 'kpi' }]
						},
						{
							id: 'div',
							component: 'Divider',
							axis: 'vertical'
						},
						{
							id: 'submit',
							component: 'Button',
							usageHint: 'primary',
							label: 'Save Changes',
							action: { name: 'save_form', context: { notes: { path: '/notes' } } }
						}
					]
				}
			},
			{ rootHint: beginRes.rootHint }
		);

		expect(updateRes.errors).toEqual([]);
		const comps = updateRes.message?.updateComponents?.components ?? [];
		const byId = Object.fromEntries(comps.map((c) => [c.id, c]));

		expect(byId.root?.component).toBe('Column');
		expect(byId.kpi?.component).toBe('Metric');
		expect(byId.kpi?.['@catalogId']).toBe(WEAI_CATALOG_ID);
		expect(byId.kpi?.label).toBe('Revenue');
		expect(byId.kpi?.value).toEqual({ '@path': '/revenue' });

		expect(byId.notes?.component).toBe('TextField');
		expect(byId.notes?.variant).toBe('longText');
		expect(byId.notes?.['@checks']?.[0].condition).toEqual({
			'@call': 'required',
			args: { value: { '@path': '/notes' } }
		});

		expect(byId.picker?.component).toBe('ChoicePicker');
		expect(byId.tabs?.tabs).toEqual([{ title: 'Overview', child: 'kpi' }]);
		expect(byId.div?.orientation).toBe('vertical');

		expect(byId.submit?.variant).toBe('primary');
		expect(byId.submit?.child).toBe('submit__label');
		expect(byId.submit__label).toEqual({
			id: 'submit__label',
			component: 'Text',
			text: 'Save Changes'
		});
		expect(byId.submit?.action).toEqual({
			event: { name: 'save_form', context: { notes: { '@path': '/notes' } } }
		});

		const dataRes = normalizeA2UIMessage({
			dataModelUpdate: {
				surfaceId: 'legacy_surface',
				contents: [
					{ key: 'revenue', valueNumber: 1200 },
					{
						key: 'meta',
						valueMap: [
							{ key: 'active', valueBoolean: true },
							{ key: 'owner', valueString: 'WeAI' }
						]
					}
				]
			}
		});
		expect(dataRes.message?.updateDataModel?.value).toEqual({
			revenue: 1200,
			meta: { active: true, owner: 'WeAI' }
		});
	});

	it('reduces cross-turn surfaceId updates, null deletions, and deleteSurface', () => {
		let state: Record<string, A2UISurfaceState> = {};

		// Turn 1: create surface
		state = reduceA2UISurfaces(
			state,
			parseA2UIPayload([
				{
					createSurface: {
						surfaceId: 'dash_1',
						'@metadata': { title: 'Sales Dashboard' },
						components: [
							{ id: 'root', component: 'Metric', label: 'MRR', value: { '@path': '/mrr' } }
						],
						dataModel: { mrr: 1000, tempNote: 'draft' }
					}
				}
			]).messages
		);
		expect(state.dash_1?.title).toBe('Sales Dashboard');
		expect(state.dash_1?.dataModel).toEqual({ mrr: 1000, tempNote: 'draft' });

		// Turn 2: in-place updateDataModel + delete key with value: null
		state = reduceA2UISurfaces(
			state,
			parseA2UIPayload([
				{ updateDataModel: { surfaceId: 'dash_1', path: '/mrr', value: 1450 } },
				{ updateDataModel: { surfaceId: 'dash_1', path: '/tempNote', value: null } }
			]).messages
		);
		expect(state.dash_1?.dataModel).toEqual({ mrr: 1450 });

		// Turn 3: deleteSurface
		state = reduceA2UISurfaces(
			state,
			parseA2UIPayload([{ deleteSurface: { surfaceId: 'dash_1' } }]).messages
		);
		expect(state.dash_1).toBeUndefined();
	});

	it('evaluates dynamic values, formatString, @index, and @checks including ReDoS protection', () => {
		const dataModel = {
			user: { email: 'dev@weai.app', name: 'Linh' },
			items: [{ title: 'First' }, { title: 'Second' }]
		};

		expect(
			resolveDynamicValue(
				{ '@call': 'formatString', args: { value: 'Row ${@index}: ${title} (${/user/name})' } },
				dataModel,
				'/items/1',
				1
			)
		).toBe('Row 1: Second (Linh)');

		expect(resolveDynamicValue('@index', dataModel, '/items/1', 1)).toBe(1);

		const emailCheck = evaluateChecks(
			[
				{ condition: { '@call': 'required', args: {} }, message: 'Email required' },
				{ condition: { '@call': 'email', args: {} }, message: 'Invalid email' }
			],
			'dev@weai.app',
			dataModel
		);
		expect(emailCheck).toEqual({ valid: true, errors: [] });

		const invalidEmail = evaluateChecks(
			[{ condition: { '@call': 'email', args: {} }, message: 'Invalid email' }],
			'not-an-email',
			dataModel
		);
		expect(invalidEmail.valid).toBe(false);
		expect(invalidEmail.errors).toEqual(['Invalid email']);

		const numericAndLength = evaluateChecks(
			[
				{
					condition: {
						'@call': 'and',
						args: {
							values: [
								{ '@call': 'numeric', args: { value: 50, min: 10, max: 100 } },
								{ '@call': 'length', args: { value: 'hello', min: 2, max: 10 } },
								{ '@call': 'not', args: { value: false } }
							]
						}
					},
					message: 'Failed compound'
				}
			],
			undefined,
			dataModel
		);
		expect(numericAndLength.valid).toBe(true);

		const orCheck = evaluateChecks(
			[
				{
					condition: {
						'@call': 'or',
						args: { values: [false, { '@call': 'regex', args: { value: 'ABC-123', pattern: '^[A-Z]+-[0-9]+$' } }] }
					},
					message: 'Code mismatch'
				}
			],
			undefined,
			dataModel
		);
		expect(orCheck.valid).toBe(true);

		// ReDoS nested quantifier MUST be rejected (returns false -> fails check safely)
		const redosCheck = evaluateChecks(
			[
				{
					condition: { '@call': 'regex', args: { value: 'aaaaaaaaaaaaaaaaaaaaaa!', pattern: '(a+)+$' } },
					message: 'Unsafe regex rejected'
				}
			],
			undefined,
			dataModel
		);
		expect(redosCheck.valid).toBe(false);

		// Overly long regex (> 256 chars) MUST be rejected
		const longRegexCheck = evaluateChecks(
			[
				{
					condition: { '@call': 'regex', args: { value: 'a', pattern: 'a'.repeat(257) } },
					message: 'Too long'
				}
			],
			undefined,
			dataModel
		);
		expect(longRegexCheck.valid).toBe(false);
	});

	it('sanitizes URLs strictly', () => {
		expect(sanitizeA2UIUrl('https://weai.app/docs')).toBe('https://weai.app/docs');
		expect(sanitizeA2UIUrl('http://localhost:8080/health')).toBe('http://localhost:8080/health');
		expect(sanitizeA2UIUrl('mailto:team@weai.app')).toBe('mailto:team@weai.app');
		expect(sanitizeA2UIUrl('/api/v1/files/12345/content')).toBe('/api/v1/files/12345/content');

		expect(sanitizeA2UIUrl('javascript:alert(1)')).toBeNull();
		expect(sanitizeA2UIUrl('  JAVASCRIPT:alert(1)')).toBeNull();
		expect(sanitizeA2UIUrl('java\tscript:alert(1)')).toBeNull();
		expect(sanitizeA2UIUrl('vbscript:msgbox(1)')).toBeNull();
		expect(sanitizeA2UIUrl('file:///etc/passwd')).toBeNull();
		expect(sanitizeA2UIUrl('data:text/html,<script>alert(1)</script>')).toBeNull();
		expect(sanitizeA2UIUrl('//evil.example.com/phish')).toBeNull();
		expect(sanitizeA2UIUrl('/\\evil.com')).toBeNull();
		expect(sanitizeA2UIUrl('/\\evil.example.com')).toBeNull();
		expect(sanitizeA2UIUrl('/api/v1/files/1\x00')).toBeNull();
		expect(sanitizeA2UIUrl('https://weai.app/\x1f')).toBeNull();
		expect(sanitizeA2UIUrl('https://weai.app/\x7f')).toBeNull();
		expect(sanitizeA2UIUrl('\nhttps://weai.app/docs')).toBeNull();
		expect(sanitizeA2UIUrl('')).toBeNull();
	});

	it('blocks forbidden Revision Service actions', () => {
		const forbidden = [
			'commit_preview',
			'commit_document',
			'rollback_document',
			'prepare_rollback_preview',
			'approve_preview',
			'reject_preview',
			'revision.commit',
			'revision.rollback',
			'revision.approve',
			'COMMIT_DOCUMENT'
		];
		for (const name of forbidden) {
			expect(isForbiddenA2UIAction(name)).toBe(true);
		}
		expect(isForbiddenA2UIAction('submit_filter')).toBe(false);
		expect(isForbiddenA2UIAction('apply_settings')).toBe(false);
	});

	it('formats user action events cleanly without raw JSON dumps', () => {
		const msg = formatA2UIActionMessage({
			name: 'submit_filter',
			label: 'Apply Filter',
			surfaceId: 'sales_dashboard',
			sourceComponentId: 'btn_apply',
			timestamp: '2026-12-03T10:00:00Z',
			context: {
				region: 'APAC',
				includeArchived: false,
				tags: ['q4', 'enterprise']
			}
		});
		expect(msg).toContain('Apply Filter (sales_dashboard)');
		expect(msg).toContain('- Region: APAC');
		expect(msg).toContain('- Include Archived: No');
		expect(msg).toContain('- Tags: q4, enterprise');
		expect(msg).not.toContain('{');
		expect(msg).not.toContain('}');
	});

	it('preserves local user edits across reconcileFromMessagePayloads until server changes that path', () => {
		const registry = createA2UISurfaceRegistry();
		const turn1 = {
			surfaceId: 'form_1',
			messages: [
				{
					createSurface: {
						surfaceId: 'form_1',
						components: [
							{ id: 'root', component: 'TextField', label: 'Query', value: { '@path': '/query' } }
						],
						dataModel: { query: 'initial', status: 'idle' }
					}
				}
			]
		};

		registry.reconcileFromMessagePayloads([turn1]);
		expect(registry.getSurface('form_1')?.dataModel).toEqual({ query: 'initial', status: 'idle' });

		// User edits /query locally
		registry.updateLocalData('form_1', '/query', 'user typed value');
		expect(registry.getSurface('form_1')?.dataModel.query).toBe('user typed value');

		// Re-reconcile same payloads (e.g. sibling message streaming): local edit MUST persist
		registry.reconcileFromMessagePayloads([turn1]);
		expect(registry.getSurface('form_1')?.dataModel.query).toBe('user typed value');

		// Next turn updates /status only: local edit to /query STILL persists, /status updates!
		const turn2 = {
			surfaceId: 'form_1',
			messages: [{ updateDataModel: { surfaceId: 'form_1', path: '/status', value: 'done' } }]
		};
		registry.reconcileFromMessagePayloads([turn1, turn2]);
		expect(registry.getSurface('form_1')?.dataModel).toEqual({
			query: 'user typed value',
			status: 'done'
		});
	});

	it('promotes ergonomic type field to component when component is omitted', () => {
		const parsed = parseA2UIPayload({
			createSurface: {
				surfaceId: 'type_alias',
				components: [
					{
						id: 'root',
						type: 'Column',
						children: [
							{
								id: 'rev_chart',
								type: 'Chart',
								chartType: 'bar',
								data: { labels: ['Jan', 'Feb'], datasets: [{ label: 'Rev', data: [42, 58] }] }
							}
						]
					}
				]
			}
		});
		expect(parsed.errors).toEqual([]);
		const comps = parsed.messages[0]?.createSurface?.components ?? [];
		const byId = Object.fromEntries(comps.map((c) => [c.id, c]));
		expect(byId.root?.component).toBe('Column');
		expect(byId.rev_chart?.component).toBe('Chart');
		expect(byId.root?.type).toBeUndefined();
		expect(byId.rev_chart?.type).toBeUndefined();
	});
});
