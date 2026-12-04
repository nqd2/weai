import { pruneEmptyLocaleEntries } from '$lib/utils/localizedContent';
import { copyEditorDraft } from '../copyEditorDraft.svelte';
import { extractInputVariables } from '$lib/utils/promptVariables';

const chatVariableKeyRegex = /^[a-z][a-z0-9_]*$/;
export const getChatVariablesPreview = (prompt: string) => {
	const variables = extractInputVariables(prompt);
	const warnings: string[] = [];
	const seenDefinitions: Record<string, string> = {};
	const typedRegex = /{{\s*chat\.variables\.([a-zA-Z0-9_.-]+)\s*\|\s*([^}]*)\s*}}/g;
	const typedUserRegex = /{{\s*user\.variables\.([a-zA-Z0-9_.-]+)\s*\|\s*([^}]*)\s*}}/g;

	for (const match of prompt.matchAll(typedRegex)) {
		const key = match[1];
		const definition = match[2].trim();
		if (seenDefinitions[key] && seenDefinitions[key] !== definition) {
			warnings.push(`${key} has conflicting duplicate definitions`);
		}
		seenDefinitions[key] = definition;
	}

	const fields = Object.entries(variables)
		.filter(([name]) => name.startsWith('chat.variables.'))
		.map(([name, field]) => ({ key: name.replace('chat.variables.', ''), ...(field as any) }));
	const userFields = Object.entries(variables)
		.filter(([name]) => name.startsWith('user.variables.'))
		.map(([name]) => ({ key: name.replace('user.variables.', '') }));

	for (const match of prompt.matchAll(typedUserRegex)) {
		warnings.push(`${match[1]} uses metadata, but User Variables are configured by each user`);
	}

	for (const field of fields) {
		const key = field.key;
		if (!chatVariableKeyRegex.test(key)) {
			warnings.push(`${key} must be lowercase snake case`);
			continue;
		}

		if (field.type === 'select' && (!Array.isArray(field.options) || field.options.length === 0)) {
			warnings.push(`${key} select needs options=[...]`);
		}
	}

	for (const field of userFields) {
		if (!chatVariableKeyRegex.test(field.key)) {
			warnings.push(`${field.key} must be lowercase snake case`);
		}
	}

	return { fields, userFields, warnings };
};

export const toModelKnowledgeReference = (item: any) => {
	if (!item || typeof item !== 'object') {
		return item;
	}

	return Object.fromEntries(
		[
			'id',
			'name',
			'type',
			'description',
			'context',
			'legacy',
			'collection_name',
			'collection_names'
		]
			.filter((key) => item[key] !== undefined && item[key] !== null && item[key] !== '')
			.map((key) => [key, item[key]])
	);
};

interface ModelEditorDraft {
	info: Record<string, any>;
	id: string;
	name: string;
	params: Record<string, any>;
	edit: boolean;
	accessGrants: unknown[];
	capabilities: Record<string, boolean>;
	subagents: { model_ids: string[] };
	enableDescription: boolean;
	knowledge: unknown[];
	toolIds: string[];
	skillIds: string[];
	defaultFeatureIds: string[];
	builtinTools: Record<string, boolean>;
	defaultMeta: Record<string, any>;
	system: string;
}

/** Build the submitted model and the baseline used by the unsaved-changes guard. */
export function serializeModelEditor(draft: ModelEditorDraft) {
	const {
		info,
		id,
		name,
		params,
		edit,
		accessGrants,
		capabilities,
		subagents,
		enableDescription,
		knowledge,
		toolIds,
		skillIds,
		defaultFeatureIds,
		builtinTools,
		defaultMeta,
		system
	} = draft;
	const modelInfo = copyEditorDraft(info);
	modelInfo.id = id;
	modelInfo.name = name;
	modelInfo.params = { ...modelInfo.params, ...params };
	if (edit) delete modelInfo.access_grants;
	else modelInfo.access_grants = accessGrants;
	modelInfo.meta.capabilities = capabilities;
	if (subagents.model_ids.length > 0) {
		modelInfo.meta.subagents = { model_ids: subagents.model_ids };
	} else {
		delete modelInfo.meta.subagents;
	}
	if (enableDescription) {
		modelInfo.meta.description =
			(modelInfo.meta.description ?? '').trim() === '' ? null : modelInfo.meta.description;
	} else {
		modelInfo.meta.description = null;
	}
	if (knowledge.length > 0) {
		modelInfo.meta.knowledge = knowledge.map(toModelKnowledgeReference);
	} else if (modelInfo.meta.knowledge) {
		delete modelInfo.meta.knowledge;
	}
	if (toolIds.length > 0) {
		modelInfo.meta.toolIds = toolIds;
	} else if (modelInfo.meta.toolIds) {
		delete modelInfo.meta.toolIds;
	}
	if (skillIds.length > 0) {
		modelInfo.meta.skillIds = skillIds;
	} else if (modelInfo.meta.skillIds) {
		delete modelInfo.meta.skillIds;
	}
	if (defaultFeatureIds.length > 0 || defaultMeta.defaultFeatureIds?.length > 0) {
		modelInfo.meta.defaultFeatureIds = defaultFeatureIds;
	} else if (modelInfo.meta.defaultFeatureIds) {
		delete modelInfo.meta.defaultFeatureIds;
	}
	if (
		Object.keys(builtinTools).length > 0 ||
		Object.keys(defaultMeta.builtinTools ?? {}).length > 0
	) {
		modelInfo.meta.builtinTools = builtinTools;
	} else if (modelInfo.meta.builtinTools) {
		delete modelInfo.meta.builtinTools;
	}
	modelInfo.meta.i18n = pruneEmptyLocaleEntries(modelInfo.meta.i18n);
	if (Object.keys(modelInfo.meta.i18n).length === 0) {
		delete modelInfo.meta.i18n;
	}
	modelInfo.params.system = system.trim() === '' ? null : system;
	modelInfo.params.stop = params.stop
		? (typeof params.stop === 'string' ? params.stop.split(',') : params.stop).filter((s) =>
				s.trim()
			)
		: null;
	Object.keys(modelInfo.params).forEach((key) => {
		if (modelInfo.params[key] === '' || modelInfo.params[key] === null) {
			delete modelInfo.params[key];
		}
	});
	return modelInfo;
}
