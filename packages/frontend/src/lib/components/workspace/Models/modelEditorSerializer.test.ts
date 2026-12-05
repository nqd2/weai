import { it, expect } from 'vitest';
import {
	toModelKnowledgeReference,
	getChatVariablesPreview,
	serializeModelEditor
} from './modelEditorSerializer';

it('serializes identifiers and context without UI state or file bytes', () => {
	expect(
		toModelKnowledgeReference({
			id: 'doc',
			context: false,
			description: '',
			filename: 'private',
			checked: true
		})
	).toEqual({ id: 'doc', context: false });
	expect(toModelKnowledgeReference(null)).toBeNull();
});
it('reports conflicting variable definitions and user-supplied metadata', () => {
	const preview = getChatVariablesPreview(
		'{{chat.variables.color | type=text}} {{chat.variables.color | type=select}} {{user.variables.name | type=text}}'
	);
	expect(preview.warnings).toContain('color has conflicting duplicate definitions');
	expect(preview.warnings.some((warning) => warning.startsWith('name uses metadata'))).toBe(true);
});

const modelDraft = () => ({
	info: {
		id: 'previous',
		params: { temperature: 0, system: 'previous' },
		meta: {
			description: ' ',
			toolIds: ['old'],
			skillIds: ['old'],
			knowledge: ['old'],
			i18n: { vi: { name: 'Tên', description: '   ' }, en: { name: '' } },
			subagents: { model_ids: ['previous'] }
		},
		access_grants: [{ permission: 'read' }]
	},
	id: 'new',
	name: 'Model',
	system: ' ',
	params: { stop: 'first, ,last', empty: '' },
	edit: false,
	accessGrants: [{ permission: 'write' }],
	capabilities: { vision: false },
	enableDescription: true,
	subagents: { model_ids: [] },
	knowledge: [],
	toolIds: [],
	skillIds: [],
	defaultFeatureIds: [],
	builtinTools: {},
	defaultMeta: {}
});

it('includes grants on create and leaves grants to the access dialog on edit', () => {
	const draft = modelDraft();
	expect(serializeModelEditor(draft).access_grants).toEqual([{ permission: 'write' }]);
	expect(serializeModelEditor({ ...draft, edit: true })).not.toHaveProperty('access_grants');
	expect(draft.info.access_grants).toEqual([{ permission: 'read' }]);
});

it('prunes empty draft fields while retaining explicit overrides of configured defaults', () => {
	const draft = modelDraft();
	const model = serializeModelEditor(draft);
	expect(model.params).toEqual({ temperature: 0, stop: ['first', 'last'] });
	expect(model.meta).toEqual({
		description: null,
		capabilities: { vision: false },
		i18n: { vi: { name: 'Tên' } }
	});
	const overrides = serializeModelEditor({
		...draft,
		defaultMeta: { defaultFeatureIds: ['search'], builtinTools: { calculator: true } }
	});
	expect(overrides.meta).toMatchObject({ defaultFeatureIds: [], builtinTools: {} });
	expect(draft.info.meta.subagents.model_ids).toEqual(['previous']);
});
