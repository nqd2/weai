import DOMPurify from 'dompurify';
import { marked } from 'marked';
import { extractBoundPath, resolveDynamicValue } from './parser';
import { isPlainObject } from './pointer';
import type {
	A2UIComponentNode,
	A2UISurfaceState,
	A2UIUserActionEvent,
	A2UIListTemplate,
	A2UITableColumn
} from './types';

const SAFE_URI_RE = /^(?:https?:|mailto:|\/(?![\/\\]))/i;

export interface NodeProps {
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

export function renderSafeMarkdown(text: string): string {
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
			const cleanAttrs = attrs.replace(/\s*target="[^"]*"/gi, '').replace(/\s*rel="[^"]*"/gi, '');
			return `<a ${cleanAttrs} target="_blank" rel="noopener noreferrer" class="text-blue-600 dark:text-blue-400 underline underline-offset-2 hover:opacity-80">`;
		});
	} catch {
		return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
	}
}

export function mapAlignClass(align: unknown, axis: 'row' | 'col'): string {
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

export function mapJustifyClass(justify: unknown): string {
	const v = String(justify || '').toLowerCase();
	if (v === 'center') return 'justify-center';
	if (v === 'end' || v === 'right') return 'justify-end';
	if (v === 'spacebetween' || v === 'space-between' || v === 'between') return 'justify-between';
	if (v === 'spacearound' || v === 'space-around' || v === 'around') return 'justify-around';
	if (v === 'spaceevenly' || v === 'space-evenly' || v === 'evenly') return 'justify-evenly';
	return 'justify-start';
}

export function isListTemplate(children: unknown): children is A2UIListTemplate {
	return (
		isPlainObject(children) &&
		typeof children.componentId === 'string' &&
		typeof children.path === 'string'
	);
}

export function getBoundInputPath(comp: A2UIComponentNode): string | null {
	return extractBoundPath(comp.value) ?? extractBoundPath(comp.text);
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
	users:
		'M15 19.128a9.38 9.38 0 002.625.372 9.337 9.337 0 004.121-.952 4.125 4.125 0 00-7.533-2.493M15 19.128v-.003c0-1.113-.285-2.16-.786-3.07M15 19.128v.106A12.318 12.318 0 018.624 21c-2.331 0-4.512-.645-6.374-1.766l-.001-.109a6.375 6.375 0 0111.964-3.07M12 6.375a3.375 3.375 0 11-6.75 0 3.375 3.375 0 016.75 0zm8.25 2.25a2.625 2.625 0 11-5.25 0 2.625 2.625 0 015.25 0z',
	star: 'M11.48 3.499a.562.562 0 011.04 0l2.125 5.111a.563.563 0 00.475.345l5.518.442c.499.04.701.663.321.988l-4.204 3.602a.563.563 0 00-.182.557l1.285 5.385a.562.562 0 01-.84.61l-4.725-2.885a.563.563 0 00-.586 0L6.982 20.54a.562.562 0 01-.84-.61l1.285-5.386a.562.562 0 00-.182-.557l-4.204-3.602a.563.563 0 01.321-.988l5.518-.442a.563.563 0 00.475-.345L11.48 3.5z',
	heart:
		'M21 8.25c0-2.485-2.099-4.5-4.688-4.5-1.935 0-3.597 1.126-4.312 2.733-.715-1.607-2.377-2.733-4.313-2.733C5.1 3.75 3 5.765 3 8.25c0 7.22 9 12 9 12s9-4.78 9-12z',
	settings:
		'M9.594 3.94c.09-.542.56-.94 1.11-.94h2.593c.55 0 1.02.398 1.11.94l.213 1.281c.063.374.313.686.645.87.074.04.147.083.22.127.324.196.72.257 1.075.124l1.217-.456a1.125 1.125 0 011.37.49l1.296 2.247a1.125 1.125 0 01-.26 1.431l-1.003.827c-.293.24-.438.613-.431.992a6.759 6.759 0 010 .255c-.007.378.138.75.43.99l1.005.828c.424.35.534.954.26 1.43l-1.298 2.247a1.125 1.125 0 01-1.369.491l-1.217-.456c-.355-.133-.75-.072-1.076.124a6.57 6.57 0 01-.22.128c-.331.183-.581.495-.644.869l-.213 1.28c-.09.543-.56.941-1.11.941h-2.594c-.55 0-1.02-.398-1.11-.94l-.213-1.281c-.062-.374-.312-.686-.644-.87a6.52 6.52 0 01-.22-.127c-.325-.196-.72-.257-1.076-.124l-1.217.456a1.125 1.125 0 01-1.369-.49l-1.297-2.247a1.125 1.125 0 01.26-1.431l1.004-.827c.292-.24.437-.613.43-.992a6.932 6.932 0 010-.255c.007-.378-.138-.75-.43-.99l-1.004-.828a1.125 1.125 0 01-.26-1.43l1.297-2.247a1.125 1.125 0 011.37-.491l1.216.456c.356.133.751.072 1.076-.124.072-.044.146-.087.22-.128.332-.183.582-.495.644-.869l.214-1.281z M15 12a3 3 0 11-6 0 3 3 0 016 0z',
	download:
		'M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M16.5 12L12 16.5m0 0L7.5 12m4.5 4.5V3',
	upload:
		'M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5',
	'external-link':
		'M13.5 6H5.25A2.25 2.25 0 003 8.25v10.5A2.25 2.25 0 005.25 21h10.5A2.25 2.25 0 0018 18.75V10.5m-10.5 6L21 3m0 0h-5.25M21 3v5.25',
	link: 'M13.19 8.688a4.5 4.5 0 011.242 7.244l-4.5 4.5a4.5 4.5 0 01-6.364-6.364l1.757-1.757m13.35-.622l1.757-1.757a4.5 4.5 0 00-6.364-6.364l-4.5 4.5a4.5 4.5 0 001.242 7.244',
	'arrow-up': 'M4.5 10.5L12 3m0 0l7.5 7.5M12 3v18',
	'arrow-down': 'M19.5 13.5L12 21m0 0l-7.5-7.5M12 21V3',
	'arrow-right': 'M13.5 4.5L21 12m0 0l-7.5 7.5M21 12H3',
	'chevron-right': 'M8.25 4.5l7.5 7.5-7.5 7.5',
	sparkles:
		'M9.813 15.904L9 18.75l-.813-2.846a4.5 4.5 0 00-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 003.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 003.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 00-3.09 3.09z',
	chart:
		'M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z',
	folder:
		'M2.25 12.75V12A2.25 2.25 0 014.5 9.75h15A2.25 2.25 0 0121.75 12v.75m-8.69-6.44l-2.12-2.12a1.5 1.5 0 00-1.061-.44H4.5A2.25 2.25 0 002.25 6v12a2.25 2.25 0 002.25 2.25h15A2.25 2.25 0 0021.75 18V9a2.25 2.25 0 00-2.25-2.25h-5.379a1.5 1.5 0 01-1.06-.44z',
	file: 'M19.5 14.25v-2.625a3.375 3.375 0 00-3.375-3.375h-1.5A1.125 1.125 0 0113.5 7.125v-1.5a3.375 3.375 0 00-3.375-3.375H8.25m2.25 0H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 00-9-9z',
	code: 'M17.25 6.75L22.5 12l-5.25 5.25m-10.5 0L1.5 12l5.25-5.25m7.5-3l-4.5 16.5',
	database:
		'M20.25 6.375c0 2.278-3.694 4.125-8.25 4.125S3.75 8.653 3.75 6.375m16.5 0c0-2.278-3.694-4.125-8.25-4.125S3.75 4.097 3.75 6.375m16.5 0v11.25c0 2.278-3.694 4.125-8.25 4.125s-8.25-1.847-8.25-4.125V6.375',
	shield:
		'M9 12.75L11.25 15 15 9.75m-3-7.036A11.959 11.959 0 013.598 6 11.99 11.99 0 003 9.749c0 5.592 3.824 10.29 9 11.623 5.176-1.332 9-6.03 9-11.622 0-1.31-.21-2.571-.598-3.751h-.152c-3.196 0-6.1-1.248-8.25-3.285z',
	lock: 'M16.5 10.5V6.75a4.5 4.5 0 10-9 0v3.75m-.75 11.25h10.5a2.25 2.25 0 002.25-2.25v-6.75a2.25 2.25 0 00-2.25-2.25H6.75a2.25 2.25 0 00-2.25 2.25v6.75a2.25 2.25 0 002.25 2.25z',
	bell: 'M14.857 17.082a23.848 23.848 0 005.454-1.31A8.967 8.967 0 0118 9.75v-.7V9A6 6 0 006 9v.75a8.967 8.967 0 01-2.312 6.022c1.733.64 3.56 1.085 5.455 1.31m5.714 0a24.255 24.255 0 01-5.714 0m5.714 0a3 3 0 11-5.714 0',
	globe:
		'M12 21a9.004 9.004 0 008.716-6.747M12 21a9.004 9.004 0 01-8.716-6.747M12 21c2.485 0 4.5-4.03 4.5-9S14.485 3 12 3m0 18c-2.485 0-4.5-4.03-4.5-9S9.515 3 12 3m0 0a8.997 8.997 0 017.843 4.582M12 3a8.997 8.997 0 00-7.843 4.582',
	home: 'M2.25 12l8.954-8.955c.44-.439 1.152-.439 1.591 0L21.75 12M4.5 9.75v10.125c0 .621.504 1.125 1.125 1.125H9.75v-4.875c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125V21h4.125c.621 0 1.125-.504 1.125-1.125V9.75',
	edit: 'M16.862 4.487l1.687-1.688a1.875 1.875 0 112.652 2.652L10.582 16.07a4.5 4.5 0 01-1.897 1.13L6 18l.8-2.685a4.5 4.5 0 011.13-1.897l8.932-8.931z',
	trash:
		'M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0',
	refresh:
		'M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182m0-4.991v4.99',
	send: 'M6 12L3.269 3.126A59.768 59.768 0 0121.485 12 59.77 59.77 0 013.27 20.876L5.999 12zm0 0h7.5',
	play: 'M5.25 5.653c0-.856.917-1.398 1.667-.986l11.54 6.348a1.125 1.125 0 010 1.971l-11.54 6.347a1.125 1.125 0 01-1.667-.985V5.653z',
	pause: 'M15.75 5.25v13.5m-7.5-13.5v13.5'
};

export function resolveIconPath(name: string): string {
	const normalized = name.toLowerCase().trim().replace(/_/g, '-');
	return ICON_PATHS[normalized] ?? ICON_PATHS.sparkles;
}

export function normalizeTableColumns(
	rawCols: unknown,
	rows: Record<string, unknown>[]
): A2UITableColumn[] {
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

export function createValueResolver(
	getContext: () => { surface: A2UISurfaceState; scope?: string; itemIndex?: number }
) {
	function resolveProp(raw: unknown): unknown {
		const { surface, scope, itemIndex } = getContext();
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
	return { resolveProp, resolveString, resolveNumber, resolveBoolean };
}
