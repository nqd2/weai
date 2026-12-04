import { resolveDefaultModelIds } from '$lib/utils/modelSelection';

export interface PendingOAuthTool {
	id: string;
	name: string;
	serverId: string;
	authType: string | null;
}

export const normalizeChatSelectedModels = (
	availableModels: any[],
	modelIds: string[] = [],
	settingsModels?: string[],
	defaultModelsConfig?: string
): string[] => {
	const selected = resolveDefaultModelIds(
		availableModels,
		modelIds,
		settingsModels,
		defaultModelsConfig?.split(',')
	);
	return selected.length ? selected : [''];
};

export const mergeTrackedFiles = (current: any[], incoming: any[]): any[] => {
	const seen = new Set<string>();
	return [...(incoming ?? []), ...(current ?? [])].filter((file) => {
		const key = `${file?.type ?? ''}:${file?.id ?? file?.url ?? file?.name ?? ''}`;
		if (seen.has(key)) return false;
		seen.add(key);
		return true;
	});
};

export const partitionPendingOAuthTools = (
	toolIds: string[],
	availableTools: any[]
): { selectedToolIds: string[]; pendingOAuthTools: PendingOAuthTool[] } => {
	const pendingOAuthTools: PendingOAuthTool[] = [];
	const selectedToolIds = toolIds.filter((id) => {
		const tool = availableTools.find((t) => t.id === id);
		if (tool?.authenticated !== false) return true;
		const parts = id.split(':');
		pendingOAuthTools.push({
			id,
			name: tool.name ?? id,
			serverId: parts.at(-1) ?? id,
			authType: parts.length > 1 ? (parts[0] === 'server' ? parts[1] : parts[0]) : null
		});
		return false;
	});
	return { selectedToolIds, pendingOAuthTools };
};

export interface RestoredChatInputState {
	prompt: string;
	files: any[];
	selectedToolIds: string[];
	selectedSkillIds: string[];
	webSearchEnabled: boolean;
	codeInterpreterEnabled: boolean;
}

export const parseRestoredChatInput = (
	storageChatInput: string | null,
	temporaryChatEnabled: boolean
): RestoredChatInputState | null => {
	if (!storageChatInput || temporaryChatEnabled) {
		return null;
	}
	try {
		const input = JSON.parse(storageChatInput);
		return {
			prompt: input.prompt ?? '',
			files: input.files ?? [],
			selectedToolIds: input.selectedToolIds ?? [],
			selectedSkillIds: input.selectedSkillIds ?? [],
			webSearchEnabled: input.webSearchEnabled ?? false,
			codeInterpreterEnabled: input.codeInterpreterEnabled ?? false
		};
	} catch {
		return null;
	}
};

export interface ComputeModelDefaultsArgs {
	currentModels: any[];
	availableTools: any[];
	availableSkills: any[];
	selectedToolIds: string[];
	selectedSkillIds: string[];
	settingsTools: string[];
	configFeatures: Record<string, any> | undefined;
	userRole: string | undefined;
	userFeaturePermissions: Record<string, any> | undefined;
}

export const computeModelBaseDefaults = (args: ComputeModelDefaultsArgs) => {
	const {
		currentModels,
		availableTools,
		availableSkills,
		selectedToolIds,
		selectedSkillIds,
		settingsTools,
		configFeatures,
		userRole,
		userFeaturePermissions
	} = args;

	const supports = (feature: string) =>
		currentModels.every((model) => model.info?.meta?.capabilities?.[feature] ?? true);
	const featureAvailable = (feature: 'web_search' | 'image_generation' | 'code_interpreter') =>
		Boolean(
			supports(feature) &&
				configFeatures?.[`enable_${feature}`] &&
				(userRole === 'admin' || userFeaturePermissions?.[feature])
		);
	const defaultFeature = (feature: 'web_search' | 'image_generation' | 'code_interpreter') =>
		featureAvailable(feature) &&
		currentModels.every((model) => model.info?.meta?.defaultFeatureIds?.includes(feature));

	return {
		featureAvailable,
		defaults: {
			selectedToolIds: [
				...new Set(
					currentModels.flatMap(
						(model) =>
							model.info?.meta?.toolIds?.filter(
								(id: string) =>
									selectedToolIds.includes(id) || availableTools.some((tool) => tool.id === id)
							) ?? settingsTools
					)
				)
			],
			selectedSkillIds: [
				...new Set(currentModels.flatMap((model) => model.info?.meta?.skillIds ?? []))
			].filter(
				(id) =>
					selectedSkillIds.includes(id) ||
					availableSkills.some((skill) => skill.id === id && skill.is_active)
			),
			webSearchEnabled: !!defaultFeature('web_search'),
			codeInterpreterEnabled: !!defaultFeature('code_interpreter')
		}
	};
};
