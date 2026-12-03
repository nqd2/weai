<script lang="ts">
	import DOMPurify from 'dompurify';
	import { marked } from 'marked';
	import MaterialFileIcon from '$lib/components/common/MaterialFileIcon.svelte';
	import A2UIChart from './A2UIChart.svelte';
	import A2UINodeRenderer from './A2UINodeRenderer.svelte';
	import {
		evaluateChecks,
		extractBoundPath,
		isForbiddenA2UIAction,
		resolveDynamicValue,
		sanitizeA2UIUrl
	} from './parser';
	import { isPlainObject, resolveScopedPath } from './pointer';
	import type {
		A2UIChartDataset,
		A2UIChoiceOption,
		A2UIComponentNode,
		A2UIListTemplate,
		A2UISurfaceState,
		A2UITabItem,
		A2UITableColumn,
		A2UIUserActionEvent
	} from './types';

	const MAX_DEPTH = 12;
	const MAX_LIST_ITEMS = 500;
	const SAFE_URI_RE = /^(?:https?:|mailto:|\/(?![\/\\]))/i;

	interface Props {
		nodeId: string;
		surface: A2UISurfaceState;
		scope?: string;
		itemIndex?: number;
		depth?: number;
		ancestors?: ReadonlySet<string>;
		readOnly?: boolean;
		disabled?: boolean;
		onDataChange?: (path: string, value: unknown, scope?: string) => void;
		onAction?: (event: A2UIUserActionEvent) => void;
	}

	let {
		nodeId,
		surface,
		scope = undefined,
		itemIndex = undefined,
		depth = 0,
		ancestors = new Set<string>(),
		readOnly = false,
		disabled = false,
		onDataChange = undefined,
		onAction = undefined
	}: Props = $props();

	let activeTabIndex = $state(0);
	let modalOpen = $state(false);
	let obscuredVisible = $state(false);
	let choiceSearch = $state('');
	let tableSearch = $state('');
	let tableSortKey = $state<string | null>(null);
	let tableSortDir = $state<'asc' | 'desc'>('asc');
	let localUnboundValue = $state<unknown>(undefined);

	const node = $derived<A2UIComponentNode | undefined>(surface?.components?.[nodeId]);
	const isCycleOrTooDeep = $derived(depth > MAX_DEPTH || ancestors.has(nodeId));
	const nextAncestors = $derived.by(() => {
		const set = new Set(ancestors);
		set.add(nodeId);
		return set;
	});

	const isInteractionDisabled = $derived(readOnly || disabled);

	function resolveProp(raw: unknown): unknown {
		return resolveDynamicValue(raw, surface?.dataModel ?? {}, scope, itemIndex);
	}

	function resolveString(raw: unknown, fallback = ''): string {
		const val = resolveProp(raw);
		if (val === null || val === undefined) return fallback;
		return String(val);
	}

	function resolveNumber(raw: unknown, fallback: number): number {
		const val = resolveProp(raw);
		const num = typeof val === 'number' ? val : Number(val);
		return Number.isFinite(num) ? num : fallback;
	}

	function resolveBoolean(raw: unknown, fallback = false): boolean {
		const val = resolveProp(raw);
		if (typeof val === 'boolean') return val;
		return fallback;
	}

	function renderSafeMarkdown(text: string): string {
		if (!text) return '';
		try {
			const hasBlockSyntax = /\n\s*([-*+]|\d+\.|>)\s+/.test(text) || text.includes('\n\n');
			const html = hasBlockSyntax
				? (marked.parse(text, { async: false, breaks: true, gfm: true }) as string)
				: (marked.parseInline(text, { async: false, breaks: true, gfm: true }) as string);

			const sanitized = DOMPurify.sanitize(html, {
				ALLOWED_TAGS: [
					'strong',
					'em',
					'b',
					'i',
					'u',
					's',
					'del',
					'code',
					'pre',
					'a',
					'br',
					'p',
					'ul',
					'ol',
					'li',
					'blockquote',
					'span'
				],
				ALLOWED_ATTR: ['href', 'title', 'target', 'rel', 'class'],
				ALLOWED_URI_REGEXP: SAFE_URI_RE
			});

			// Ensure links open safely with noopener,noreferrer
			return sanitized.replace(/<a\s+([^>]*href="[^"]+"[^>]*)>/gi, (_m, attrs: string) => {
				const cleanAttrs = attrs
					.replace(/\s*target="[^"]*"/gi, '')
					.replace(/\s*rel="[^"]*"/gi, '');
				return `<a ${cleanAttrs} target="_blank" rel="noopener noreferrer" class="text-blue-600 dark:text-blue-400 underline underline-offset-2 hover:opacity-80">`;
			});
		} catch {
			return text
				.replace(/&/g, '&amp;')
				.replace(/</g, '&lt;')
				.replace(/>/g, '&gt;');
		}
	}

	function getChildFlexStyle(childId: string): string {
		const childNode = surface?.components?.[childId];
		const w = childNode?.weight;
		if (typeof w === 'number' && Number.isFinite(w) && w > 0) {
			return `flex: ${w} 1 0%; min-width: 0;`;
		}
		return '';
	}

	function mapAlignClass(align: unknown, axis: 'row' | 'col'): string {
		const v = String(align || '').toLowerCase();
		if (axis === 'col') {
			if (v === 'center') return 'items-center';
			if (v === 'end' || v === 'right') return 'items-end';
			if (v === 'stretch') return 'items-stretch';
			return 'items-stretch';
		}
		if (v === 'start' || v === 'top') return 'items-start';
		if (v === 'end' || v === 'bottom') return 'items-end';
		if (v === 'stretch') return 'items-stretch';
		return 'items-center';
	}

	function mapJustifyClass(justify: unknown): string {
		const v = String(justify || '').toLowerCase();
		if (v === 'center') return 'justify-center';
		if (v === 'end' || v === 'right') return 'justify-end';
		if (v === 'spacebetween' || v === 'space-between' || v === 'between') return 'justify-between';
		if (v === 'spacearound' || v === 'space-around' || v === 'around') return 'justify-around';
		if (v === 'spaceevenly' || v === 'space-evenly' || v === 'evenly') return 'justify-evenly';
		return 'justify-start';
	}

	function isListTemplate(children: unknown): children is A2UIListTemplate {
		return (
			isPlainObject(children) &&
			typeof children.componentId === 'string' &&
			typeof children.path === 'string'
		);
	}

	function getBoundInputPath(comp: A2UIComponentNode): string | null {
		return extractBoundPath(comp.value) ?? extractBoundPath(comp.text);
	}

	function getBoundInputValue(comp: A2UIComponentNode, fallback: unknown): unknown {
		const path = getBoundInputPath(comp);
		if (path !== null) {
			const resolved = resolveProp({ '@path': path });
			return resolved === undefined ? fallback : resolved;
		}
		if (localUnboundValue !== undefined) {
			return localUnboundValue;
		}
		const literal = resolveProp(comp.value ?? comp.text);
		return literal === undefined ? fallback : literal;
	}

	function handleInputUpdate(comp: A2UIComponentNode, nextVal: unknown) {
		if (isInteractionDisabled) return;
		const path = getBoundInputPath(comp);
		if (path !== null && onDataChange) {
			onDataChange(path, nextVal, scope);
		} else {
			localUnboundValue = nextVal;
		}
	}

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
			const resolvedCtxRaw = action.event.context
				? resolveProp(action.event.context)
				: {};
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

	// Icon SVG allowlist paths (24x24 viewBox, stroke-based Heroicons style)
	const ICON_PATHS: Record<string, string> = {
		check: 'M4.5 12.75l6 6 9-13.5',
		'check-circle': 'M9 12.75L11.25 15 15 9.75M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
		alert: 'M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z',
		warning:
			'M12 9v3.75m-9.303 3.376c-.866 1.5.217 3.374 1.948 3.374h14.71c1.73 0 2.813-1.874 1.948-3.374L13.949 3.378c-.866-1.5-3.032-1.5-3.898 0L2.697 16.126zM12 15.75h.007v.008H12v-.008z',
		error: 'M9.75 9.75l4.5 4.5m0-4.5l-4.5 4.5M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
		info: 'M11.25 11.25l.041-.02a.75.75 0 011.063.852l-.708 2.836a.75.75 0 001.063.853l.041-.021M21 12a9 9 0 11-18 0 9 9 0 0118 0zm-9-3.75h.008v.008H12V8.25z',
		x: 'M6 18L18 6M6 6l12 12',
		plus: 'M12 4.5v15m7.5-7.5h-15',
		minus: 'M5 12h14',
		search: 'M21 21l-5.197-5.197m0 0A7.5 7.5 0 105.196 5.196a7.5 7.5 0 0010.607 10.607z',
		calendar:
			'M6.75 3v2.25M17.25 3v2.25M3 18.75V7.5a2.25 2.25 0 012.25-2.25h13.5A2.25 2.25 0 0121 7.5v11.25m-18 0A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75m-18 0v-7.5A2.25 2.25 0 015.25 9h13.5A2.25 2.25 0 0121 11.25v7.5',
		clock: 'M12 6v6h4.5m4.5 0a9 9 0 11-18 0 9 9 0 0118 0z',
		mail: 'M21.75 6.75v10.5a2.25 2.25 0 01-2.25 2.25h-15a2.25 2.25 0 01-2.25-2.25V6.75m19.5 0A2.25 2.25 0 0019.5 4.5h-15a2.25 2.25 0 00-2.25 2.25m19.5 0v.243a2.25 2.25 0 01-1.07 1.916l-7.5 4.615a2.25 2.25 0 01-2.36 0L3.32 8.91a2.25 2.25 0 01-1.07-1.916V6.75',
		user: 'M15.75 6a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0zM4.501 20.118a7.5 7.5 0 0114.998 0A17.933 17.933 0 0112 21.75c-2.676 0-5.216-.584-7.499-1.632z',
		users: 'M15 19.128a9.38 9.38 0 002.625.372 9.337 9.337 0 004.121-.952 4.125 4.125 0 00-7.533-2.493M15 19.128v-.003c0-1.113-.285-2.16-.786-3.07M15 19.128v.106A12.318 12.318 0 018.624 21c-2.331 0-4.512-.645-6.374-1.766l-.001-.109a6.375 6.375 0 0111.964-3.07M12 6.375a3.375 3.375 0 11-6.75 0 3.375 3.375 0 016.75 0zm8.25 2.25a2.625 2.625 0 11-5.25 0 2.625 2.625 0 015.25 0z',
		star: 'M11.48 3.499a.562.562 0 011.04 0l2.125 5.111a.563.563 0 00.475.345l5.518.442c.499.04.701.663.321.988l-4.204 3.602a.563.563 0 00-.182.557l1.285 5.385a.562.562 0 01-.84.61l-4.725-2.885a.563.563 0 00-.586 0L6.982 20.54a.562.562 0 01-.84-.61l1.285-5.386a.562.562 0 00-.182-.557l-4.204-3.602a.563.563 0 01.321-.988l5.518-.442a.563.563 0 00.475-.345L11.48 3.5z',
		heart: 'M21 8.25c0-2.485-2.099-4.5-4.688-4.5-1.935 0-3.597 1.126-4.312 2.733-.715-1.607-2.377-2.733-4.313-2.733C5.1 3.75 3 5.765 3 8.25c0 7.22 9 12 9 12s9-4.78 9-12z',
		settings:
			'M9.594 3.94c.09-.542.56-.94 1.11-.94h2.593c.55 0 1.02.398 1.11.94l.213 1.281c.063.374.313.686.645.87.074.04.147.083.22.127.324.196.72.257 1.075.124l1.217-.456a1.125 1.125 0 011.37.49l1.296 2.247a1.125 1.125 0 01-.26 1.431l-1.003.827c-.293.24-.438.613-.431.992a6.759 6.759 0 010 .255c-.007.378.138.75.43.99l1.005.828c.424.35.534.954.26 1.43l-1.298 2.247a1.125 1.125 0 01-1.369.491l-1.217-.456c-.355-.133-.75-.072-1.076.124a6.57 6.57 0 01-.22.128c-.331.183-.581.495-.644.869l-.213 1.28c-.09.543-.56.941-1.11.941h-2.594c-.55 0-1.02-.398-1.11-.94l-.213-1.281c-.062-.374-.312-.686-.644-.87a6.52 6.52 0 01-.22-.127c-.325-.196-.72-.257-1.076-.124l-1.217.456a1.125 1.125 0 01-1.369-.49l-1.297-2.247a1.125 1.125 0 01.26-1.431l1.004-.827c.292-.24.437-.613.43-.992a6.932 6.932 0 010-.255c.007-.378-.138-.75-.43-.99l-1.004-.828a1.125 1.125 0 01-.26-1.43l1.297-2.247a1.125 1.125 0 011.37-.491l1.216.456c.356.133.751.072 1.076-.124.072-.044.146-.087.22-.128.332-.183.582-.495.644-.869l.214-1.281z M15 12a3 3 0 11-6 0 3 3 0 016 0z',
		download: 'M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M16.5 12L12 16.5m0 0L7.5 12m4.5 4.5V3',
		upload: 'M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5',
		'external-link':
			'M13.5 6H5.25A2.25 2.25 0 003 8.25v10.5A2.25 2.25 0 005.25 21h10.5A2.25 2.25 0 0018 18.75V10.5m-10.5 6L21 3m0 0h-5.25M21 3v5.25',
		link: 'M13.19 8.688a4.5 4.5 0 011.242 7.244l-4.5 4.5a4.5 4.5 0 01-6.364-6.364l1.757-1.757m13.35-.622l1.757-1.757a4.5 4.5 0 00-6.364-6.364l-4.5 4.5a4.5 4.5 0 001.242 7.244',
		'arrow-up': 'M4.5 10.5L12 3m0 0l7.5 7.5M12 3v18',
		'arrow-down': 'M19.5 13.5L12 21m0 0l-7.5-7.5M12 21V3',
		'arrow-right': 'M13.5 4.5L21 12m0 0l-7.5 7.5M21 12H3',
		'chevron-right': 'M8.25 4.5l7.5 7.5-7.5 7.5',
		sparkles:
			'M9.813 15.904L9 18.75l-.813-2.846a4.5 4.5 0 00-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 003.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 003.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 00-3.09 3.09z',
		chart: 'M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z',
		folder: 'M2.25 12.75V12A2.25 2.25 0 014.5 9.75h15A2.25 2.25 0 0121.75 12v.75m-8.69-6.44l-2.12-2.12a1.5 1.5 0 00-1.061-.44H4.5A2.25 2.25 0 002.25 6v12a2.25 2.25 0 002.25 2.25h15A2.25 2.25 0 0021.75 18V9a2.25 2.25 0 00-2.25-2.25h-5.379a1.5 1.5 0 01-1.06-.44z',
		file: 'M19.5 14.25v-2.625a3.375 3.375 0 00-3.375-3.375h-1.5A1.125 1.125 0 0113.5 7.125v-1.5a3.375 3.375 0 00-3.375-3.375H8.25m2.25 0H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 00-9-9z',
		code: 'M17.25 6.75L22.5 12l-5.25 5.25m-10.5 0L1.5 12l5.25-5.25m7.5-3l-4.5 16.5',
		database:
			'M20.25 6.375c0 2.278-3.694 4.125-8.25 4.125S3.75 8.653 3.75 6.375m16.5 0c0-2.278-3.694-4.125-8.25-4.125S3.75 4.097 3.75 6.375m16.5 0v11.25c0 2.278-3.694 4.125-8.25 4.125s-8.25-1.847-8.25-4.125V6.375',
		shield: 'M9 12.75L11.25 15 15 9.75m-3-7.036A11.959 11.959 0 013.598 6 11.99 11.99 0 003 9.749c0 5.592 3.824 10.29 9 11.623 5.176-1.332 9-6.03 9-11.622 0-1.31-.21-2.571-.598-3.751h-.152c-3.196 0-6.1-1.248-8.25-3.285z',
		lock: 'M16.5 10.5V6.75a4.5 4.5 0 10-9 0v3.75m-.75 11.25h10.5a2.25 2.25 0 002.25-2.25v-6.75a2.25 2.25 0 00-2.25-2.25H6.75a2.25 2.25 0 00-2.25 2.25v6.75a2.25 2.25 0 002.25 2.25z',
		bell: 'M14.857 17.082a23.848 23.848 0 005.454-1.31A8.967 8.967 0 0118 9.75v-.7V9A6 6 0 006 9v.75a8.967 8.967 0 01-2.312 6.022c1.733.64 3.56 1.085 5.455 1.31m5.714 0a24.255 24.255 0 01-5.714 0m5.714 0a3 3 0 11-5.714 0',
		globe: 'M12 21a9.004 9.004 0 008.716-6.747M12 21a9.004 9.004 0 01-8.716-6.747M12 21c2.485 0 4.5-4.03 4.5-9S14.485 3 12 3m0 18c-2.485 0-4.5-4.03-4.5-9S9.515 3 12 3m0 0a8.997 8.997 0 017.843 4.582M12 3a8.997 8.997 0 00-7.843 4.582',
		home: 'M2.25 12l8.954-8.955c.44-.439 1.152-.439 1.591 0L21.75 12M4.5 9.75v10.125c0 .621.504 1.125 1.125 1.125H9.75v-4.875c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125V21h4.125c.621 0 1.125-.504 1.125-1.125V9.75',
		edit: 'M16.862 4.487l1.687-1.688a1.875 1.875 0 112.652 2.652L10.582 16.07a4.5 4.5 0 01-1.897 1.13L6 18l.8-2.685a4.5 4.5 0 011.13-1.897l8.932-8.931z',
		trash: 'M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0',
		refresh: 'M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182m0-4.991v4.99',
		send: 'M6 12L3.269 3.126A59.768 59.768 0 0121.485 12 59.77 59.77 0 013.27 20.876L5.999 12zm0 0h7.5',
		play: 'M5.25 5.653c0-.856.917-1.398 1.667-.986l11.54 6.348a1.125 1.125 0 010 1.971l-11.54 6.347a1.125 1.125 0 01-1.667-.985V5.653z',
		pause: 'M15.75 5.25v13.5m-7.5-13.5v13.5'
	};

	function resolveIconPath(name: string): string {
		const normalized = name.toLowerCase().trim().replace(/_/g, '-');
		return ICON_PATHS[normalized] ?? ICON_PATHS.sparkles;
	}

	function normalizeTableColumns(comp: A2UIComponentNode, rows: Record<string, unknown>[]): A2UITableColumn[] {
		const rawCols = resolveProp(comp.columns);
		if (Array.isArray(rawCols) && rawCols.length > 0) {
			return rawCols
				.map((col): A2UITableColumn | null => {
					if (typeof col === 'string') {
						return { key: col, label: col, sortable: true };
					}
					if (isPlainObject(col) && typeof col.key === 'string') {
						return {
							key: col.key,
							label: (col.label ?? col.header ?? col.key) as any,
							sortable: col.sortable !== false,
							align: (col.align as A2UITableColumn['align']) ?? 'left',
							type: col.type as A2UITableColumn['type']
						};
					}
					return null;
				})
				.filter((c): c is A2UITableColumn => c !== null);
		}
		if (rows.length > 0 && isPlainObject(rows[0])) {
			return Object.keys(rows[0]).map((key) => ({ key, label: key, sortable: true }));
		}
		return [];
	}

	function normalizeTableRows(comp: A2UIComponentNode): Record<string, unknown>[] {
		const rawRows = resolveProp(comp.rows ?? comp.data);
		if (!Array.isArray(rawRows)) return [];
		return rawRows.map((row) => {
			if (isPlainObject(row)) return row;
			if (Array.isArray(row)) {
				const mapped: Record<string, unknown> = {};
				row.forEach((cell, i) => {
					mapped[String(i)] = cell;
				});
				return mapped;
			}
			return { value: row };
		});
	}

	function toggleTableSort(key: string) {
		if (tableSortKey === key) {
			tableSortDir = tableSortDir === 'asc' ? 'desc' : 'asc';
		} else {
			tableSortKey = key;
			tableSortDir = 'asc';
		}
	}

	function normalizeChartProps(comp: A2UIComponentNode): {
		labels: string[];
		datasets: A2UIChartDataset[];
	} {
		const resolvedLabels = resolveProp(comp.labels);
		const resolvedDatasets = resolveProp(comp.datasets);
		if (Array.isArray(resolvedDatasets) && resolvedDatasets.length > 0) {
			return {
				labels: Array.isArray(resolvedLabels) ? resolvedLabels.map((l) => String(l ?? '')) : [],
				datasets: resolvedDatasets
					.filter((ds): ds is Record<string, unknown> => isPlainObject(ds))
					.map((ds) => ({
						label: ds.label !== undefined ? String(ds.label) : undefined,
						data: Array.isArray(ds.data) ? ds.data.map((v) => Number(v) || 0) : [],
						backgroundColor: ds.backgroundColor as string | string[] | undefined,
						borderColor: ds.borderColor as string | string[] | undefined,
						fill: typeof ds.fill === 'boolean' ? ds.fill : undefined
					}))
			};
		}

		// Shorthand data: { labels: [...], datasets: [...] } or [{ label: "Jan", value: 42 }, ...]
		const shorthandData = resolveProp(comp.data);
		if (isPlainObject(shorthandData) && Array.isArray(shorthandData.datasets) && shorthandData.datasets.length > 0) {
			const nestedLabels = Array.isArray(shorthandData.labels)
				? shorthandData.labels
				: Array.isArray(resolvedLabels)
					? resolvedLabels
					: [];
			return {
				labels: nestedLabels.map((l) => String(l ?? '')),
				datasets: shorthandData.datasets
					.filter((ds): ds is Record<string, unknown> => isPlainObject(ds))
					.map((ds) => ({
						label: ds.label !== undefined ? String(ds.label) : undefined,
						data: Array.isArray(ds.data) ? ds.data.map((v) => Number(v) || 0) : [],
						backgroundColor: ds.backgroundColor as string | string[] | undefined,
						borderColor: ds.borderColor as string | string[] | undefined,
						fill: typeof ds.fill === 'boolean' ? ds.fill : undefined
					}))
			};
		}
		if (Array.isArray(shorthandData) && shorthandData.length > 0) {
			const labels: string[] = [];
			const values: number[] = [];
			for (const item of shorthandData) {
				if (isPlainObject(item)) {
					labels.push(String(item.label ?? item.name ?? item.x ?? ''));
					values.push(Number(item.value ?? item.y ?? 0) || 0);
				} else {
					labels.push(String(labels.length + 1));
					values.push(Number(item) || 0);
				}
			}
			return {
				labels,
				datasets: [{ label: resolveString(comp.seriesLabel, 'Value'), data: values }]
			};
		}

		return { labels: [], datasets: [] };
	}

	function normalizeChoiceOptions(comp: A2UIComponentNode): A2UIChoiceOption[] {
		const rawOpts = resolveProp(comp.options);
		if (!Array.isArray(rawOpts)) return [];
		return rawOpts
			.map((opt): A2UIChoiceOption | null => {
				if (typeof opt === 'string' || typeof opt === 'number') {
					return { label: String(opt), value: String(opt) };
				}
				if (isPlainObject(opt) && opt.value !== undefined) {
					return {
						label: (opt.label ?? opt.value) as any,
						value: String(opt.value),
						description: opt.description as any
					};
				}
				return null;
			})
			.filter((o): o is A2UIChoiceOption => o !== null);
	}
</script>

{#if isCycleOrTooDeep}
	<div
		class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-2.5 py-1.5 text-xs text-gray-500 dark:text-gray-400"
	>
		Nested component depth limit reached ({nodeId})
	</div>
{:else if !node}
	<!-- Streaming placeholder when referenced child has not arrived yet -->
	<div class="h-4 w-24 animate-pulse rounded bg-gray-200/70 dark:bg-white/[0.06]"></div>
{:else if node.component === 'Column'}
	{@const gap = resolveNumber(node.gap, 12)}
	<div
		class={`flex flex-col ${mapAlignClass(node.align ?? node.alignment, 'col')} ${mapJustifyClass(node.justify ?? node.distribution)}`}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class="w-full min-w-0" style={getChildFlexStyle(childId)}>
					<A2UINodeRenderer
						nodeId={childId}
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
				</div>
			{/each}
		{:else if isListTemplate(node.children)}
			{@const tpl = node.children}
			{@const listPath = resolveScopedPath(tpl.path, scope)}
			{@const items = resolveProp({ '@path': tpl.path })}
			{#if Array.isArray(items)}
				{#each items.slice(0, MAX_LIST_ITEMS) as _item, idx (idx)}
					<div class="w-full min-w-0">
						<A2UINodeRenderer
							nodeId={tpl.componentId}
							{surface}
							scope={`${listPath}/${idx}`}
							itemIndex={idx}
							depth={depth + 1}
							ancestors={nextAncestors}
							{readOnly}
							{disabled}
							{onDataChange}
							{onAction}
						/>
					</div>
				{/each}
			{/if}
		{/if}
	</div>
{:else if node.component === 'Row'}
	{@const gap = resolveNumber(node.gap, 12)}
	{@const shouldWrap = node.wrap !== false}
	<div
		class={`flex flex-row ${shouldWrap ? 'flex-wrap' : 'flex-nowrap overflow-x-auto'} ${mapAlignClass(node.align ?? node.alignment, 'row')} ${mapJustifyClass(node.justify ?? node.distribution)}`}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class="min-w-0" style={getChildFlexStyle(childId)}>
					<A2UINodeRenderer
						nodeId={childId}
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
				</div>
			{/each}
		{/if}
	</div>
{:else if node.component === 'List'}
	{@const orientation = resolveString(node.orientation ?? node.direction, 'vertical').toLowerCase()}
	{@const isHorizontal = orientation === 'horizontal'}
	{@const gap = resolveNumber(node.gap, 10)}
	<div
		class={isHorizontal
			? 'flex flex-row overflow-x-auto pb-1'
			: 'flex flex-col'}
		style={`gap: ${Math.max(0, Math.min(gap, 48))}px`}
	>
		{#if Array.isArray(node.children)}
			{#each node.children as childId (childId)}
				<div class={isHorizontal ? 'shrink-0' : 'w-full min-w-0'}>
					<A2UINodeRenderer
						nodeId={childId}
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
				</div>
			{/each}
		{:else if isListTemplate(node.children)}
			{@const tpl = node.children}
			{@const listPath = resolveScopedPath(tpl.path, scope)}
			{@const items = resolveProp({ '@path': tpl.path })}
			{#if Array.isArray(items) && items.length > 0}
				{#each items.slice(0, MAX_LIST_ITEMS) as _item, idx (idx)}
					<div class={isHorizontal ? 'shrink-0' : 'w-full min-w-0'}>
						<A2UINodeRenderer
							nodeId={tpl.componentId}
							{surface}
							scope={`${listPath}/${idx}`}
							itemIndex={idx}
							depth={depth + 1}
							ancestors={nextAncestors}
							{readOnly}
							{disabled}
							{onDataChange}
							{onAction}
						/>
					</div>
				{/each}
				{#if items.length > MAX_LIST_ITEMS}
					<div class="text-xs text-gray-500 dark:text-gray-400">
						Showing first {MAX_LIST_ITEMS} of {items.length} items
					</div>
				{/if}
			{:else}
				<div
					class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-4 text-center text-xs text-gray-500 dark:text-gray-400"
				>
					No items
				</div>
			{/if}
		{/if}
	</div>
{:else if node.component === 'Card'}
	{@const cardTitle = resolveString(node.title, '')}
	{@const cardSubtitle = resolveString(node.subtitle ?? node.description, '')}
	<div
		class="rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/80 dark:bg-white/[0.03] p-4"
	>
		{#if cardTitle || cardSubtitle}
			<div class="mb-3 space-y-0.5">
				{#if cardTitle}
					<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">{cardTitle}</div>
				{/if}
				{#if cardSubtitle}
					<div class="text-xs text-gray-500 dark:text-gray-400">{cardSubtitle}</div>
				{/if}
			</div>
		{/if}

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
		{:else if Array.isArray(node.children)}
			<div class="flex flex-col gap-3">
				{#each node.children as childId (childId)}
					<A2UINodeRenderer
						nodeId={childId}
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
				{/each}
			</div>
		{/if}
	</div>
{:else if node.component === 'Tabs'}
	{@const tabs = Array.isArray(node.tabs) ? (node.tabs as A2UITabItem[]) : []}
	{@const safeIndex = tabs.length > 0 ? Math.min(activeTabIndex, tabs.length - 1) : 0}
	<div class="w-full space-y-3">
		<div
			role="tablist"
			class="flex flex-wrap gap-1 border-b border-gray-200/80 dark:border-white/[0.08] pb-2"
		>
			{#each tabs as tab, idx (idx)}
				{@const tabLabel = resolveString(tab.title, `Tab ${idx + 1}`)}
				{@const selected = idx === safeIndex}
				<button
					type="button"
					role="tab"
					aria-selected={selected}
					onclick={() => (activeTabIndex = idx)}
					class={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
						selected
							? 'bg-gray-900 text-white dark:bg-white dark:text-gray-950'
							: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-white/[0.06]'
					}`}
				>
					{tabLabel}
				</button>
			{/each}
		</div>

		{#if tabs[safeIndex]?.child}
			<A2UINodeRenderer
				nodeId={tabs[safeIndex].child}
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
		{/if}
	</div>
{:else if node.component === 'Modal'}
	{@const modalTitle = resolveString(node.title, '')}
	{@const contentChildId =
		typeof node.child === 'string'
			? node.child
			: typeof node.contentChild === 'string'
				? node.contentChild
				: undefined}
	<div>
		{#if typeof node.trigger === 'string'}
			<!-- svelte-ignore a11y_click_events_have_key_events -->
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div class="inline-block" onclick={() => (modalOpen = true)}>
				<A2UINodeRenderer
					nodeId={node.trigger}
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
			</div>
		{:else}
			<button
				type="button"
				onclick={() => (modalOpen = true)}
				class="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] transition"
			>
				{modalTitle || 'Open Details'}
			</button>
		{/if}

		{#if modalOpen}
			<div
				role="dialog"
				aria-modal="true"
				tabindex="-1"
				onkeydown={(e) => {
					if (e.key === 'Escape') modalOpen = false;
				}}
				class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
			>
				<div
					class="w-full max-w-xl max-h-[85dvh] flex flex-col rounded-2xl border border-gray-200/80 dark:border-white/[0.08] bg-white dark:bg-gray-900 shadow-xl"
				>
					<div
						class="flex items-center justify-between border-b border-gray-200/80 dark:border-white/[0.08] px-4 py-3"
					>
						<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">
							{modalTitle || 'Details'}
						</div>
						<button
							type="button"
							aria-label="Close"
							onclick={() => (modalOpen = false)}
							class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-white/[0.08] transition"
						>
							<svg class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
								<path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
							</svg>
						</button>
					</div>
					<div class="overflow-y-auto p-4">
						{#if contentChildId}
							<A2UINodeRenderer
								nodeId={contentChildId}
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
						{/if}
					</div>
				</div>
			</div>
		{/if}
	</div>
{:else if node.component === 'Divider'}
	{@const orientation = resolveString(node.orientation, 'horizontal').toLowerCase()}
	{#if orientation === 'vertical'}
		<div class="mx-1 self-stretch border-l border-gray-200/80 dark:border-white/[0.08]"></div>
	{:else}
		<hr class="my-1 border-0 border-t border-gray-200/80 dark:border-white/[0.08]" />
	{/if}
{:else if node.component === 'Text'}
	{@const textStr = resolveString(node.text, '')}
	{@const variant = resolveString(node.variant, 'body').toLowerCase()}
	{@const html = renderSafeMarkdown(textStr)}
	{#if variant === 'h1'}
		<h1 class="text-xl font-semibold tracking-tight text-gray-900 dark:text-gray-50">
			{@html html}
		</h1>
	{:else if variant === 'h2'}
		<h2 class="text-lg font-semibold tracking-tight text-gray-900 dark:text-gray-100">
			{@html html}
		</h2>
	{:else if variant === 'h3'}
		<h3 class="text-base font-semibold text-gray-900 dark:text-gray-100">
			{@html html}
		</h3>
	{:else if variant === 'h4'}
		<h4 class="text-sm font-semibold text-gray-800 dark:text-gray-100">
			{@html html}
		</h4>
	{:else if variant === 'h5'}
		<h5 class="text-xs font-semibold uppercase tracking-wide text-gray-700 dark:text-gray-300">
			{@html html}
		</h5>
	{:else if variant === 'caption'}
		<p class="text-xs text-gray-500 dark:text-gray-400">
			{@html html}
		</p>
	{:else}
		<div class="text-sm leading-relaxed text-gray-800 dark:text-gray-200">
			{@html html}
		</div>
	{/if}
{:else if node.component === 'Image'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const alt = resolveString(node.alt, '')}
	{@const variant = resolveString(node.variant, 'mediumFeature').toLowerCase()}
	{@const fit = resolveString(node.fit, 'cover').toLowerCase()}
	{@const sizeClass =
		variant === 'icon'
			? 'size-6 rounded'
			: variant === 'avatar'
				? 'size-10 rounded-full'
				: variant === 'smallfeature'
					? 'max-h-36 rounded-lg'
					: variant === 'largefeature' || variant === 'header'
						? 'w-full max-h-80 rounded-xl'
						: 'max-h-56 rounded-xl'}
	{@const fitClass =
		fit === 'contain'
			? 'object-contain'
			: fit === 'fill'
				? 'object-fill'
				: 'object-cover'}
	{#if safeUrl}
		<img
			src={safeUrl}
			{alt}
			loading="lazy"
			class={`border border-gray-200/80 dark:border-white/[0.08] ${sizeClass} ${fitClass}`}
		/>
	{:else}
		<div
			class="inline-flex items-center gap-1.5 rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Image unavailable
		</div>
	{/if}
{:else if node.component === 'Icon'}
	{@const iconName = resolveString(node.name, 'sparkles')}
	{@const filename = resolveString(node.filename, '')}
	{@const mimeType = resolveString(node.mimeType, '')}
	{@const size = resolveString(node.size, 'md').toLowerCase()}
	{@const sizeClass = size === 'sm' ? 'size-4' : size === 'lg' ? 'size-6' : 'size-5'}
	{#if filename || mimeType}
		<MaterialFileIcon
			filename={filename || undefined}
			mimeType={mimeType || undefined}
			className={sizeClass}
		/>
	{:else}
		<svg
			class={`${sizeClass} shrink-0 text-gray-600 dark:text-gray-300`}
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			stroke-width="1.75"
			aria-hidden="true"
		>
			<path stroke-linecap="round" stroke-linejoin="round" d={resolveIconPath(iconName)} />
		</svg>
	{/if}
{:else if node.component === 'Video'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const safePoster = sanitizeA2UIUrl(resolveProp(node.poster))}
	{#if safeUrl}
		<!-- svelte-ignore a11y_media_has_caption -->
		<video
			src={safeUrl}
			poster={safePoster ?? undefined}
			controls
			preload="metadata"
			class="w-full max-h-96 rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-black"
		></video>
	{:else}
		<div
			class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Video source unavailable
		</div>
	{/if}
{:else if node.component === 'AudioPlayer'}
	{@const safeUrl = sanitizeA2UIUrl(resolveProp(node.url))}
	{@const description = resolveString(node.description ?? node.title, '')}
	{#if safeUrl}
		<div
			class="flex flex-col gap-1.5 rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02] p-3"
		>
			{#if description}
				<div class="text-xs font-medium text-gray-700 dark:text-gray-200">{description}</div>
			{/if}
			<audio src={safeUrl} controls preload="metadata" class="w-full h-9"></audio>
		</div>
	{:else}
		<div
			class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
		>
			Audio source unavailable
		</div>
	{/if}
{:else if node.component === 'Badge'}
	{@const label = resolveString(node.label ?? node.text ?? node.value, '')}
	{@const variant = resolveString(node.variant ?? node.tone, 'default').toLowerCase()}
	{@const badgeClass =
		variant === 'success' || variant === 'emerald' || variant === 'green'
			? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
			: variant === 'warning' || variant === 'amber' || variant === 'yellow'
				? 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'
				: variant === 'error' || variant === 'danger' || variant === 'rose' || variant === 'red'
					? 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300'
					: variant === 'info' || variant === 'blue'
						? 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
						: 'border-gray-200/80 bg-gray-100/80 text-gray-700 dark:border-white/[0.1] dark:bg-white/[0.06] dark:text-gray-200'}
	<span
		class={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${badgeClass}`}
	>
		{label}
	</span>
{:else if node.component === 'Metric'}
	{@const label = resolveString(node.label ?? node.title, '')}
	{@const value = resolveString(node.value, '—')}
	{@const prefix = resolveString(node.prefix, '')}
	{@const suffix = resolveString(node.suffix ?? node.unit, '')}
	{@const delta = resolveString(node.delta ?? node.change, '')}
	{@const trend = resolveString(node.trend, '').toLowerCase()}
	{@const description = resolveString(node.description ?? node.caption, '')}
	{@const trendClass =
		trend === 'up' || trend === 'positive'
			? 'text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-500/10 border-emerald-200 dark:border-emerald-500/30'
			: trend === 'down' || trend === 'negative'
				? 'text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-500/10 border-rose-200 dark:border-rose-500/30'
				: 'text-gray-600 dark:text-gray-300 bg-gray-100 dark:bg-white/[0.06] border-gray-200/80 dark:border-white/[0.1]'}
	<div
		class="rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/80 dark:bg-white/[0.03] p-3.5"
	>
		{#if label}
			<div class="text-xs font-medium text-gray-500 dark:text-gray-400">{label}</div>
		{/if}
		<div class="mt-1 flex flex-wrap items-baseline gap-2">
			<div class="text-2xl font-semibold tracking-tight tabular-nums text-gray-900 dark:text-gray-50">
				{prefix}{value}{#if suffix}<span class="ml-0.5 text-sm font-normal text-gray-500 dark:text-gray-400">{suffix}</span>{/if}
			</div>
			{#if delta}
				<span class={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium ${trendClass}`}>
					{#if trend === 'up' || trend === 'positive'}↑ {:else if trend === 'down' || trend === 'negative'}↓ {/if}{delta}
				</span>
			{/if}
		</div>
		{#if description}
			<div class="mt-1 text-xs text-gray-500 dark:text-gray-400">{description}</div>
		{/if}
	</div>
{:else if node.component === 'Table'}
	{@const rawRows = normalizeTableRows(node)}
	{@const columns = normalizeTableColumns(node, rawRows)}
	{@const tableTitle = resolveString(node.title, '')}
	{@const searchable = node.searchable === true || (node.searchable !== false && rawRows.length > 5)}
	{@const filteredRows = (() => {
		const q = tableSearch.trim().toLowerCase();
		const base = q
			? rawRows.filter((row) =>
					columns.some((col) =>
						String(row[col.key] ?? '')
							.toLowerCase()
							.includes(q)
					)
				)
			: rawRows;
		if (!tableSortKey) return base;
		const key = tableSortKey;
		const dir = tableSortDir === 'asc' ? 1 : -1;
		return [...base].sort((a, b) => {
			const av = a[key];
			const bv = b[key];
			const an = typeof av === 'number' ? av : Number(av);
			const bn = typeof bv === 'number' ? bv : Number(bv);
			if (Number.isFinite(an) && Number.isFinite(bn) && av !== '' && bv !== '') {
				return (an - bn) * dir;
			}
			return String(av ?? '').localeCompare(String(bv ?? '')) * dir;
		});
	})()}
	<div
		class="w-full overflow-hidden rounded-xl border border-gray-200/80 dark:border-white/[0.08] bg-white/70 dark:bg-white/[0.02]"
	>
		{#if tableTitle || searchable}
			<div
				class="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200/80 dark:border-white/[0.08] px-3.5 py-2.5"
			>
				{#if tableTitle}
					<div class="text-sm font-medium text-gray-800 dark:text-gray-100">{tableTitle}</div>
				{/if}
				{#if searchable}
					<input
						type="search"
						value={tableSearch}
						oninput={(e) => (tableSearch = (e.currentTarget as HTMLInputElement).value)}
						placeholder="Filter rows..."
						class="w-full sm:w-52 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs text-gray-800 placeholder-gray-400 focus:border-blue-500 focus:outline-none dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
					/>
				{/if}
			</div>
		{/if}

		<div class="overflow-x-auto">
			<table class="w-full border-collapse text-left text-xs">
				<thead>
					<tr class="border-b border-gray-200/80 dark:border-white/[0.08] bg-gray-50/70 dark:bg-white/[0.02]">
						{#each columns as col (col.key)}
							{@const colLabel = resolveString(col.label, col.key)}
							{@const alignClass =
								col.align === 'right'
									? 'text-right'
									: col.align === 'center'
										? 'text-center'
										: 'text-left'}
							<th
								class={`px-3 py-2 font-semibold text-gray-600 dark:text-gray-300 whitespace-nowrap ${alignClass}`}
							>
								{#if col.sortable !== false}
									<button
										type="button"
										onclick={() => toggleTableSort(col.key)}
										class="inline-flex items-center gap-1 hover:text-gray-900 dark:hover:text-white transition"
									>
										<span>{colLabel}</span>
										{#if tableSortKey === col.key}
											<span class="text-[10px]">{tableSortDir === 'asc' ? '▲' : '▼'}</span>
										{/if}
									</button>
								{:else}
									{colLabel}
								{/if}
							</th>
						{/each}
					</tr>
				</thead>
				<tbody class="divide-y divide-gray-200/70 dark:divide-white/[0.06]">
					{#if filteredRows.length === 0}
						<tr>
							<td
								colspan={Math.max(columns.length, 1)}
								class="px-3 py-5 text-center text-xs text-gray-500 dark:text-gray-400"
							>
								No matching rows
							</td>
						</tr>
					{:else}
						{#each filteredRows as row, rIdx (rIdx)}
							<tr class="hover:bg-gray-50/70 dark:hover:bg-white/[0.02] transition-colors">
								{#each columns as col (col.key)}
									{@const cellVal = row[col.key]}
									{@const alignClass =
										col.align === 'right'
											? 'text-right tabular-nums'
											: col.align === 'center'
												? 'text-center'
												: 'text-left'}
									<td class={`px-3 py-2 whitespace-nowrap text-gray-800 dark:text-gray-200 ${alignClass}`}>
										{#if col.type === 'file' && typeof cellVal === 'string' && cellVal}
											<span class="inline-flex items-center gap-1.5">
												<MaterialFileIcon filename={cellVal} className="size-4" />
												<span>{cellVal}</span>
											</span>
										{:else}
											{cellVal === null || cellVal === undefined ? '—' : String(cellVal)}
										{/if}
									</td>
								{/each}
							</tr>
						{/each}
					{/if}
				</tbody>
			</table>
		</div>
	</div>
{:else if node.component === 'Chart'}
	{@const chartData = normalizeChartProps(node)}
	{@const chartType = resolveString(node.chartType ?? node.type ?? node.variant, 'bar')}
	{@const chartTitle = resolveString(node.title, '')}
	{@const chartHeight = resolveNumber(node.height, 260)}
	{@const showLegend = node.showLegend !== false}
	{@const chartOptions = isPlainObject(node.options) ? (resolveProp(node.options) as Record<string, unknown>) : {}}
	<A2UIChart
		{chartType}
		title={chartTitle}
		labels={chartData.labels}
		datasets={chartData.datasets}
		options={chartOptions}
		height={chartHeight}
		{showLegend}
	/>
{:else if node.component === 'Button'}
	{@const variant = resolveString(node.variant, 'secondary').toLowerCase()}
	{@const btnDisabled = isInteractionDisabled || !buttonValidation.valid || resolveBoolean(node.disabled, false)}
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
{:else if node.component === 'TextField'}
	{@const label = resolveString(node.label, '')}
	{@const placeholder = resolveString(node.placeholder, '')}
	{@const variant = resolveString(node.variant, 'shortText').toLowerCase()}
	{@const currentVal = getBoundInputValue(node, '')}
	{@const strVal = currentVal === null || currentVal === undefined ? '' : String(currentVal)}
	{@const checkRes = evaluateChecks(node['@checks'], currentVal, surface?.dataModel ?? {}, scope, itemIndex)}
	{@const inputId = `a2ui-${surface.surfaceId}-${node.id}-${itemIndex ?? 0}`}
	<div class="flex flex-col gap-1.5">
		{#if label}
			<label for={inputId} class="text-xs font-medium text-gray-700 dark:text-gray-300">
				{label}
			</label>
		{/if}

		{#if variant === 'longtext'}
			<textarea
				id={inputId}
				rows={resolveNumber(node.rows, 3)}
				value={strVal}
				{placeholder}
				disabled={isInteractionDisabled}
				aria-invalid={!checkRes.valid}
				oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLTextAreaElement).value)}
				class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			></textarea>
		{:else if variant === 'obscured'}
			<div class="relative flex items-center">
				<input
					id={inputId}
					type={obscuredVisible ? 'text' : 'password'}
					value={strVal}
					{placeholder}
					disabled={isInteractionDisabled}
					aria-invalid={!checkRes.valid}
					oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).value)}
					class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 pr-14 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
				/>
				<button
					type="button"
					onclick={() => (obscuredVisible = !obscuredVisible)}
					class="absolute right-2 rounded-md px-2 py-0.5 text-[11px] font-medium text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
				>
					{obscuredVisible ? 'Hide' : 'Show'}
				</button>
			</div>
		{:else}
			<input
				id={inputId}
				type={variant === 'number' ? 'number' : 'text'}
				value={strVal}
				{placeholder}
				disabled={isInteractionDisabled}
				aria-invalid={!checkRes.valid}
				oninput={(e) => {
					const raw = (e.currentTarget as HTMLInputElement).value;
					handleInputUpdate(node, variant === 'number' && raw !== '' ? Number(raw) : raw);
				}}
				class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			/>
		{/if}

		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'CheckBox'}
	{@const label = resolveString(node.label, '')}
	{@const checked = Boolean(getBoundInputValue(node, false))}
	{@const checkRes = evaluateChecks(node['@checks'], checked, surface?.dataModel ?? {}, scope, itemIndex)}
	<div class="flex flex-col gap-1">
		<label class="inline-flex items-center gap-2 text-sm text-gray-800 dark:text-gray-200 cursor-pointer select-none">
			<input
				type="checkbox"
				{checked}
				disabled={isInteractionDisabled}
				onchange={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).checked)}
				class="size-4 rounded border-gray-300 text-gray-900 focus:ring-blue-500 dark:border-white/[0.15] dark:bg-white/[0.04]"
			/>
			<span>{label}</span>
		</label>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'ChoicePicker'}
	{@const label = resolveString(node.label, '')}
	{@const variant = resolveString(node.variant, 'checkbox').toLowerCase()}
	{@const options = normalizeChoiceOptions(node)}
	{@const maxSel = resolveNumber(node.maxAllowedSelections, variant === 'dropdown' ? 1 : 0)}
	{@const isSingle =
		maxSel === 1 ||
		resolveString(node.selectionMode, '').toLowerCase() === 'single' ||
		variant === 'dropdown'}
	{@const rawVal = getBoundInputValue(node, isSingle ? '' : [])}
	{@const selectedList = Array.isArray(rawVal)
		? rawVal.map((v) => String(v))
		: rawVal !== null && rawVal !== undefined && rawVal !== ''
			? [String(rawVal)]
			: []}
	{@const filterable = Boolean(node.filterable)}
	{@const visibleOptions = filterable && choiceSearch.trim()
		? options.filter((o) =>
				resolveString(o.label, o.value).toLowerCase().includes(choiceSearch.trim().toLowerCase())
			)
		: options}
	{@const checkRes = evaluateChecks(node['@checks'], rawVal, surface?.dataModel ?? {}, scope, itemIndex)}
	{@const toggleChoice = (val: string) => {
		if (isInteractionDisabled) return;
		if (isSingle) {
			handleInputUpdate(node, Array.isArray(rawVal) ? [val] : val);
			return;
		}
		const exists = selectedList.includes(val);
		let next: string[];
		if (exists) {
			next = selectedList.filter((item) => item !== val);
		} else {
			if (maxSel > 0 && selectedList.length >= maxSel) return;
			next = [...selectedList, val];
		}
		handleInputUpdate(node, next);
	}}
	<div class="flex flex-col gap-2">
		{#if label}
			<div class="text-xs font-medium text-gray-700 dark:text-gray-300">{label}</div>
		{/if}

		{#if filterable && variant !== 'dropdown'}
			<input
				type="search"
				value={choiceSearch}
				oninput={(e) => (choiceSearch = (e.currentTarget as HTMLInputElement).value)}
				placeholder="Filter options..."
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-800 placeholder-gray-400 focus:border-blue-500 focus:outline-none dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
			/>
		{/if}

		{#if variant === 'dropdown'}
			<select
				value={selectedList[0] ?? ''}
				disabled={isInteractionDisabled}
				onchange={(e) => toggleChoice((e.currentTarget as HTMLSelectElement).value)}
				class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-gray-900 dark:text-gray-100 dark:focus:border-blue-400"
			>
				<option value="" disabled={selectedList.length > 0}>Select an option...</option>
				{#each visibleOptions as opt (opt.value)}
					<option value={opt.value}>{resolveString(opt.label, opt.value)}</option>
				{/each}
			</select>
		{:else if variant === 'chips'}
			<div class="flex flex-wrap gap-1.5">
				{#each visibleOptions as opt (opt.value)}
					{@const active = selectedList.includes(opt.value)}
					<button
						type="button"
						disabled={isInteractionDisabled}
						onclick={() => toggleChoice(opt.value)}
						class={`rounded-full border px-3 py-1 text-xs font-medium transition disabled:opacity-50 ${
							active
								? 'border-gray-900 bg-gray-900 text-white dark:border-white dark:bg-white dark:text-gray-950'
								: 'border-gray-200 bg-white text-gray-700 hover:bg-gray-50 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]'
						}`}
					>
						{resolveString(opt.label, opt.value)}
					</button>
				{/each}
			</div>
		{:else}
			<div class="flex flex-col gap-1.5">
				{#each visibleOptions as opt (opt.value)}
					{@const active = selectedList.includes(opt.value)}
					<label
						class="flex items-start gap-2 rounded-lg border border-gray-200/80 dark:border-white/[0.08] bg-white/60 dark:bg-white/[0.02] px-3 py-2 text-xs cursor-pointer hover:bg-gray-50 dark:hover:bg-white/[0.04] transition"
					>
						<input
							type={isSingle ? 'radio' : 'checkbox'}
							checked={active}
							disabled={isInteractionDisabled}
							onchange={() => toggleChoice(opt.value)}
							class="mt-0.5 size-3.5 rounded border-gray-300 text-gray-900 focus:ring-blue-500 dark:border-white/[0.15]"
						/>
						<span class="flex flex-col">
							<span class="font-medium text-gray-800 dark:text-gray-100">
								{resolveString(opt.label, opt.value)}
							</span>
							{#if opt.description}
								<span class="text-gray-500 dark:text-gray-400">
									{resolveString(opt.description, '')}
								</span>
							{/if}
						</span>
					</label>
				{/each}
			</div>
		{/if}

		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'Slider'}
	{@const label = resolveString(node.label, '')}
	{@const min = resolveNumber(node.min ?? node.minValue, 0)}
	{@const max = resolveNumber(node.max ?? node.maxValue, 100)}
	{@const step = resolveNumber(node.step, 1)}
	{@const currentVal = resolveNumber(getBoundInputValue(node, min), min)}
	{@const checkRes = evaluateChecks(node['@checks'], currentVal, surface?.dataModel ?? {}, scope, itemIndex)}
	<div class="flex flex-col gap-1.5">
		<div class="flex items-center justify-between text-xs">
			<span class="font-medium text-gray-700 dark:text-gray-300">{label}</span>
			<span class="font-mono tabular-nums text-gray-600 dark:text-gray-300">{currentVal}</span>
		</div>
		<input
			type="range"
			{min}
			{max}
			{step}
			value={currentVal}
			disabled={isInteractionDisabled}
			oninput={(e) => handleInputUpdate(node, Number((e.currentTarget as HTMLInputElement).value))}
			class="w-full accent-gray-900 dark:accent-white"
		/>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else if node.component === 'DateTimeInput'}
	{@const label = resolveString(node.label, '')}
	{@const enableDate = node.enableDate !== false}
	{@const enableTime = Boolean(node.enableTime)}
	{@const inputType =
		enableDate && enableTime ? 'datetime-local' : enableTime ? 'time' : 'date'}
	{@const currentVal = resolveString(getBoundInputValue(node, ''), '')}
	{@const checkRes = evaluateChecks(node['@checks'], currentVal, surface?.dataModel ?? {}, scope, itemIndex)}
	{@const dtId = `a2ui-dt-${surface.surfaceId}-${node.id}-${itemIndex ?? 0}`}
	<div class="flex flex-col gap-1.5">
		{#if label}
			<label for={dtId} class="text-xs font-medium text-gray-700 dark:text-gray-300">{label}</label>
		{/if}
		<input
			id={dtId}
			type={inputType}
			value={currentVal}
			min={node.min ? resolveString(node.min) : undefined}
			max={node.max ? resolveString(node.max) : undefined}
			disabled={isInteractionDisabled}
			oninput={(e) => handleInputUpdate(node, (e.currentTarget as HTMLInputElement).value)}
			class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
		/>
		{#if !checkRes.valid}
			<div class="text-xs text-rose-600 dark:text-rose-400">{checkRes.errors[0]}</div>
		{/if}
	</div>
{:else}
	<div
		class="rounded-lg border border-dashed border-gray-200 dark:border-white/[0.1] px-3 py-2 text-xs text-gray-500 dark:text-gray-400"
	>
		Unsupported component: {node.component}
	</div>
{/if}
