import { describe, expect, it } from 'vitest';
import { deriveComposerCapabilities } from './modelCapabilities';

describe('MessageInput modelCapabilities', () => {
	it('derives per-model capability intersections and permission gates', () => {
		const models = [
			{
				id: 'm1',
				info: {
					meta: {
						capabilities: { vision: true, web_search: true, code_interpreter: false },
						builtinTools: { skills: true },
						chat_variables_schema: { fields: [{ key: 'k' }] }
					}
				}
			},
			{
				id: 'm2',
				info: {
					meta: {
						capabilities: { vision: false, web_search: true, code_interpreter: true }
					}
				}
			}
		];

		const caps = deriveComposerCapabilities({
			selectedModelIds: ['m1', 'm2'],
			models,
			user: {
				role: 'user',
				permissions: {
					chat: { file_upload: true },
					features: { web_search: true, code_interpreter: true }
				}
			},
			config: { features: { enable_web_search: true, enable_code_interpreter: true } },
			tools: [{ id: 't1' }],
			toolServers: [],
			skills: [{ id: 's1', is_active: true }]
		});

		expect(caps.visionCapableModels).toEqual(['m1']);
		expect(caps.fileUploadEnabled).toBe(true);
		expect(caps.showWebSearchButton).toBe(true);
		expect(caps.showCodeInterpreterButton).toBe(false);
		expect(caps.showToolsButton).toBe(true);
		expect(caps.showSkillsButton).toBe(true);
		expect(caps.canCreateSkill).toBe(true);
		expect(caps.hasChatVariables).toBe(true);
	});
});
