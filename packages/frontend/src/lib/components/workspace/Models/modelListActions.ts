export const isPublicModel = (model) => {
	return (model?.access_grants ?? []).some(
		(g) => g.principal_type === 'user' && g.principal_id === '*' && g.permission === 'read'
	);
};

export const isSharedModel = (model) =>
	(model?.access_grants ?? []).length > 0 && !isPublicModel(model);

export const isPresetModel = (model: any) =>
	!!(model?.preset || model?.base_model_id || model?.info?.base_model_id);

export const modelTags = (model: any): string[] =>
	(model?.meta?.tags ?? [])
		.map((tag) => (typeof tag === 'string' ? tag : tag?.name))
		.filter(Boolean);

export function listenForShift(setPressed: (pressed: boolean) => void) {
	const onKey = (event: KeyboardEvent) => {
		if (event.key === 'Shift') setPressed(event.type === 'keydown');
	};
	const onBlur = () => setPressed(false);
	window.addEventListener('keydown', onKey);
	window.addEventListener('keyup', onKey);
	window.addEventListener('blur', onBlur);
	return () => {
		window.removeEventListener('keydown', onKey);
		window.removeEventListener('keyup', onKey);
		window.removeEventListener('blur', onBlur);
	};
}
