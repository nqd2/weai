import { isTextGenerationModel } from '$lib/utils/textModels';

export const MANAGEMENT_PROVIDERS = new Set(['llama.cpp', 'lmstudio']);

export const normalizeProvider = (provider = '') => {
	const value = provider.trim().toLowerCase();
	if (value === 'lm studio' || value === 'lm-studio') return 'lmstudio';
	return value;
};

export function filterModels<T extends { value: string; model: any }>(
	items: T[],
	tag: string,
	connection: string,
	includeHidden: boolean
) {
	return items.filter(({ model, value }) => {
		if (tag && !(model?.tags ?? []).some((item) => item.name.toLowerCase() === tag.toLowerCase()))
			return false;
		if (
			connection &&
			!(connection === 'direct' ? model?.direct : model?.connection_type === connection)
		)
			return false;
		return isTextGenerationModel(model ?? value) && (includeHidden || !model?.info?.meta?.hidden);
	});
}
