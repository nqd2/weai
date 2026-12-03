import { describe, expect, it } from 'vitest';
import { getChatVariablesForm, mergeChatVariableSchemas } from './chatVariablesHelper';

describe('chatVariablesHelper', () => {
	it('merges compatible fields across models and marks required if any model requires it', () => {
		const models = [
			{
				id: 'm1',
				info: {
					meta: {
						chat_variables_schema: {
							fields: [{ key: 'env', label: 'Environment', type: 'text', required: false }]
						}
					}
				}
			},
			{
				id: 'm2',
				info: {
					meta: {
						chat_variables_schema: {
							fields: [{ key: 'env', label: 'Environment', type: 'text', required: true }]
						}
					}
				}
			}
		];

		const merged = mergeChatVariableSchemas(['m1', 'm2'], models);
		expect(merged.conflicts).toEqual([]);
		expect(merged.fields).toEqual([
			{ key: 'env', label: 'Environment', type: 'text', required: true }
		]);
	});

	it('detects incompatible field definitions and computes missing/empty form flags', () => {
		const models = [
			{
				id: 'm1',
				info: {
					meta: {
						chat_variables_schema: {
							fields: [{ key: 'mode', type: 'text', required: true }]
						}
					}
				}
			},
			{
				id: 'm2',
				info: {
					meta: {
						chat_variables_schema: {
							fields: [{ key: 'mode', type: 'select', options: ['a', 'b'] }]
						}
					}
				}
			}
		];

		const formEmpty = getChatVariablesForm(['m1', 'm2'], {}, models);
		expect(formEmpty.conflicts).toEqual([{ key: 'mode', modelIds: ['m1', 'm2'] }]);
		expect(formEmpty.empty).toBe(true);
		expect(formEmpty.missing).toBe(true);

		const formFilled = getChatVariablesForm(['m1'], { mode: 'fast' }, models);
		expect(formFilled.empty).toBe(false);
		expect(formFilled.missing).toBe(false);
		expect(formFilled.variables.mode.default).toBe('fast');
	});
});
