<script lang="ts">
	import A2UINodeRenderer from '../A2UINodeRenderer.svelte';
	import {
		evaluateChecks,
		extractBoundPath,
		isForbiddenA2UIAction,
		sanitizeA2UIUrl
	} from '../parser';
	import { isPlainObject, resolveScopedPath } from '../pointer';
	import type { A2UIComponentNode, A2UIUserActionEvent } from '../types';
	import { type NodeProps, createValueResolver, getBoundInputPath } from '../renderHelpers';
	let {
		node,
		nodeId,
		surface,
		scope,
		itemIndex,
		depth,
		ancestors,
		readOnly,
		disabled,
		onDataChange,
		onAction
	}: NodeProps & { node: A2UIComponentNode } = $props();
	const { resolveProp, resolveString, resolveBoolean } = createValueResolver(() => ({
		surface,
		scope,
		itemIndex
	}));
	const isInteractionDisabled = $derived(readOnly || disabled);
	const nextAncestors = $derived.by(() => {
		const set = new Set(ancestors);
		set.add(nodeId);
		return set;
	});
	function extractButtonLabel(comp: A2UIComponentNode): string {
		if (typeof comp.child === 'string') {
			const childNode = surface?.components?.[comp.child];
			if (childNode && childNode.component === 'Text') {
				return resolveString(childNode.text, '').trim();
			}
		}
		if (comp.label !== undefined) {
			return resolveString(comp.label, '').trim();
		}
		return '';
	}
	function collectReferencedPaths(obj: unknown, acc: Set<string>) {
		if (Array.isArray(obj)) {
			for (const item of obj) collectReferencedPaths(item, acc);
			return;
		}
		if (!isPlainObject(obj)) return;
		const path = extractBoundPath(obj);
		if (path !== null) {
			acc.add(resolveScopedPath(path, scope));
			return;
		}
		for (const val of Object.values(obj)) {
			collectReferencedPaths(val, acc);
		}
	}
	const buttonValidation = $derived.by(() => {
		if (!node || node.component !== 'Button') {
			return { valid: true, errors: [] as string[], forbidden: false };
		}
		const action = node.action;
		const actionName = action?.event?.name ?? action?.functionCall?.call ?? '';
		if (actionName && isForbiddenA2UIAction(actionName)) {
			return {
				valid: false,
				errors: ['Action is restricted by security policy'],
				forbidden: true
			};
		}
		// 1. Evaluate button's own @checks
		const ownCheck = evaluateChecks(
			node['@checks'],
			undefined,
			surface?.dataModel ?? {},
			scope,
			itemIndex
		);
		if (!ownCheck.valid) {
			return { valid: false, errors: ownCheck.errors, forbidden: false };
		}
		// 2. Also check any input components bound to paths referenced in action.event.context
		if (action?.event?.context) {
			const referencedPaths = new Set<string>();
			collectReferencedPaths(action.event.context, referencedPaths);
			if (referencedPaths.size > 0) {
				const fieldErrors: string[] = [];
				for (const comp of Object.values(surface?.components ?? {})) {
					if (!comp || !Array.isArray(comp['@checks']) || comp['@checks'].length === 0) {
						continue;
					}
					const bPath = getBoundInputPath(comp);
					if (!bPath) continue;
					const absPath = resolveScopedPath(bPath, scope);
					if (!referencedPaths.has(absPath)) continue;
					const currentVal = resolveProp({ '@path': bPath });
					const res = evaluateChecks(
						comp['@checks'],
						currentVal,
						surface?.dataModel ?? {},
						scope,
						itemIndex
					);
					if (!res.valid) {
						fieldErrors.push(...res.errors);
					}
				}
				if (fieldErrors.length > 0) {
					return { valid: false, errors: fieldErrors, forbidden: false };
				}
			}
		}
		return { valid: true, errors: [] as string[], forbidden: false };
	});
	function handleButtonClick(event: MouseEvent, comp: A2UIComponentNode) {
		if (isInteractionDisabled || !buttonValidation.valid) {
			return;
		}
		const action = comp.action;
		if (!action) return;
		if (action.functionCall) {
			const callName = String(action.functionCall.call || '').trim();
			if (isForbiddenA2UIAction(callName)) return;
			if (callName === 'openUrl') {
				// Enforce user activation for external navigation
				if (event.isTrusted === false) return;
				const rawUrl = resolveProp(action.functionCall.args?.url);
				const safeUrl = sanitizeA2UIUrl(rawUrl);
				if (safeUrl && typeof window !== 'undefined') {
					window.open(safeUrl, '_blank', 'noopener,noreferrer');
				}
			}
			return;
		}
		if (action.event) {
			const name = String(action.event.name || '').trim();
			if (!name || isForbiddenA2UIAction(name)) return;
			const resolvedCtxRaw = action.event.context ? resolveProp(action.event.context) : {};
			const context = isPlainObject(resolvedCtxRaw) ? resolvedCtxRaw : {};
			const label = extractButtonLabel(comp);
			const userEvent: A2UIUserActionEvent = {
				name,
				surfaceId: surface.surfaceId,
				sourceComponentId: comp.id,
				timestamp: new Date().toISOString(),
				context,
				...(label ? { label } : {}),
				...(surface.sendDataModel ? { dataModel: surface.dataModel } : {})
			};
			onAction?.(userEvent);
		}
	}
</script>

{#if node.component === 'Button'}
	{@const variant = resolveString(node.variant, 'secondary').toLowerCase()}
	{@const btnDisabled =
		isInteractionDisabled || !buttonValidation.valid || resolveBoolean(node.disabled, false)}
	{@const variantClass =
		variant === 'primary'
			? 'bg-gray-900 text-white hover:bg-black dark:bg-white dark:text-gray-950 dark:hover:bg-gray-200 border border-transparent'
			: variant === 'destructive' || variant === 'danger'
				? 'border border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:bg-rose-500/20'
				: 'border border-gray-200 bg-white text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]'}
	<button
		type="button"
		disabled={btnDisabled}
		title={!buttonValidation.valid ? buttonValidation.errors.join('; ') : undefined}
		onclick={(e) => handleButtonClick(e, node)}
		class={`inline-flex items-center justify-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${variantClass}`}
	>
		{#if typeof node.child === 'string'}
			<A2UINodeRenderer
				nodeId={node.child}
				{surface}
				{scope}
				{itemIndex}
				depth={depth + 1}
				ancestors={nextAncestors}
				{readOnly}
				{disabled}
				{onDataChange}
				{onAction}
			/>
		{:else}
			{resolveString(node.label, 'Action')}
		{/if}
	</button>
{/if}
