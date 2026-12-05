export const resolveDefaultModelIds = (
	models: { id: string; info?: { meta?: { hidden?: boolean } } }[],
	...preferences: (string[] | null | undefined)[]
): string[] => {
	const available = models.filter((model) => !model.info?.meta?.hidden).map((model) => model.id);
	for (const preference of preferences) {
		const selected = [...new Set(preference ?? [])].filter((id) => available.includes(id));
		if (selected.length) return selected;
	}
	return available.length ? [available[0]] : [];
};
