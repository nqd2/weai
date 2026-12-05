import {
	A2UI_PROTOCOL_VERSION,
	WEAI_CATALOG_ID,
	type A2UICheckRule,
	type A2UIComponentNode,
	type A2UIMessage,
	type A2UISurfaceState,
	type A2UIUserActionEvent
} from './types';
import {
	deleteAtPointer,
	getAtPointer,
	isPlainObject,
	isSafePointerPath,
	sanitizeDataValue,
	setAtPointer
} from './pointer';

export const FORBIDDEN_A2UI_ACTIONS: ReadonlySet<string> = new Set([
	'commit_preview',
	'commit_document',
	'rollback_document',
	'prepare_rollback_preview',
	'approve_preview',
	'reject_preview',
	'revision.commit',
	'revision.rollback',
	'revision.approve'
]);

const COMPONENT_ALIASES: Record<string, string> = {
	Stat: 'Metric',
	TextArea: 'TextField',
	Select: 'ChoicePicker',
	MultipleChoice: 'ChoicePicker'
};

const WEAI_EXTENSION_COMPONENTS: ReadonlySet<string> = new Set([
	'Metric',
	'Table',
	'Chart',
	'Badge'
]);

const ALLOWED_COMPONENTS: ReadonlySet<string> = new Set([
	'Column',
	'Row',
	'List',
	'Card',
	'Tabs',
	'Modal',
	'Divider',
	'Text',
	'Image',
	'Icon',
	'Video',
	'AudioPlayer',
	'Button',
	'TextField',
	'CheckBox',
	'ChoicePicker',
	'Slider',
	'DateTimeInput',
	...WEAI_EXTENSION_COMPONENTS
]);

const SAFE_URL_SCHEMES: ReadonlySet<string> = new Set(['https:', 'http:', 'mailto:']);
const CONTROL_CHARS_RE = /[\u0000-\u001F\u007F]/;
const SCHEME_PREFIX_RE = /^([a-zA-Z][a-zA-Z0-9+.-]*:)/;

const MAX_REGEX_LENGTH = 256;
// Detects classic ReDoS nested quantifiers like (a+)+, (a*)*, (a+)*, ([a-z]+)?, a++, a+*
const NESTED_QUANTIFIER_RE =
	/(\([^)]*(?:[+*]|\{\d+,\d*\})[^)]*\)\s*(?:[+*?]|\{\d+,\d*\}))|([+*]\s*[+*])|(\{\d+,\d*\}\s*[+*?])/;

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const FORMAT_INTERP_RE = /\$\{([^}]+)\}/g;

export function isForbiddenA2UIAction(name: string): boolean {
	if (typeof name !== 'string') {
		return false;
	}
	return FORBIDDEN_A2UI_ACTIONS.has(name.trim().toLowerCase());
}

/**
 * Allow ONLY https:, http:, mailto:, and safe single-slash relative paths (e.g. /api/v1/files/...).
 * Block javascript:, vbscript:, file:, data:, protocol-relative //, and control-character obfuscation.
 */
export function sanitizeA2UIUrl(url: unknown): string | null {
	if (typeof url !== 'string') {
		return null;
	}
	const trimmed = url.trim();
	if (!trimmed || CONTROL_CHARS_RE.test(url)) {
		return null;
	}
	if (trimmed.startsWith('/')) {
		if (trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
			return null;
		}
		return trimmed;
	}
	const match = SCHEME_PREFIX_RE.exec(trimmed);
	if (!match) {
		return null;
	}
	const scheme = match[1].toLowerCase();
	if (!SAFE_URL_SCHEMES.has(scheme)) {
		return null;
	}
	try {
		const parsed = new URL(trimmed);
		if (!SAFE_URL_SCHEMES.has(parsed.protocol.toLowerCase())) {
			return null;
		}
		return trimmed;
	} catch {
		return null;
	}
}

export function isSafeRegexPattern(pattern: unknown): pattern is string {
	if (typeof pattern !== 'string' || pattern.length === 0 || pattern.length > MAX_REGEX_LENGTH) {
		return false;
	}
	if (NESTED_QUANTIFIER_RE.test(pattern)) {
		return false;
	}
	try {
		// eslint-disable-next-line no-new
		new RegExp(pattern);
		return true;
	} catch {
		return false;
	}
}

function decodeV08Contents(contents: unknown[]): Record<string, unknown> {
	const result: Record<string, unknown> = {};
	for (const entry of contents) {
		if (!isPlainObject(entry)) {
			continue;
		}
		const key = typeof entry.key === 'string' ? entry.key : '';
		if (!key) {
			continue;
		}
		if ('valueString' in entry) {
			result[key] = entry.valueString;
		} else if ('valueNumber' in entry) {
			result[key] = entry.valueNumber;
		} else if ('valueBoolean' in entry) {
			result[key] = entry.valueBoolean;
		} else if ('valueMap' in entry && Array.isArray(entry.valueMap)) {
			result[key] = decodeV08Contents(entry.valueMap);
		} else if ('value' in entry) {
			result[key] = entry.value;
		}
	}
	return sanitizeDataValue(result);
}

function normalizeDynamicValue(value: unknown, errors: string[], context: string): unknown {
	if (Array.isArray(value)) {
		return value.map((item, idx) => normalizeDynamicValue(item, errors, `${context}[${idx}]`));
	}
	if (!isPlainObject(value)) {
		return value;
	}

	if ('@path' in value && typeof value['@path'] === 'string') {
		if (!isSafePointerPath(value['@path'])) {
			errors.push(`${context}: forbidden JSON pointer path "${value['@path']}"`);
		}
		return { '@path': value['@path'] };
	}

	if ('path' in value && typeof value.path === 'string' && Object.keys(value).length <= 3) {
		if (!isSafePointerPath(value.path)) {
			errors.push(`${context}: forbidden JSON pointer path "${value.path}"`);
		}
		return { '@path': value.path };
	}

	if ('@call' in value && typeof value['@call'] === 'string') {
		const out: Record<string, unknown> = { ...value };
		if (isPlainObject(out.args)) {
			const normArgs: Record<string, unknown> = {};
			for (const [k, v] of Object.entries(out.args)) {
				normArgs[k] = normalizeDynamicValue(v, errors, `${context}.args.${k}`);
			}
			out.args = normArgs;
		}
		return out;
	}

	if ('call' in value && typeof value.call === 'string') {
		const out: Record<string, unknown> = {};
		for (const [k, v] of Object.entries(value)) {
			if (k === 'call') continue;
			out[k] = v;
		}
		out['@call'] = value.call;
		if (isPlainObject(out.args)) {
			const normArgs: Record<string, unknown> = {};
			for (const [k, v] of Object.entries(out.args)) {
				normArgs[k] = normalizeDynamicValue(v, errors, `${context}.args.${k}`);
			}
			out.args = normArgs;
		}
		return out;
	}

	for (const litKey of ['literalString', 'literalNumber', 'literalBoolean', 'literalArray'] as const) {
		if (litKey in value) {
			return value[litKey];
		}
	}

	const out: Record<string, unknown> = {};
	for (const [k, v] of Object.entries(value)) {
		out[k] = normalizeDynamicValue(v, errors, `${context}.${k}`);
	}
	return out;
}

function normalizeChecksList(rawChecks: unknown, errors: string[], context: string): A2UICheckRule[] {
	if (!Array.isArray(rawChecks)) {
		errors.push(`${context}: checks must be an array`);
		return [];
	}
	const out: A2UICheckRule[] = [];
	for (let i = 0; i < rawChecks.length; i++) {
		const item = rawChecks[i];
		if (!isPlainObject(item)) {
			errors.push(`${context}[${i}]: check rule must be an object`);
			continue;
		}
		const condition = normalizeDynamicValue(
			item.condition,
			errors,
			`${context}[${i}].condition`
		) as A2UICheckRule['condition'];
		const message = typeof item.message === 'string' ? item.message : 'Invalid value';
		out.push({ condition, message });
	}
	return out;
}

function normalizeActionSpec(rawAction: unknown, errors: string[], compId: string): Record<string, unknown> | undefined {
	if (!isPlainObject(rawAction)) {
		return undefined;
	}
	if (isPlainObject(rawAction.event)) {
		const ev: Record<string, unknown> = { ...rawAction.event };
		const name = typeof ev.name === 'string' ? ev.name.trim() : '';
		if (isForbiddenA2UIAction(name)) {
			errors.push(`${compId}.action.event.name "${name}" is forbidden`);
		}
		if (isPlainObject(ev.context)) {
			ev.context = normalizeDynamicValue(ev.context, errors, `${compId}.action.event.context`);
		}
		return { event: ev };
	}
	if (typeof rawAction.name === 'string') {
		const name = rawAction.name.trim();
		if (isForbiddenA2UIAction(name)) {
			errors.push(`${compId}.action.name "${name}" is forbidden`);
		}
		const ev: Record<string, unknown> = { name };
		if (isPlainObject(rawAction.context)) {
			ev.context = normalizeDynamicValue(rawAction.context, errors, `${compId}.action.context`);
		}
		return { event: ev };
	}
	if (isPlainObject(rawAction.functionCall)) {
		const fc: Record<string, unknown> = { ...rawAction.functionCall };
		const callName = typeof fc.call === 'string' ? fc.call.trim() : '';
		if (isForbiddenA2UIAction(callName)) {
			errors.push(`${compId}.action.functionCall.call "${callName}" is forbidden`);
		}
		if (isPlainObject(fc.args)) {
			fc.args = normalizeDynamicValue(fc.args, errors, `${compId}.action.functionCall.args`);
		}
		return { functionCall: fc };
	}
	return { ...rawAction };
}

class ComponentNormalizer {
	readonly flat: A2UIComponentNode[] = [];
	private readonly seenIds = new Set<string>();
	private counter = 0;

	constructor(private readonly errors: string[]) {}

	private nextId(prefix: string): string {
		while (true) {
			this.counter += 1;
			const candidate = `${prefix}_${this.counter}`;
			if (!this.seenIds.has(candidate)) {
				return candidate;
			}
		}
	}

	add(rawComp: unknown, suggestedId?: string): string | null {
		if (!isPlainObject(rawComp)) {
			this.errors.push('Component entry must be an object');
			return null;
		}
		const comp: Record<string, unknown> = { ...rawComp };
		const rawId = typeof comp.id === 'string' && comp.id.trim() ? comp.id.trim() : suggestedId || this.nextId('node');

		let rawType: unknown = comp.component;
		if (
			(rawType === undefined || rawType === null || rawType === '') &&
			typeof comp.type === 'string' &&
			comp.type.trim()
		) {
			const candidateType = comp.type.trim();
			const mapped = COMPONENT_ALIASES[candidateType] ?? candidateType;
			if (ALLOWED_COMPONENTS.has(mapped)) {
				rawType = candidateType;
				delete comp.type;
			}
		}
		// v0.8 wrapped format: { id: "x", component: { Text: { text: "hi" } } }
		if (isPlainObject(rawType)) {
			const keys = Object.keys(rawType);
			if (keys.length === 1) {
				const typeName = keys[0];
				const inner = rawType[typeName];
				delete comp.component;
				if (isPlainObject(inner)) {
					Object.assign(comp, inner);
				}
				rawType = typeName;
			}
		}

		if (typeof rawType !== 'string' || !rawType.trim()) {
			this.errors.push(`Component "${rawId}" missing component type`);
			return null;
		}

		const trimmedType = rawType.trim();
		const canonicalType = COMPONENT_ALIASES[trimmedType] ?? trimmedType;

		if (trimmedType === 'TextArea' && !('variant' in comp)) {
			comp.variant = 'longText';
		}

		comp.id = rawId;
		comp.component = canonicalType;

		// v0.8 / v0.9 prop aliases
		if ('usageHint' in comp) {
			if (!('variant' in comp)) {
				comp.variant = comp.usageHint;
			}
			delete comp.usageHint;
		}
		if ('tabItems' in comp) {
			if (!('tabs' in comp)) {
				comp.tabs = comp.tabItems;
			}
			delete comp.tabItems;
		}
		if ('axis' in comp) {
			if (!('orientation' in comp)) {
				comp.orientation = comp.axis;
			}
			delete comp.axis;
		}
		if ('catalogId' in comp) {
			if (!('@catalogId' in comp)) {
				comp['@catalogId'] = comp.catalogId;
			}
			delete comp.catalogId;
		}
		if ('checks' in comp) {
			const legacyChecks = comp.checks;
			delete comp.checks;
			if (!('@checks' in comp)) {
				comp['@checks'] = legacyChecks;
			}
		}
		if ('@checks' in comp) {
			comp['@checks'] = normalizeChecksList(comp['@checks'], this.errors, `${rawId}.@checks`);
		}
		if (WEAI_EXTENSION_COMPONENTS.has(canonicalType) && !('@catalogId' in comp)) {
			comp['@catalogId'] = WEAI_CATALOG_ID;
		}

		// Desugar shorthand Button.label -> synthesized child Text component
		if (canonicalType === 'Button' && !('child' in comp) && 'label' in comp) {
			const labelVal = comp.label;
			delete comp.label;
			const labelId = this.seenIds.has(`${rawId}__label`)
				? this.nextId(`${rawId}__label`)
				: `${rawId}__label`;
			this.add({ id: labelId, component: 'Text', text: labelVal });
			comp.child = labelId;
		}

		// Flatten inline child / trigger objects
		for (const singleKey of ['child', 'trigger'] as const) {
			if (isPlainObject(comp[singleKey])) {
				const childId = this.add(comp[singleKey], this.nextId(`${rawId}_${singleKey}`));
				if (childId) {
					comp[singleKey] = childId;
				}
			}
		}

		// Flatten children list or normalize List template
		if ('children' in comp) {
			const childrenVal = comp.children;
			if (Array.isArray(childrenVal)) {
				const ids: string[] = [];
				for (let i = 0; i < childrenVal.length; i++) {
					const entry = childrenVal[i];
					if (typeof entry === 'string') {
						ids.push(entry);
					} else if (isPlainObject(entry)) {
						const cid = this.add(entry, this.nextId(`${rawId}_item_${i}`));
						if (cid) ids.push(cid);
					}
				}
				comp.children = ids;
			} else if (isPlainObject(childrenVal)) {
				const tpl: Record<string, unknown> = { ...childrenVal };
				if (isPlainObject(tpl.template)) {
					const inner = tpl.template;
					delete tpl.template;
					if (!tpl.componentId && typeof inner.componentId === 'string') {
						tpl.componentId = inner.componentId;
					}
					if (!tpl.path && typeof (inner.dataBinding ?? inner.path) === 'string') {
						tpl.path = inner.dataBinding ?? inner.path;
					}
				}
				if (isPlainObject(tpl.component)) {
					const cid = this.add(tpl.component, this.nextId(`${rawId}_tpl`));
					delete tpl.component;
					if (cid) tpl.componentId = cid;
				}
				if (typeof tpl.dataBinding === 'string' && !tpl.path) {
					tpl.path = tpl.dataBinding;
					delete tpl.dataBinding;
				}
				if (typeof tpl.path === 'string' && !isSafePointerPath(tpl.path)) {
					this.errors.push(`${rawId}.children.path: forbidden JSON pointer "${tpl.path}"`);
				}
				comp.children = tpl;
			}
		}

		// Normalize Tabs items
		if (canonicalType === 'Tabs' && Array.isArray(comp.tabs)) {
			const normTabs: Array<Record<string, unknown>> = [];
			for (let i = 0; i < comp.tabs.length; i++) {
				const tab = comp.tabs[i];
				if (!isPlainObject(tab)) continue;
				const tabObj: Record<string, unknown> = { ...tab };
				if (isPlainObject(tabObj.child)) {
					const cid = this.add(tabObj.child, this.nextId(`${rawId}_tab_${i}`));
					if (cid) tabObj.child = cid;
				}
				if ('title' in tabObj) {
					tabObj.title = normalizeDynamicValue(tabObj.title, this.errors, `${rawId}.tabs[${i}].title`);
				}
				normTabs.push(tabObj);
			}
			comp.tabs = normTabs;
		}

		// Normalize dynamic values on remaining props
		const skipProps = new Set([
			'id',
			'component',
			'@catalogId',
			'@checks',
			'children',
			'tabs',
			'child',
			'trigger',
			'action'
		]);
		for (const key of Object.keys(comp)) {
			if (skipProps.has(key)) continue;
			comp[key] = normalizeDynamicValue(comp[key], this.errors, `${rawId}.${key}`);
		}

		if ('action' in comp) {
			comp.action = normalizeActionSpec(comp.action, this.errors, rawId);
		}

		this.seenIds.add(rawId);
		this.flat.push(comp as A2UIComponentNode);
		return rawId;
	}
}

function rewriteRootId(components: A2UIComponentNode[], rootHint?: string): A2UIComponentNode[] {
	if (!rootHint || rootHint === 'root') {
		return components;
	}
	if (components.some((c) => c.id === 'root')) {
		return components;
	}
	return components.map((comp) => {
		const copy: A2UIComponentNode = { ...comp };
		if (copy.id === rootHint) copy.id = 'root';
		if (copy.child === rootHint) copy.child = 'root';
		if (copy.trigger === rootHint) copy.trigger = 'root';
		if (Array.isArray(copy.children)) {
			copy.children = copy.children.map((id) => (id === rootHint ? 'root' : id));
		} else if (isPlainObject(copy.children) && copy.children.componentId === rootHint) {
			copy.children = { ...copy.children, componentId: 'root' };
		}
		if (Array.isArray(copy.tabs)) {
			copy.tabs = copy.tabs.map((tab) =>
				tab.child === rootHint ? { ...tab, child: 'root' } : tab
			);
		}
		return copy;
	});
}

export function normalizeA2UIMessage(
	raw: unknown,
	options?: { defaultSurfaceId?: string; rootHint?: string }
): { message: A2UIMessage | null; errors: string[]; rootHint?: string } {
	const errors: string[] = [];
	if (!isPlainObject(raw)) {
		return { message: null, errors: ['A2UI message must be a JSON object'] };
	}

	const defaultSid = options?.defaultSurfaceId?.trim() || '';
	let rootHint = options?.rootHint;

	const envelope: A2UIMessage = {
		version: typeof raw.version === 'string' && raw.version.trim() ? raw.version.trim() : A2UI_PROTOCOL_VERSION
	};

	if ('createSurface' in raw || 'beginRendering' in raw) {
		const bodyRaw = (raw.createSurface ?? raw.beginRendering) as unknown;
		const body: Record<string, unknown> = isPlainObject(bodyRaw) ? { ...bodyRaw } : {};
		const surfaceId =
			typeof body.surfaceId === 'string' && body.surfaceId.trim()
				? body.surfaceId.trim()
				: defaultSid;
		if (!surfaceId) {
			errors.push('createSurface missing surfaceId');
			return { message: null, errors };
		}
		if (typeof body.root === 'string' && body.root.trim()) {
			rootHint = body.root.trim();
			delete body.root;
		}
		let normalizedComponents: A2UIComponentNode[] | undefined;
		if (Array.isArray(body.components)) {
			const norm = new ComponentNormalizer(errors);
			for (const c of body.components) {
				norm.add(c);
			}
			normalizedComponents = rewriteRootId(norm.flat, rootHint);
		}
		const dataModel = isPlainObject(body.dataModel)
			? sanitizeDataValue(body.dataModel)
			: undefined;

		envelope.createSurface = {
			surfaceId,
			catalogId: typeof body.catalogId === 'string' ? body.catalogId : WEAI_CATALOG_ID,
			...(normalizedComponents ? { components: normalizedComponents } : {}),
			...(dataModel ? { dataModel } : {}),
			...(typeof body.sendDataModel === 'boolean' ? { sendDataModel: body.sendDataModel } : {}),
			...(isPlainObject(body['@metadata']) ? { '@metadata': body['@metadata'] } : {})
		};
		return { message: envelope, errors, rootHint };
	}

	if ('updateComponents' in raw || 'surfaceUpdate' in raw) {
		const bodyRaw = (raw.updateComponents ?? raw.surfaceUpdate) as unknown;
		const body: Record<string, unknown> = isPlainObject(bodyRaw) ? { ...bodyRaw } : {};
		const surfaceId =
			typeof body.surfaceId === 'string' && body.surfaceId.trim()
				? body.surfaceId.trim()
				: defaultSid;
		if (!surfaceId) {
			errors.push('updateComponents missing surfaceId');
			return { message: null, errors };
		}
		const norm = new ComponentNormalizer(errors);
		if (Array.isArray(body.components)) {
			for (const c of body.components) {
				norm.add(c);
			}
		} else {
			errors.push('updateComponents.components must be an array');
		}
		envelope.updateComponents = {
			surfaceId,
			components: rewriteRootId(norm.flat, rootHint)
		};
		return { message: envelope, errors, rootHint };
	}

	if ('updateDataModel' in raw || 'dataModelUpdate' in raw) {
		const bodyRaw = (raw.updateDataModel ?? raw.dataModelUpdate) as unknown;
		const body: Record<string, unknown> = isPlainObject(bodyRaw) ? { ...bodyRaw } : {};
		const surfaceId =
			typeof body.surfaceId === 'string' && body.surfaceId.trim()
				? body.surfaceId.trim()
				: defaultSid;
		if (!surfaceId) {
			errors.push('updateDataModel missing surfaceId');
			return { message: null, errors };
		}
		const path = typeof body.path === 'string' ? body.path : undefined;
		if (path !== undefined && !isSafePointerPath(path)) {
			errors.push(`updateDataModel.path: forbidden JSON pointer "${path}"`);
		}
		let value: unknown;
		if (Array.isArray(body.contents) && !('value' in body)) {
			value = decodeV08Contents(body.contents);
		} else if (!('value' in body)) {
			// v0.9 omitted value means delete -> canonical v1.0 null
			value = null;
		} else {
			value = sanitizeDataValue(body.value);
		}
		envelope.updateDataModel = {
			surfaceId,
			...(path !== undefined ? { path } : {}),
			value
		};
		return { message: envelope, errors, rootHint };
	}

	if ('deleteSurface' in raw) {
		const bodyRaw = raw.deleteSurface;
		const body: Record<string, unknown> = isPlainObject(bodyRaw) ? { ...bodyRaw } : {};
		const surfaceId =
			typeof body.surfaceId === 'string' && body.surfaceId.trim()
				? body.surfaceId.trim()
				: defaultSid;
		if (!surfaceId) {
			errors.push('deleteSurface missing surfaceId');
			return { message: null, errors };
		}
		envelope.deleteSurface = { surfaceId };
		return { message: envelope, errors, rootHint };
	}

	errors.push('Unknown A2UI message envelope');
	return { message: null, errors };
}

export interface ParsedA2UIPayload {
	messages: A2UIMessage[];
	partial: boolean;
	errors: string[];
}

function normalizeMessageSequence(
	items: unknown[],
	defaultSurfaceId?: string
): { messages: A2UIMessage[]; errors: string[] } {
	const messages: A2UIMessage[] = [];
	const errors: string[] = [];
	let sid = defaultSurfaceId;
	let rootHint: string | undefined;

	for (const item of items) {
		const res = normalizeA2UIMessage(item, { defaultSurfaceId: sid, rootHint });
		if (res.errors.length > 0) {
			errors.push(...res.errors);
		}
		if (res.rootHint) {
			rootHint = res.rootHint;
		}
		if (res.message) {
			messages.push(res.message);
			const msgSid =
				res.message.createSurface?.surfaceId ??
				res.message.updateComponents?.surfaceId ??
				res.message.updateDataModel?.surfaceId ??
				res.message.deleteSurface?.surfaceId;
			if (msgSid && !sid) {
				sid = msgSid;
			}
		}
	}
	return { messages, errors };
}

export function parseA2UIPayload(input: string | unknown): ParsedA2UIPayload {
	if (input === null || input === undefined) {
		return { messages: [], partial: false, errors: [] };
	}

	if (Array.isArray(input)) {
		const res = normalizeMessageSequence(input);
		return { messages: res.messages, partial: false, errors: res.errors };
	}

	if (isPlainObject(input)) {
		if (Array.isArray(input.messages)) {
			const sid = typeof input.surfaceId === 'string' ? input.surfaceId : undefined;
			const res = normalizeMessageSequence(input.messages, sid);
			return { messages: res.messages, partial: false, errors: res.errors };
		}
		const res = normalizeMessageSequence([input]);
		return { messages: res.messages, partial: false, errors: res.errors };
	}

	if (typeof input !== 'string') {
		return { messages: [], partial: false, errors: ['Unsupported A2UI payload type'] };
	}

	const trimmed = input.trim();
	if (!trimmed) {
		return { messages: [], partial: false, errors: [] };
	}

	// Fast path: complete single JSON object, array, or embed wrapper
	try {
		const parsed = JSON.parse(trimmed);
		return parseA2UIPayload(parsed);
	} catch {
		// Fall through to streaming JSONL parsing
	}

	const rawLines = input.split(/\r?\n/);
	const nonEmptyLines: string[] = [];
	for (const line of rawLines) {
		const t = line.trim();
		if (t) nonEmptyLines.push(t);
	}

	const parsedItems: unknown[] = [];
	const errors: string[] = [];
	let partial = false;

	for (let i = 0; i < nonEmptyLines.length; i++) {
		const line = nonEmptyLines[i];
		const isLast = i === nonEmptyLines.length - 1;
		try {
			const obj = JSON.parse(line);
			if (Array.isArray(obj)) {
				parsedItems.push(...obj);
			} else if (isPlainObject(obj) && Array.isArray(obj.messages)) {
				parsedItems.push(...obj.messages);
			} else {
				parsedItems.push(obj);
			}
		} catch (err) {
			if (isLast) {
				partial = true;
			} else {
				// Could be a streaming multi-line pretty-printed JSON payload — handle below
				errors.push(`Invalid JSON on line ${i + 1}: ${err instanceof Error ? err.message : String(err)}`);
			}
		}
	}

	// If no JSONL lines parsed at all and input looks like an incomplete multi-line JSON object/array
	if (parsedItems.length === 0 && (trimmed.startsWith('{') || trimmed.startsWith('['))) {
		return { messages: [], partial: true, errors: [] };
	}

	const normalized = normalizeMessageSequence(parsedItems);
	return {
		messages: normalized.messages,
		partial,
		errors: [...errors, ...normalized.errors]
	};
}

export function reduceA2UISurfaces(
	prev: Record<string, A2UISurfaceState>,
	messages: A2UIMessage[]
): Record<string, A2UISurfaceState> {
	if (!messages || messages.length === 0) {
		return prev;
	}

	let next: Record<string, A2UISurfaceState> = { ...prev };
	const now = Date.now();

	for (const msg of messages) {
		if (!msg) continue;

		if (msg.createSurface) {
			const payload = msg.createSurface;
			const sid = payload.surfaceId;
			if (!sid) continue;
			const existing = next[sid];
			const nextComponents: Record<string, A2UIComponentNode> = existing
				? { ...existing.components }
				: {};
			if (Array.isArray(payload.components)) {
				for (const comp of payload.components) {
					if (comp && typeof comp.id === 'string') {
						nextComponents[comp.id] = comp;
					}
				}
			}
			const nextDataModel: Record<string, unknown> = payload.dataModel
				? { ...(existing?.dataModel ?? {}), ...sanitizeDataValue(payload.dataModel) }
				: { ...(existing?.dataModel ?? {}) };

			const metaTitle =
				typeof payload['@metadata']?.title === 'string'
					? payload['@metadata'].title
					: undefined;

			next[sid] = {
				surfaceId: sid,
				catalogId: payload.catalogId || existing?.catalogId || WEAI_CATALOG_ID,
				title: metaTitle ?? existing?.title,
				sendDataModel: payload.sendDataModel ?? existing?.sendDataModel,
				components: nextComponents,
				dataModel: nextDataModel,
				deleted: false,
				updatedAt: now
			};
			continue;
		}

		if (msg.updateComponents) {
			const payload = msg.updateComponents;
			const sid = payload.surfaceId;
			if (!sid) continue;
			const existing: A2UISurfaceState = next[sid] ?? {
				surfaceId: sid,
				catalogId: WEAI_CATALOG_ID,
				components: {},
				dataModel: {},
				updatedAt: now
			};
			const nextComponents: Record<string, A2UIComponentNode> = { ...existing.components };
			if (Array.isArray(payload.components)) {
				for (const comp of payload.components) {
					if (comp && typeof comp.id === 'string') {
						nextComponents[comp.id] = comp;
					}
				}
			}
			next[sid] = {
				...existing,
				components: nextComponents,
				deleted: false,
				updatedAt: now
			};
			continue;
		}

		if (msg.updateDataModel) {
			const payload = msg.updateDataModel;
			const sid = payload.surfaceId;
			if (!sid) continue;
			const existing: A2UISurfaceState = next[sid] ?? {
				surfaceId: sid,
				catalogId: WEAI_CATALOG_ID,
				components: {},
				dataModel: {},
				updatedAt: now
			};
			const path = typeof payload.path === 'string' ? payload.path.trim() : '';
			let nextDataModel = existing.dataModel;

			if (!path || path === '/') {
				if (payload.value === null) {
					nextDataModel = {};
				} else if (isPlainObject(payload.value)) {
					nextDataModel = {
						...existing.dataModel,
						...sanitizeDataValue(payload.value)
					};
				}
			} else if (payload.value === null) {
				nextDataModel = deleteAtPointer(existing.dataModel, path);
			} else {
				nextDataModel = setAtPointer(existing.dataModel, path, payload.value);
			}

			next[sid] = {
				...existing,
				dataModel: nextDataModel,
				deleted: false,
				updatedAt: now
			};
			continue;
		}

		if (msg.deleteSurface) {
			const sid = msg.deleteSurface.surfaceId;
			if (!sid) continue;
			if (sid in next) {
				const copy = { ...next };
				delete copy[sid];
				next = copy;
			}
		}
	}

	return next;
}

export function extractBoundPath(val: unknown): string | null {
	if (!isPlainObject(val)) {
		return null;
	}
	if (typeof val['@path'] === 'string') {
		return val['@path'];
	}
	if (typeof val.path === 'string' && Object.keys(val).length <= 3) {
		return val.path;
	}
	return null;
}

function evaluateCallExpr(
	callName: string,
	rawArgs: Record<string, unknown>,
	dataModel: Record<string, unknown>,
	scope?: string,
	index?: number,
	implicitValue?: unknown
): unknown {
	const getArg = (key: string): unknown => {
		if (key in rawArgs) {
			return resolveDynamicValue(rawArgs[key], dataModel, scope, index);
		}
		if (key === 'value' && implicitValue !== undefined) {
			return implicitValue;
		}
		return undefined;
	};

	switch (callName) {
		case 'required': {
			const v = getArg('value');
			if (v === null || v === undefined) return false;
			if (typeof v === 'string') return v.trim().length > 0;
			if (Array.isArray(v)) return v.length > 0;
			if (typeof v === 'boolean') return v;
			return true;
		}
		case 'regex': {
			const v = getArg('value');
			const pattern = getArg('pattern');
			if (!isSafeRegexPattern(pattern)) {
				return false;
			}
			const str = v === null || v === undefined ? '' : String(v);
			try {
				return new RegExp(pattern).test(str);
			} catch {
				return false;
			}
		}
		case 'length': {
			const v = getArg('value');
			const min = getArg('min');
			const max = getArg('max');
			const len = typeof v === 'string' || Array.isArray(v) ? v.length : 0;
			if (typeof min === 'number' && len < min) return false;
			if (typeof max === 'number' && len > max) return false;
			return true;
		}
		case 'numeric': {
			const v = getArg('value');
			const num = typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : NaN;
			if (!Number.isFinite(num)) return false;
			const min = getArg('min');
			const max = getArg('max');
			if (typeof min === 'number' && num < min) return false;
			if (typeof max === 'number' && num > max) return false;
			return true;
		}
		case 'email': {
			const v = getArg('value');
			if (typeof v !== 'string') return false;
			return EMAIL_RE.test(v.trim());
		}
		case 'and': {
			const list = (rawArgs.values ?? rawArgs.conditions) as unknown;
			if (Array.isArray(list)) {
				return list.every((item) =>
					Boolean(resolveDynamicValue(item, dataModel, scope, index, implicitValue))
				);
			}
			const vals = Object.values(rawArgs);
			return vals.every((item) =>
				Boolean(resolveDynamicValue(item, dataModel, scope, index, implicitValue))
			);
		}
		case 'or': {
			const list = (rawArgs.values ?? rawArgs.conditions) as unknown;
			if (Array.isArray(list)) {
				return list.some((item) =>
					Boolean(resolveDynamicValue(item, dataModel, scope, index, implicitValue))
				);
			}
			const vals = Object.values(rawArgs);
			return vals.some((item) =>
				Boolean(resolveDynamicValue(item, dataModel, scope, index, implicitValue))
			);
		}
		case 'not': {
			const target = 'value' in rawArgs ? rawArgs.value : rawArgs.condition;
			return !Boolean(resolveDynamicValue(target, dataModel, scope, index, implicitValue));
		}
		case 'formatString': {
			const tplRaw = getArg('value') ?? getArg('template') ?? '';
			const tpl = String(tplRaw);
			return tpl.replace(FORMAT_INTERP_RE, (_full, expr: string) => {
				const key = expr.trim();
				if (key === '@index') {
					return String(index ?? 0);
				}
				const resolved = getAtPointer(dataModel, key, scope);
				return resolved === null || resolved === undefined ? '' : String(resolved);
			});
		}
		case 'eq': {
			const a = getArg('a') ?? getArg('value');
			const b = getArg('b') ?? getArg('target');
			return a === b;
		}
		case 'neq': {
			const a = getArg('a') ?? getArg('value');
			const b = getArg('b') ?? getArg('target');
			return a !== b;
		}
		default:
			return undefined;
	}
}

export function resolveDynamicValue(
	val: unknown,
	dataModel: Record<string, unknown>,
	scope?: string,
	index?: number,
	implicitValue?: unknown
): unknown {
	if (val === '@index') {
		return index ?? 0;
	}
	if (Array.isArray(val)) {
		return val.map((item) => resolveDynamicValue(item, dataModel, scope, index, implicitValue));
	}
	if (!isPlainObject(val)) {
		return val;
	}

	const path = extractBoundPath(val);
	if (path !== null) {
		if (path === '@index') {
			return index ?? 0;
		}
		return getAtPointer(dataModel, path, scope);
	}

	const callName =
		typeof val['@call'] === 'string'
			? val['@call']
			: typeof val.call === 'string'
				? val.call
				: null;
	if (callName !== null) {
		const rawArgs = isPlainObject(val.args) ? val.args : {};
		return evaluateCallExpr(callName, rawArgs, dataModel, scope, index, implicitValue);
	}

	const out: Record<string, unknown> = {};
	for (const [k, v] of Object.entries(val)) {
		out[k] = resolveDynamicValue(v, dataModel, scope, index, implicitValue);
	}
	return out;
}

export function evaluateChecks(
	checks: A2UICheckRule[] | undefined,
	value: unknown,
	dataModel: Record<string, unknown>,
	scope?: string,
	index?: number
): { valid: boolean; errors: string[] } {
	if (!Array.isArray(checks) || checks.length === 0) {
		return { valid: true, errors: [] };
	}

	const errors: string[] = [];
	for (const rule of checks) {
		if (!rule) continue;
		const passed = Boolean(
			resolveDynamicValue(rule.condition, dataModel, scope, index, value)
		);
		if (!passed) {
			errors.push(rule.message || 'Validation failed');
		}
	}
	return { valid: errors.length === 0, errors };
}

function humanizeKey(raw: string): string {
	const cleaned = raw
		.replace(/^[./_-]+|[./_-]+$/g, '')
		.replace(/[._-]+/g, ' ')
		.replace(/([a-z0-9])([A-Z])/g, '$1 $2')
		.trim();
	if (!cleaned) return raw;
	return cleaned.replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function formatSummaryValue(value: unknown): string {
	if (value === null || value === undefined) return '—';
	if (typeof value === 'boolean') return value ? 'Yes' : 'No';
	if (typeof value === 'number') return String(value);
	if (typeof value === 'string') {
		const compact = value.replace(/\s+/g, ' ').trim();
		return compact.length > 160 ? `${compact.slice(0, 157)}...` : compact || '—';
	}
	if (Array.isArray(value)) {
		if (value.length === 0) return 'None';
		const preview = value.slice(0, 6).map((item) => formatSummaryValue(item)).join(', ');
		return value.length > 6 ? `${preview} (+${value.length - 6} more)` : preview;
	}
	if (isPlainObject(value)) {
		const pairs = Object.entries(value)
			.slice(0, 5)
			.map(([k, v]) => `${humanizeKey(k)}: ${formatSummaryValue(v)}`);
		return pairs.length > 0 ? pairs.join('; ') : '—';
	}
	return String(value);
}

/**
 * Formats an A2UI user action into a clean, human-readable follow-up user message
 * (never dumping raw JSON.stringify as the primary text).
 */
export function formatA2UIActionMessage(event: A2UIUserActionEvent): string {
	const actionTitle =
		typeof event.label === 'string' && event.label.trim().length > 0
			? event.label.trim()
			: humanizeKey(event.name || 'action');

	const lines: string[] = [`${actionTitle} (${event.surfaceId})`];

	if (isPlainObject(event.context)) {
		const entries = Object.entries(event.context).filter(
			([, v]) => v !== undefined && v !== ''
		);
		for (const [key, val] of entries) {
			lines.push(`- ${humanizeKey(key)}: ${formatSummaryValue(val)}`);
		}
	}

	return lines.join('\n');
}
