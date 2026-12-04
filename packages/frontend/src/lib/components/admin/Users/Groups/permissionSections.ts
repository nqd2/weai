export type PermissionGroupKey =
	| 'workspace'
	| 'sharing'
	| 'access_grants'
	| 'chat'
	| 'features'
	| 'settings';

export interface PermissionContext {
	permissions: Record<string, any>;
	defaultPermissions: Record<string, any>;
	features: Record<string, any>;
}

export interface PermissionChildItem {
	key: string;
	label: string;
	labelTooltip?: string;
}

export interface PermissionItemSpec {
	key: string;
	label: string;
	/** Tooltip wrapping the entire row (used for security warnings like Tools/Skills/Automations). */
	rowTooltip?: string;
	/** Feature flag(s) in `$config.features` that must all be truthy to show this item. */
	requiresFeatures?: string[];
	/** Optional dynamic visibility predicate evaluated against current permissions & defaults. */
	visibleWhen?: (ctx: PermissionContext) => boolean;
	/** Indented sub-permissions displayed when this parent permission is enabled. */
	children?: PermissionChildItem[];
	/** Indent this standalone row under its logical parent (e.g. Allow Side Chat). */
	indented?: boolean;
}

export interface PermissionSectionSpec {
	groupKey: PermissionGroupKey;
	title: string;
	items: PermissionItemSpec[];
}

export const PERMISSION_SECTIONS: readonly PermissionSectionSpec[] = [
	{
		groupKey: 'workspace',
		title: 'Workspace Permissions',
		items: [
			{
				key: 'models',
				label: 'Models Access',
				children: [
					{ key: 'models_import', label: 'Import Models' },
					{ key: 'models_export', label: 'Export Models' },
					{
						key: 'models_hidden',
						label: 'Hidden Models',
						labelTooltip: 'Allow selecting hidden models as base models.'
					}
				]
			},
			{
				key: 'knowledge',
				label: 'Knowledge Access'
			},
			{
				key: 'prompts',
				label: 'Prompts Access',
				children: [
					{ key: 'prompts_import', label: 'Import Prompts' },
					{ key: 'prompts_export', label: 'Export Prompts' }
				]
			},
			{
				key: 'tools',
				label: 'Tools Access',
				requiresFeatures: ['enable_tools'],
				rowTooltip: 'Warning: Enabling this will allow users to upload arbitrary code on the server.',
				children: [
					{ key: 'tools_import', label: 'Import Tools' },
					{ key: 'tools_export', label: 'Export Tools' }
				]
			},
			{
				key: 'skills',
				label: 'Skills Access',
				rowTooltip: 'Warning: Enabling this will allow users to upload arbitrary code on the server.',
				children: [
					{ key: 'skills_import', label: 'Import Skills' },
					{ key: 'skills_export', label: 'Export Skills' }
				]
			}
		]
	},
	{
		groupKey: 'sharing',
		title: 'Sharing Permissions',
		items: [
			{ key: 'models', label: 'Models Sharing' },
			{
				key: 'public_models',
				label: 'Models Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.models)
			},
			{ key: 'knowledge', label: 'Knowledge Sharing' },
			{
				key: 'public_knowledge',
				label: 'Knowledge Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.knowledge)
			},
			{ key: 'prompts', label: 'Prompts Sharing' },
			{
				key: 'public_prompts',
				label: 'Prompts Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.prompts)
			},
			{ key: 'tools', label: 'Tools Sharing' },
			{
				key: 'public_tools',
				label: 'Tools Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.tools)
			},
			{ key: 'skills', label: 'Skills Sharing' },
			{
				key: 'public_skills',
				label: 'Skills Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.skills)
			},
			{
				key: 'notes',
				label: 'Notes Sharing',
				requiresFeatures: ['enable_notes']
			},
			{
				key: 'public_notes',
				label: 'Notes Public Sharing',
				requiresFeatures: ['enable_notes'],
				visibleWhen: ({ permissions }) => Boolean(permissions?.sharing?.notes)
			},
			{
				key: 'folders',
				label: 'Folders Sharing',
				requiresFeatures: ['enable_folders']
			},
			{
				key: 'public_chats',
				label: 'Chats Public Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.chat?.share)
			},
			{
				key: 'open_chats',
				label: 'Chats Open Sharing',
				visibleWhen: ({ permissions }) => Boolean(permissions?.chat?.share)
			},
			{
				key: 'public_calendars',
				label: 'Calendars Public Sharing',
				requiresFeatures: ['enable_calendar'],
				visibleWhen: ({ permissions }) => Boolean(permissions?.features?.calendar)
			}
		]
	},
	{
		groupKey: 'access_grants',
		title: 'Access Grants',
		items: [
			{ key: 'allow_users', label: 'Allow Sharing With Users' },
			{ key: 'allow_groups', label: 'Allow Sharing With Groups' }
		]
	},
	{
		groupKey: 'chat',
		title: 'Chat Permissions',
		items: [
			{ key: 'file_upload', label: 'Allow File Upload' },
			{ key: 'web_upload', label: 'Allow Web Upload' },
			{ key: 'controls', label: 'Allow Chat Controls' },
			{
				key: 'valves',
				label: 'Allow Chat Valves',
				visibleWhen: ({ permissions }) => Boolean(permissions?.chat?.controls)
			},
			{
				key: 'system_prompt',
				label: 'Allow Chat System Prompt',
				visibleWhen: ({ permissions }) => Boolean(permissions?.chat?.controls)
			},
			{
				key: 'params',
				label: 'Allow Chat Params',
				visibleWhen: ({ permissions }) => Boolean(permissions?.chat?.controls)
			},
			{ key: 'edit', label: 'Allow Chat Edit' },
			{ key: 'delete', label: 'Allow Chat Delete' },
			{ key: 'delete_message', label: 'Allow Delete Messages' },
			{ key: 'continue_response', label: 'Allow Continue Response' },
			{ key: 'regenerate_response', label: 'Allow Regenerate Response' },
			{
				key: 'rate_response',
				label: 'Allow Rate Response',
				requiresFeatures: ['enable_message_rating']
			},
			{ key: 'share', label: 'Allow Chat Share' },
			{ key: 'export', label: 'Allow Chat Export' },
			{ key: 'import', label: 'Allow Chat Import' },
			{ key: 'stt', label: 'Allow Speech to Text' },
			{ key: 'tts', label: 'Allow Text to Speech' },
			{ key: 'call', label: 'Allow Call' },
			{ key: 'multiple_models', label: 'Allow Multiple Models in Chat' },
			{ key: 'temporary', label: 'Allow Temporary Chat' },
			{
				key: 'side_chat',
				label: 'Allow Side Chat',
				indented: true,
				visibleWhen: ({ permissions, defaultPermissions }) =>
					Boolean(permissions?.chat?.temporary || defaultPermissions?.chat?.temporary)
			},
			{
				key: 'temporary_enforced',
				label: 'Enforce Temporary Chat',
				visibleWhen: ({ permissions, defaultPermissions }) =>
					Boolean(permissions?.chat?.temporary || defaultPermissions?.chat?.temporary)
			}
		]
	},
	{
		groupKey: 'features',
		title: 'Features Permissions',
		items: [
			{ key: 'api_keys', label: 'API Keys', requiresFeatures: ['enable_api_keys'] },
			{ key: 'notes', label: 'Notes', requiresFeatures: ['enable_notes'] },
			{ key: 'channels', label: 'Channels', requiresFeatures: ['enable_channels'] },
			{
				key: 'encrypted_channels',
				label: 'Encrypted Channels',
				requiresFeatures: ['enable_channels', 'enable_encrypted_channels']
			},
			{ key: 'folders', label: 'Folders', requiresFeatures: ['enable_folders'] },
			{
				key: 'direct_tool_servers',
				label: 'Direct Tool Servers',
				requiresFeatures: ['enable_direct_integrations']
			},
			{ key: 'web_search', label: 'Web Search', requiresFeatures: ['enable_web_search'] },
			{
				key: 'image_generation',
				label: 'Image Generation',
				requiresFeatures: ['enable_image_generation']
			},
			{
				key: 'code_interpreter',
				label: 'Code Interpreter',
				requiresFeatures: ['enable_code_interpreter']
			},
			{ key: 'memories', label: 'Memories', requiresFeatures: ['enable_memories'] },
			{
				key: 'automations',
				label: 'Automations',
				requiresFeatures: ['enable_automations'],
				rowTooltip: 'Warning: Enabling this will allow users to run scheduled prompts automatically.'
			},
			{ key: 'calendar', label: 'Calendar', requiresFeatures: ['enable_calendar'] },
			{ key: 'webhooks', label: 'User Webhooks', requiresFeatures: ['enable_user_webhooks'] }
		]
	},
	{
		groupKey: 'settings',
		title: 'Settings Permissions',
		items: [{ key: 'interface', label: 'Interface Settings Access' }]
	}
] as const;

export const PERMISSION_GROUP_KEYS: readonly PermissionGroupKey[] = [
	'workspace',
	'sharing',
	'access_grants',
	'chat',
	'features',
	'settings'
] as const;

export function hasMissingPermissionProperties(
	obj: Record<string, any> | null | undefined,
	defaults: Record<string, any>
): boolean {
	if (!obj || typeof obj !== 'object') return true;
	for (const groupKey of PERMISSION_GROUP_KEYS) {
		const group = obj[groupKey];
		const defaultGroup = defaults[groupKey];
		if (!group || typeof group !== 'object') return true;
		for (const propKey of Object.keys(defaultGroup ?? {})) {
			if (!(propKey in group)) {
				return true;
			}
		}
	}
	return false;
}

export function fillMissingProperties(
	obj: Record<string, any> | null | undefined,
	defaults: Record<string, any>
): Record<string, any> {
	const safeObj = obj && typeof obj === 'object' ? obj : {};
	return {
		...defaults,
		...safeObj,
		workspace: { ...defaults.workspace, ...safeObj.workspace },
		sharing: { ...defaults.sharing, ...safeObj.sharing },
		access_grants: { ...defaults.access_grants, ...safeObj.access_grants },
		chat: { ...defaults.chat, ...safeObj.chat },
		features: { ...defaults.features, ...safeObj.features },
		settings: { ...defaults.settings, ...safeObj.settings }
	};
}
