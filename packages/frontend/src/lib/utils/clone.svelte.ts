/**
 * Unwraps Svelte 5 `$state` proxies before deep-cloning with `structuredClone`
 * so proxy instances never trigger `DataCloneError`.
 */
export function cloneSnapshot<T>(value: T): T {
	return structuredClone($state.snapshot(value) as T);
}
