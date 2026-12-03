export type ModelCapability =
	| 'vision'
	| 'file_upload'
	| 'web_search'
	| 'code_interpreter'
	| 'builtin_tools';

export type ModelCapabilitiesById = Record<string, Partial<Record<ModelCapability, boolean>>>;

export const buildModelCapabilitiesMap = (models: any[] = []): ModelCapabilitiesById =>
	Object.fromEntries(
		(models ?? []).map((model) => [model.id, model.info?.meta?.capabilities ?? {}])
	);

export const getCapableModelIds = (
	modelIds: string[],
	capability: ModelCapability,
	capabilitiesById: ModelCapabilitiesById
): string[] => modelIds.filter((id) => capabilitiesById[id]?.[capability] ?? true);

export interface DerivedComposerCapabilities {
	modelCapabilitiesById: ModelCapabilitiesById;
	visionCapableModels: string[];
	fileUploadCapableModels: string[];
	fileUploadEnabled: boolean;
	webSearchCapableModels: string[];
	codeInterpreterCapableModels: string[];
	canCreateSkill: boolean;
	showToolsButton: boolean;
	showSkillsButton: boolean;
	showWebSearchButton: boolean;
	showCodeInterpreterButton: boolean;
	hasChatVariables: boolean;
}

export const deriveComposerCapabilities = (args: {
	selectedModelIds: string[];
	models: any[];
	user: any;
	config: any;
	tools: any[];
	toolServers: any[];
	skills: any[];
}): DerivedComposerCapabilities => {
	const { selectedModelIds, models, user, config, tools, toolServers, skills } = args;
	const modelCapabilitiesById = buildModelCapabilitiesMap(models);

	const visionCapableModels = getCapableModelIds(
		selectedModelIds,
		'vision',
		modelCapabilitiesById
	);
	const fileUploadCapableModels = getCapableModelIds(
		selectedModelIds,
		'file_upload',
		modelCapabilitiesById
	);
	const webSearchCapableModels = getCapableModelIds(
		selectedModelIds,
		'web_search',
		modelCapabilitiesById
	);
	const codeInterpreterCapableModels = getCapableModelIds(
		selectedModelIds,
		'code_interpreter',
		modelCapabilitiesById
	);

	const fileUploadEnabled =
		fileUploadCapableModels.length === selectedModelIds.length &&
		Boolean(user?.role === 'admin' || user?.permissions?.chat?.file_upload);

	const canCreateSkill = selectedModelIds.every(
		(id) =>
			(modelCapabilitiesById[id]?.builtin_tools ?? true) &&
			(models.find((model) => model.id === id)?.info?.meta?.builtinTools?.skills ?? true)
	);

	const showToolsButton = (tools ?? []).length > 0 || (toolServers ?? []).length > 0;
	const showSkillsButton = (skills ?? []).some((skill) => skill.is_active);
	const showWebSearchButton = Boolean(
		selectedModelIds.length === webSearchCapableModels.length &&
			config?.features?.enable_web_search &&
			(user?.role === 'admin' || user?.permissions?.features?.web_search)
	);
	const showCodeInterpreterButton = Boolean(
		selectedModelIds.length === codeInterpreterCapableModels.length &&
			config?.features?.enable_code_interpreter &&
			(user?.role === 'admin' || user?.permissions?.features?.code_interpreter)
	);
	const hasChatVariables = selectedModelIds.some(
		(modelId) =>
			(models.find((model) => model.id === modelId)?.info?.meta?.chat_variables_schema?.fields
				?.length ?? 0) > 0
	);

	return {
		modelCapabilitiesById,
		visionCapableModels,
		fileUploadCapableModels,
		fileUploadEnabled,
		webSearchCapableModels,
		codeInterpreterCapableModels,
		canCreateSkill,
		showToolsButton,
		showSkillsButton,
		showWebSearchButton,
		showCodeInterpreterButton,
		hasChatVariables
	};
};
