import type { Component, ComponentProps, ComponentType, Snippet } from 'svelte';

/** Named slots accept snippets at runtime, including on components with legacy slot declarations. */
export type NamedSlotComponent<
	C extends ComponentType,
	Name extends string,
	Methods extends keyof InstanceType<C> = never
> = Component<
	ComponentProps<InstanceType<C>> & Partial<Record<Name, Snippet>>,
	Pick<InstanceType<C>, Methods>
>;
