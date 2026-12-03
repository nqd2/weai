export const A2UI_CONTEXT_KEY = 'a2ui';
export const A2UI_PROTOCOL_VERSION = '1.0';
export const BASIC_CATALOG_ID = 'https://a2ui.org/specification/v1_0/basic_catalog.json';
export const WEAI_CATALOG_ID = 'https://weai.app/a2ui/catalogs/weai/v1/catalog.json';

export type A2UIBasicComponentType =
	| 'Column'
	| 'Row'
	| 'List'
	| 'Card'
	| 'Tabs'
	| 'Modal'
	| 'Divider'
	| 'Text'
	| 'Image'
	| 'Icon'
	| 'Video'
	| 'AudioPlayer'
	| 'Button'
	| 'TextField'
	| 'CheckBox'
	| 'ChoicePicker'
	| 'Slider'
	| 'DateTimeInput';

export type A2UIWeAIComponentType = 'Metric' | 'Table' | 'Chart' | 'Badge';

export type A2UIComponentType = A2UIBasicComponentType | A2UIWeAIComponentType;

export interface A2UIPathRef {
	'@path': string;
}

export interface A2UICallExpr {
	'@call': string;
	args?: Record<string, A2UIDynamicValue>;
	returnType?: string;
}

export type A2UIDynamicPrimitive = string | number | boolean | null;

export type A2UIDynamicValue =
	| A2UIDynamicPrimitive
	| A2UIPathRef
	| A2UICallExpr
	| A2UIDynamicValue[]
	| { [key: string]: A2UIDynamicValue };

export interface A2UICheckRule {
	condition: A2UIDynamicValue;
	message: string;
}

export interface A2UIActionEventSpec {
	name: string;
	context?: Record<string, A2UIDynamicValue>;
}

export interface A2UIFunctionCallSpec {
	call: string;
	args?: Record<string, A2UIDynamicValue>;
}

export interface A2UIActionSpec {
	event?: A2UIActionEventSpec;
	functionCall?: A2UIFunctionCallSpec;
}

export interface A2UIListTemplate {
	componentId: string;
	path: string;
}

export interface A2UITabItem {
	title: A2UIDynamicValue;
	child: string;
}

export interface A2UIChoiceOption {
	label: A2UIDynamicValue;
	value: string;
	description?: A2UIDynamicValue;
}

export interface A2UITableColumn {
	key: string;
	label?: A2UIDynamicValue;
	sortable?: boolean;
	align?: 'left' | 'center' | 'right';
	type?: 'text' | 'number' | 'badge' | 'file';
}

export interface A2UIChartDataset {
	label?: string;
	data: number[];
	backgroundColor?: string | string[];
	borderColor?: string | string[];
	fill?: boolean;
}

export interface A2UIComponentNode {
	id: string;
	component: A2UIComponentType | string;
	'@catalogId'?: string;
	'@checks'?: A2UICheckRule[];
	weight?: number;
	child?: string;
	children?: string[] | A2UIListTemplate;
	trigger?: string;
	tabs?: A2UITabItem[];
	action?: A2UIActionSpec;
	[key: string]: unknown;
}

export interface A2UICreateSurfacePayload {
	surfaceId: string;
	catalogId?: string;
	components?: A2UIComponentNode[];
	dataModel?: Record<string, unknown>;
	sendDataModel?: boolean;
	'@metadata'?: {
		title?: string;
		[key: string]: unknown;
	};
}

export interface A2UIUpdateComponentsPayload {
	surfaceId: string;
	components: A2UIComponentNode[];
}

export interface A2UIUpdateDataModelPayload {
	surfaceId: string;
	path?: string;
	value: unknown;
}

export interface A2UIDeleteSurfacePayload {
	surfaceId: string;
}

export interface A2UIMessage {
	version?: string;
	createSurface?: A2UICreateSurfacePayload;
	updateComponents?: A2UIUpdateComponentsPayload;
	updateDataModel?: A2UIUpdateDataModelPayload;
	deleteSurface?: A2UIDeleteSurfacePayload;
}

export interface A2UISurfaceState {
	surfaceId: string;
	catalogId: string;
	title?: string;
	sendDataModel?: boolean;
	components: Record<string, A2UIComponentNode>;
	dataModel: Record<string, unknown>;
	deleted?: boolean;
	updatedAt: number;
}

export interface A2UIUserActionEvent {
	name: string;
	surfaceId: string;
	sourceComponentId: string;
	timestamp: string;
	context: Record<string, unknown>;
	label?: string;
	dataModel?: Record<string, unknown>;
}

export interface A2UISurfaceRegistry {
	subscribe: (run: (value: Record<string, A2UISurfaceState>) => void) => () => void;
	ingestMessages: (messages: A2UIMessage[]) => void;
	reconcileFromMessagePayloads: (
		payloads: Array<{ surfaceId?: string; messages: unknown[] }>
	) => void;
	updateLocalData: (surfaceId: string, path: string, value: unknown, scope?: string) => void;
	getSurface: (surfaceId: string) => A2UISurfaceState | undefined;
	reset: () => void;
}

export interface A2UIContextValue {
	chatId?: string;
	registry?: A2UISurfaceRegistry;
	readOnly?: boolean;
	disabled?: boolean;
	onAction?: (event: A2UIUserActionEvent) => void | Promise<void>;
	expandSurface?: (surfaceId: string, title?: string) => void;
}

export interface ExpandedA2UISurfaceTarget {
	chatId: string;
	surfaceId: string;
	title?: string;
}
