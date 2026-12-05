/** Detach editable JSON data from a model or knowledge resource. */
export function copyEditorDraft<T>(value: T) {
	return $state.snapshot(value);
}
