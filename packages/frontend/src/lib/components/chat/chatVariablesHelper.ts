import equal from 'fast-deep-equal';

export interface ChatVariableConflict {
	key: string;
	modelIds: string[];
}

export interface ChatVariablesFormResult {
	conflicts: ChatVariableConflict[];
	empty: boolean;
	missing: boolean;
	variables: Record<string, any>;
}

export const hasChatVariableValue = (value: unknown): boolean =>
	value !== undefined && value !== null && value !== '';

export const mergeChatVariableSchemas = (
	modelIds: string[] = [],
	availableModels: any[] = []
): { fields: any[]; conflicts: ChatVariableConflict[] } => {
	const byKey: Record<string, { field: any; modelIds: string[]; shape: Record<string, any> }> = {};
	const conflicts: ChatVariableConflict[] = [];

	for (const modelId of modelIds.filter(Boolean)) {
		const fields =
			availableModels.find((model) => model.id === modelId)?.info?.meta?.chat_variables_schema
				?.fields ?? [];
		for (const rawField of fields) {
			const field = {
				...rawField,
				type: rawField?.type ?? 'text',
				required: Boolean(rawField?.required)
			};
			if (!field?.key) continue;
			const { required: _required, ...shape } = field;

			const existing = byKey[field.key];
			if (!existing) {
				byKey[field.key] = {
					field,
					modelIds: [modelId],
					shape
				};
				continue;
			}

			if (!equal(existing.shape, shape)) {
				conflicts.push({
					key: field.key,
					modelIds: [...existing.modelIds, modelId]
				});
				continue;
			}

			existing.field = {
				...existing.field,
				required: existing.field.required || field.required
			};
			existing.modelIds.push(modelId);
		}
	}

	return {
		fields: Object.values(byKey).map((item) => item.field),
		conflicts
	};
};

export const getChatVariablesForm = (
	modelIds: string[] = [],
	values: Record<string, any> = {},
	availableModels: any[] = []
): ChatVariablesFormResult => {
	const { fields, conflicts } = mergeChatVariableSchemas(modelIds, availableModels);
	const empty =
		fields.length > 0 &&
		fields.every(
			(field) => !hasChatVariableValue(values?.[field.key]) && !hasChatVariableValue(field.default)
		);
	const missing = fields.some(
		(field) =>
			field.required &&
			!hasChatVariableValue(values?.[field.key]) &&
			!hasChatVariableValue(field.default)
	);
	const variables = fields.reduce(
		(acc, field) => {
			const { key, ...inputField } = field;
			acc[key] = {
				...inputField,
				default: hasChatVariableValue(values?.[key]) ? values[key] : inputField.default
			};
			return acc;
		},
		{} as Record<string, any>
	);

	return { conflicts, empty, missing, variables };
};
