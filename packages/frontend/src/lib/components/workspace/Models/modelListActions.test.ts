import { it, expect } from 'vitest';
import { isPublicModel, isSharedModel, isPresetModel, modelTags } from './modelListActions';

it('distinguishes public model access from a group grant', () => {
	const group = { principal_type: 'group', principal_id: '*', permission: 'read' };
	const model = { access_grants: [group] };
	expect(isPublicModel(model)).toBe(false);
	expect(isSharedModel(model)).toBe(true);
	expect(isPublicModel({ access_grants: [{ ...group, principal_type: 'user' }] })).toBe(true);
	expect(isSharedModel({})).toBe(false);
});

it('recognizes provider presets and preserves the visible tag order', () => {
	expect(isPresetModel({ info: { base_model_id: 'base' } })).toBe(true);
	expect(modelTags({ meta: { tags: ['local', {}, { name: 'code' }] } })).toEqual(['local', 'code']);
});
