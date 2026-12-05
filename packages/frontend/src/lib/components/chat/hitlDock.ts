export type HITLArgSummaryRow = {
	label: string;
	value: string;
	filename?: string;
	code?: boolean;
};

export type HITLWorkspaceBatchPreview = {
	cli?: string;
	command?: string;
	risk_level?: string;
	destructive?: boolean;
	warning?: string;
	file?: string;
	operation_count?: number;
	ranges?: string[];
	raw_preview?: string;
	read_error?: string;
	[key: string]: any;
};

export type HITLToolApprovalItem = {
	id: string;
	kind: 'tool_approval';
	source: 'saved' | 'socket';
	callId: string;
	messageId?: string;
	toolName: string;
	displayName: string;
	rawArguments: unknown;
	argSummaryRows: HITLArgSummaryRow[];
	workspaceBatchPreview?: HITLWorkspaceBatchPreview | null;
	allowChatWideApproval: boolean;
	/** Zero-based index in the active approval queue (0 displays as "1 of N"). */
	queueIndex: number;
	queueTotal: number;
	resolving?: boolean;
	onAllowOnce: () => void | Promise<void>;
	onAllowAlwaysInChat?: () => void | Promise<void>;
	onDeny: (reason?: string) => void | Promise<void>;
};

export type HITLConfirmationPromptItem = {
	id: string;
	kind: 'confirmation';
	title: string;
	message: string;
	confirmLabel?: string;
	cancelLabel?: string;
	/** Zero-based index in the active queue (0 displays as "1 of N"). */
	queueIndex: number;
	queueTotal: number;
	resolving?: boolean;
	onConfirm: () => void | Promise<void>;
	onCancel: () => void | Promise<void>;
};

export type HITLInputPromptItem = {
	id: string;
	kind: 'input';
	title: string;
	message: string;
	placeholder?: string;
	value?: string;
	inputType?: string;
	options?: Array<{ label: string; value: string }>;
	confirmLabel?: string;
	cancelLabel?: string;
	/** Zero-based index in the active queue (0 displays as "1 of N"). */
	queueIndex: number;
	queueTotal: number;
	resolving?: boolean;
	onConfirm: (value: string) => void | Promise<void>;
	onCancel: () => void | Promise<void>;
};

export type HITLConfirmationItem =
	| HITLToolApprovalItem
	| HITLConfirmationPromptItem
	| HITLInputPromptItem;

export type DockKeyContext = {
	optionCount: number;
	selectedIndex: number;
	modalOpen: boolean;
	isComposing: boolean;
	hasModifier: boolean;
	inTextInput: boolean;
	inDock: boolean;
};

export type DockKeyAction =
	| { type: 'move'; index: number }
	| { type: 'select'; index: number }
	| { type: 'cancel' }
	| null;

const FILE_KEY_PATTERN =
	/(?:^|_)(?:file|filename|filepath|file_path|path|target|source|src|dest|destination|output|input|attachment|document|workbook|spreadsheet|script|batch_file|patch_file)(?:$|_)/i;

const CODE_KEY_PATTERN =
	/(?:^|_)(?:command|cmd|code|script|shell|sql|expression|patch|diff|snippet|formula)(?:$|_)/i;

const CODE_TOOLS = new Set([
	'run_workspace_command',
	'run_document_code',
	'run_skill_script'
]);

const PRIORITY_KEYS = [
	'command',
	'cmd',
	'path',
	'file_path',
	'filepath',
	'filename',
	'file',
	'target_path',
	'target',
	'destination',
	'source',
	'url',
	'spreadsheet_id',
	'document_id',
	'presentation_id',
	'folder_id',
	'range',
	'sheet',
	'to',
	'recipient',
	'subject',
	'title',
	'query',
	'language',
	'skill',
	'script',
	'args',
	'code',
	'content',
	'body',
	'message'
];

const MAX_SUMMARY_ROWS = 8;
const MAX_TEXT_LENGTH = 160;
const MAX_CODE_LENGTH = 280;
const MAX_CODE_LINES = 6;

const truncateText = (text: string, maxLen: number): string => {
	const normalized = text.replace(/\s+/g, ' ').trim();
	if (normalized.length <= maxLen) return normalized;
	return `${normalized.slice(0, maxLen - 1).trimEnd()}…`;
};

const truncateCode = (text: string): string => {
	const trimmed = text.trim();
	const lines = trimmed.split(/\r?\n/);
	let clipped = lines.length > MAX_CODE_LINES ? `${lines.slice(0, MAX_CODE_LINES).join('\n')}\n…` : trimmed;
	if (clipped.length > MAX_CODE_LENGTH) {
		clipped = `${clipped.slice(0, MAX_CODE_LENGTH - 1).trimEnd()}…`;
	}
	return clipped;
};

const formatArgLabel = (key: string): string => {
	const parts = key
		.replace(/([a-z0-9])([A-Z])/g, '$1 $2')
		.split(/[_\-.\s]+/)
		.filter(Boolean);
	if (parts.length === 0) return 'Input';
	return parts.map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(' ');
};

const extractFilename = (key: string, value: string): string | undefined => {
	const trimmed = value.trim();
	if (!trimmed || trimmed.length > 260 || /\r|\n/.test(trimmed)) return undefined;
	if (/^[a-z]+:\/\//i.test(trimmed)) return undefined;

	const normalized = trimmed.replace(/\\/g, '/');
	const segments = normalized.split('/').filter(Boolean);
	const base = segments[segments.length - 1] ?? '';
	const hasExtension = /^[^/\s]+\.[a-z0-9]{1,8}$/i.test(base) && !base.startsWith('.');

	if (hasExtension) {
		return base;
	}
	if (FILE_KEY_PATTERN.test(key) && base && base.includes('.')) {
		return base;
	}
	return undefined;
};

const unwrapRawArguments = (rawArgs: unknown): unknown => {
	let current = rawArgs;
	for (let depth = 0; depth < 3 && typeof current === 'string'; depth += 1) {
		const trimmed = current.trim();
		if (!trimmed) return null;
		if (
			!(
				(trimmed.startsWith('{') && trimmed.endsWith('}')) ||
				(trimmed.startsWith('[') && trimmed.endsWith(']')) ||
				(trimmed.startsWith('"') && trimmed.endsWith('"'))
			)
		) {
			return current;
		}
		try {
			current = JSON.parse(trimmed);
		} catch {
			return current;
		}
	}
	return current;
};

const summarizeObjectInline = (obj: Record<string, unknown>): string => {
	const entries = Object.entries(obj).filter(([, v]) => v !== undefined && v !== null && v !== '');
	if (entries.length === 0) return 'Empty';

	const primitivePairs: string[] = [];
	for (const [k, v] of entries.slice(0, 3)) {
		if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
			primitivePairs.push(`${formatArgLabel(k)}: ${truncateText(String(v), 48)}`);
		}
	}

	if (primitivePairs.length === entries.length && primitivePairs.length <= 2) {
		return truncateText(primitivePairs.join(', '), MAX_TEXT_LENGTH);
	}

	const keyPreview = entries
		.slice(0, 4)
		.map(([k]) => k)
		.join(', ');
	const suffix = entries.length > 4 ? ', …' : '';
	return `${entries.length} ${entries.length === 1 ? 'field' : 'fields'} (${keyPreview}${suffix})`;
};

const summarizeArrayValue = (key: string, items: unknown[], isCliArgs: boolean): string => {
	if (items.length === 0) return 'Empty list';

	const allPrimitives = items.every(
		(entry) => typeof entry === 'string' || typeof entry === 'number' || typeof entry === 'boolean'
	);
	if (allPrimitives) {
		const strings = items.map((entry) => String(entry));
		if (isCliArgs) {
			return truncateCode(strings.join(' '));
		}
		if (strings.length <= 5) {
			return truncateText(strings.join(', '), MAX_TEXT_LENGTH);
		}
		const preview = strings.slice(0, 4).join(', ');
		return truncateText(`${preview} (+${strings.length - 4} more)`, MAX_TEXT_LENGTH);
	}

	const labels: string[] = [];
	for (const entry of items.slice(0, 3)) {
		if (typeof entry === 'object' && entry !== null && !Array.isArray(entry)) {
			const record = entry as Record<string, unknown>;
			const hint =
				record.range ??
				record.path ??
				record.file ??
				record.name ??
				record.title ??
				record.op ??
				record.id;
			if (typeof hint === 'string' || typeof hint === 'number') {
				labels.push(String(hint));
			}
		}
	}
	const countLabel = `${items.length} ${items.length === 1 ? 'item' : 'items'}`;
	if (labels.length > 0) {
		const extra = items.length > labels.length ? ', …' : '';
		return truncateText(`${countLabel} (${labels.join(', ')}${extra})`, MAX_TEXT_LENGTH);
	}
	return countLabel;
};

/**
 * Format a raw tool name into a concise human-readable label (stripping common
 * technical prefixes and converting snake_case / kebab-case / camelCase to Title Case).
 */
export const formatHitlToolName = (name: string): string => {
	const raw = (name ?? '').trim();
	if (!raw) return 'Tool';

	let cleaned = raw;
	const stripped = cleaned
		.replace(/^mcp__[^_]+__/i, '')
		.replace(/^(?:mcp|gworkspace|builtin|tool)[_:-]+/i, '')
		.replace(/^[a-z0-9_-]+:/i, '');
	if (stripped.trim()) {
		cleaned = stripped.trim();
	}

	const parts = cleaned
		.replace(/([a-z0-9])([A-Z])/g, '$1 $2')
		.split(/[_\-./:\s]+/)
		.filter(Boolean);

	if (parts.length === 0) return 'Tool';
	return parts.map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(' ');
};

/**
 * Determine whether a tool call is a mandatory-confirmation Workspace / MCP mutation
 * where chat-wide auto-approval ("Always allow in this chat") must be disabled.
 */
export const isMandatoryConfirmToolCall = (
	toolCall?: {
		name?: string;
		workspace_batch_preview?: unknown;
		workspace_target?: unknown;
		workspace_proposal?: unknown;
		requires_approval?: boolean;
	} | null
): boolean => {
	if (!toolCall) return false;
	if (toolCall.requires_approval === true) return true;
	if (
		toolCall.workspace_batch_preview != null ||
		toolCall.workspace_target != null ||
		toolCall.workspace_proposal != null
	) {
		return true;
	}
	const name = (toolCall.name ?? '').trim().toLowerCase();
	if (!name) return false;
	return (
		name.startsWith('gworkspace_') ||
		name.startsWith('mcp_') ||
		name.endsWith('_mutate')
	);
};

/**
 * Convert raw tool arguments into clean, human-readable summary rows without
 * dumping raw JSON blobs into the confirmation dock.
 */
export const summarizeToolArguments = (
	toolName: string,
	rawArgs: unknown
): HITLArgSummaryRow[] => {
	const parsed = unwrapRawArguments(rawArgs);
	if (parsed === null || parsed === undefined) return [];

	const normalizedTool = (toolName ?? '').trim().toLowerCase();

	if (typeof parsed === 'string') {
		const trimmed = parsed.trim();
		if (!trimmed) return [];
		const isCode = CODE_TOOLS.has(normalizedTool);
		const filename = !isCode ? extractFilename('path', trimmed) : undefined;
		return [
			{
				label: isCode ? 'Command' : 'Input',
				value: isCode ? truncateCode(trimmed) : truncateText(trimmed, MAX_TEXT_LENGTH),
				...(filename ? { filename } : {}),
				...(isCode ? { code: true } : {})
			}
		];
	}

	if (typeof parsed === 'number' || typeof parsed === 'boolean') {
		return [{ label: 'Input', value: String(parsed) }];
	}

	if (Array.isArray(parsed)) {
		if (parsed.length === 0) return [];
		return [{ label: 'Arguments', value: summarizeArrayValue('args', parsed, false) }];
	}

	if (typeof parsed !== 'object') {
		return [];
	}

	const record = parsed as Record<string, unknown>;
	const allKeys = Object.keys(record).filter((key) => {
		const val = record[key];
		if (val === undefined || val === null) return false;
		if (typeof val === 'string' && val.trim() === '') return false;
		return true;
	});

	if (allKeys.length === 0) return [];

	const priorityIndex = (key: string): number => {
		const idx = PRIORITY_KEYS.indexOf(key.toLowerCase());
		return idx === -1 ? PRIORITY_KEYS.length : idx;
	};

	const orderedKeys = [...allKeys].sort((a, b) => {
		const diff = priorityIndex(a) - priorityIndex(b);
		return diff !== 0 ? diff : allKeys.indexOf(a) - allKeys.indexOf(b);
	});

	const hasCommandSibling =
		typeof record.command === 'string' ||
		typeof record.cmd === 'string' ||
		CODE_TOOLS.has(normalizedTool) ||
		normalizedTool.endsWith('_mutate');

	const rows: HITLArgSummaryRow[] = [];
	const visibleKeys = orderedKeys.slice(0, MAX_SUMMARY_ROWS);

	for (const key of visibleKeys) {
		const rawVal = record[key];
		const lowerKey = key.toLowerCase();
		const isCliArgs = lowerKey === 'args' && Array.isArray(rawVal) && hasCommandSibling;
		const isCodeField =
			CODE_KEY_PATTERN.test(lowerKey) ||
			isCliArgs ||
			(lowerKey === 'query' && normalizedTool.includes('sql'));

		if (typeof rawVal === 'string') {
			const filename = !isCodeField ? extractFilename(key, rawVal) : undefined;
			rows.push({
				label: formatArgLabel(key),
				value: isCodeField ? truncateCode(rawVal) : truncateText(rawVal, MAX_TEXT_LENGTH),
				...(filename ? { filename } : {}),
				...(isCodeField ? { code: true } : {})
			});
		} else if (typeof rawVal === 'number' || typeof rawVal === 'boolean') {
			rows.push({
				label: formatArgLabel(key),
				value: String(rawVal)
			});
		} else if (Array.isArray(rawVal)) {
			rows.push({
				label: formatArgLabel(key),
				value: summarizeArrayValue(key, rawVal, isCliArgs),
				...(isCliArgs ? { code: true } : {})
			});
		} else if (typeof rawVal === 'object' && rawVal !== null) {
			rows.push({
				label: formatArgLabel(key),
				value: summarizeObjectInline(rawVal as Record<string, unknown>)
			});
		}
	}

	if (orderedKeys.length > MAX_SUMMARY_ROWS) {
		const remaining = orderedKeys.length - MAX_SUMMARY_ROWS;
		rows.push({
			label: 'More fields',
			value: `+${remaining} more (open details to inspect)`
		});
	}

	return rows;
};

/**
 * Format raw tool arguments for display inside the expandable `<details>` disclosure.
 */
export const formatRawToolArguments = (rawArgs: unknown): string => {
	const parsed = unwrapRawArguments(rawArgs);
	if (parsed === null || parsed === undefined) return '';
	if (typeof parsed === 'string') return parsed.trim();
	try {
		return JSON.stringify(parsed, null, 2);
	} catch {
		return String(parsed);
	}
};

/**
 * Resolve keyboard actions for the HITL confirmation dock with collision protection
 * against modals, IME composition, modifier shortcuts, and external text inputs.
 */
export const resolveDockKeyAction = (key: string, ctx: DockKeyContext): DockKeyAction => {
	if (ctx.modalOpen || ctx.isComposing || ctx.hasModifier) {
		return null;
	}

	if (!ctx.inDock && ctx.inTextInput) {
		return null;
	}

	if (key === 'Escape') {
		return { type: 'cancel' };
	}

	// While typing inside an input element owned by the dock (e.g. deny reason or
	// freeform prompt input), allow normal text entry and input-local Enter submit
	// without hijacking digits, arrows, or global Enter.
	if (ctx.inTextInput) {
		return null;
	}

	const count = Math.max(0, Math.floor(ctx.optionCount));
	if (count === 0) {
		return null;
	}

	const current =
		Number.isFinite(ctx.selectedIndex) && ctx.selectedIndex >= 0
			? Math.min(count - 1, Math.floor(ctx.selectedIndex))
			: 0;

	if (key === 'ArrowDown') {
		return { type: 'move', index: (current + 1) % count };
	}

	if (key === 'ArrowUp') {
		return { type: 'move', index: (current - 1 + count) % count };
	}

	if (key === 'Enter') {
		return { type: 'select', index: current };
	}

	if (/^[1-9]$/.test(key)) {
		const idx = Number(key) - 1;
		if (idx < count) {
			return { type: 'select', index: idx };
		}
	}

	return null;
};
