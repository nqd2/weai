export const DEFAULT_ADVANCED_PARAMS = {
	// Advanced
	stream_response: null,
	stream_delta_chunk_size: null,
	compact_token_threshold: null,
	function_calling: null,
	reasoning_tags: null,
	seed: null,
	stop: null,
	temperature: null,
	reasoning_effort: null,
	logit_bias: null,
	max_tokens: null,
	top_k: null,
	top_p: null,
	min_p: null,
	frequency_penalty: null,
	presence_penalty: null,
	mirostat: null,
	mirostat_eta: null,
	mirostat_tau: null,
	repeat_last_n: null,
	tfs_z: null,
	repeat_penalty: null,
	use_mmap: null,
	use_mlock: null,
	think: null,
	format: null,
	keep_alive: null,
	num_keep: null,
	num_ctx: null,
	num_batch: null,
	num_thread: null,
	num_gpu: null
} as const;

export type AdvancedParamKey = keyof typeof DEFAULT_ADVANCED_PARAMS;

interface BaseParamSpec {
	key: AdvancedParamKey;
	label: string;
	tooltip: string;
	adminOnly?: boolean;
	requiresFeature?: string;
}

export interface SliderParamSpec extends BaseParamSpec {
	kind: 'slider';
	defaultCustomValue: number;
	min: number;
	max: number;
	rangeStep: number | string;
	numberStep?: number | string;
	/** Explicit max for the numeric input; `undefined` leaves numeric input uncapped. */
	numberMax?: number;
	/** When true, enforces integer regex `/^\d+$/` within `[min, max]` on input (used by `top_k`). */
	strictIntRange?: boolean;
}

export interface CycleOption {
	value: boolean | string | null;
	label: string;
}

export interface CycleParamSpec extends BaseParamSpec {
	kind: 'cycle';
	options: CycleOption[];
}

export interface SwitchParamSpec extends BaseParamSpec {
	kind: 'switch';
	defaultCustomValue: boolean;
}

export interface TextParamSpec extends BaseParamSpec {
	kind: 'text';
	defaultCustomValue: string;
	placeholder: string;
}

export interface NumberParamSpec extends BaseParamSpec {
	kind: 'number';
	defaultCustomValue: number;
	placeholder: string;
	min?: number;
	step?: number;
}

export interface TagPairParamSpec extends BaseParamSpec {
	kind: 'tag-pair';
	startPlaceholder: string;
	endPlaceholder: string;
}

export type ToggleParamSpec =
	| CycleParamSpec
	| SwitchParamSpec
	| TextParamSpec
	| NumberParamSpec
	| TagPairParamSpec;

export type AdvancedParamSpec = SliderParamSpec | ToggleParamSpec;

export const ADVANCED_PARAM_SPECS: readonly AdvancedParamSpec[] = [
	{
		key: 'stream_response',
		kind: 'cycle',
		label: 'settings.personal.general.parameters.streamChatResponse.label',
		tooltip: 'settings.personal.general.parameters.streamChatResponse.description',
		options: [
			{ value: null, label: 'Default' },
			{ value: true, label: 'On' },
			{ value: false, label: 'Off' }
		]
	},
	{
		key: 'stream_delta_chunk_size',
		kind: 'slider',
		adminOnly: true,
		label: 'settings.personal.general.parameters.streamDeltaChunkSize.label',
		tooltip: 'settings.personal.general.parameters.streamDeltaChunkSize.description',
		defaultCustomValue: 1,
		min: 1,
		max: 128,
		rangeStep: 1,
		numberStep: 'any',
		numberMax: undefined
	},
	{
		key: 'compact_token_threshold',
		kind: 'number',
		adminOnly: true,
		requiresFeature: 'enable_context_compaction',
		label: 'settings.personal.general.parameters.contextCompactionThreshold.label',
		tooltip: 'settings.personal.general.parameters.contextCompactionThreshold.description',
		defaultCustomValue: 80000,
		placeholder: 'Enter token threshold',
		min: 1,
		step: 1
	},
	{
		key: 'function_calling',
		kind: 'cycle',
		label: 'settings.personal.general.parameters.functionCalling.label',
		tooltip: 'settings.personal.general.parameters.functionCalling.description',
		options: [
			{ value: null, label: 'Default' },
			{ value: 'native', label: 'Native' },
			{ value: 'legacy', label: 'Legacy' }
		]
	},
	{
		key: 'reasoning_tags',
		kind: 'tag-pair',
		label: 'settings.personal.general.parameters.reasoningTags.label',
		tooltip: 'settings.personal.general.parameters.reasoningTags.description',
		startPlaceholder: 'Start Tag',
		endPlaceholder: 'End Tag'
	},
	{
		key: 'seed',
		kind: 'number',
		label: 'settings.personal.general.parameters.seed.label',
		tooltip: 'settings.personal.general.parameters.seed.description',
		defaultCustomValue: 0,
		placeholder: 'Enter Seed',
		min: 0
	},
	{
		key: 'stop',
		kind: 'text',
		label: 'settings.personal.general.parameters.stopSequence.label',
		tooltip: 'settings.personal.general.parameters.stopSequence.description',
		defaultCustomValue: '',
		placeholder: 'Enter stop sequence'
	},
	{
		key: 'temperature',
		kind: 'slider',
		label: 'settings.personal.general.parameters.temperature.label',
		tooltip: 'settings.personal.general.parameters.temperature.description',
		defaultCustomValue: 0.8,
		min: 0,
		max: 2,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 2
	},
	{
		key: 'reasoning_effort',
		kind: 'text',
		label: 'settings.personal.general.parameters.reasoningEffort.label',
		tooltip: 'settings.personal.general.parameters.reasoningEffort.description',
		defaultCustomValue: 'medium',
		placeholder: 'Enter reasoning effort'
	},
	{
		key: 'logit_bias',
		kind: 'text',
		label: 'settings.personal.general.parameters.logitBias.label',
		tooltip:
			'Boosting or penalizing specific tokens for constrained responses. Bias values will be clamped between -100 and 100 (inclusive). (Default: none)',
		defaultCustomValue: '',
		placeholder: 'Enter comma-separated "token:bias_value" pairs (example: 5432:100, 413:-100)'
	},
	{
		key: 'max_tokens',
		kind: 'slider',
		label: 'settings.personal.general.parameters.maxTokens.label',
		tooltip:
			'This option sets the maximum number of tokens the model can generate in its response. Increasing this limit allows the model to provide longer answers, but it may also increase the likelihood of unhelpful or irrelevant content being generated.',
		defaultCustomValue: 128,
		min: -2,
		max: 131072,
		rangeStep: 1,
		numberStep: 1,
		numberMax: undefined
	},
	{
		key: 'top_k',
		kind: 'slider',
		label: 'settings.personal.general.parameters.topK.label',
		tooltip:
			'Reduces the probability of generating nonsense. A higher value (e.g. 100) will give more diverse answers, while a lower value (e.g. 10) will be more conservative.',
		defaultCustomValue: 40,
		min: 0,
		max: 1000,
		rangeStep: 1,
		numberStep: 1,
		numberMax: 1000,
		strictIntRange: true
	},
	{
		key: 'top_p',
		kind: 'slider',
		label: 'settings.personal.general.parameters.topP.label',
		tooltip:
			'Works together with top-k. A higher value (e.g., 0.95) will lead to more diverse text, while a lower value (e.g., 0.5) will generate more focused and conservative text.',
		defaultCustomValue: 0.9,
		min: 0,
		max: 1,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 1
	},
	{
		key: 'min_p',
		kind: 'slider',
		label: 'settings.personal.general.parameters.minP.label',
		tooltip:
			'Alternative to the top_p, and aims to ensure a balance of quality and variety. The parameter p represents the minimum probability for a token to be considered, relative to the probability of the most likely token. For example, with p=0.05 and the most likely token having a probability of 0.9, logits with a value less than 0.045 are filtered out.',
		defaultCustomValue: 0.0,
		min: 0,
		max: 1,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 1
	},
	{
		key: 'frequency_penalty',
		kind: 'slider',
		label: 'settings.personal.general.parameters.frequencyPenalty.label',
		tooltip:
			'Sets a scaling bias against tokens to penalize repetitions, based on how many times they have appeared. A higher value (e.g., 1.5) will penalize repetitions more strongly, while a lower value (e.g., 0.9) will be more lenient. At 0, it is disabled.',
		defaultCustomValue: 1.1,
		min: -2,
		max: 2,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 2
	},
	{
		key: 'presence_penalty',
		kind: 'slider',
		label: 'settings.personal.general.parameters.presencePenalty.label',
		tooltip:
			'Sets a flat bias against tokens that have appeared at least once. A higher value (e.g., 1.5) will penalize repetitions more strongly, while a lower value (e.g., 0.9) will be more lenient. At 0, it is disabled.',
		defaultCustomValue: 0.0,
		min: -2,
		max: 2,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 2
	},
	{
		key: 'mirostat',
		kind: 'slider',
		label: 'settings.personal.general.parameters.mirostat.label',
		tooltip: 'Enable Mirostat sampling for controlling perplexity.',
		defaultCustomValue: 0,
		min: 0,
		max: 2,
		rangeStep: 1,
		numberStep: 1,
		numberMax: 2
	},
	{
		key: 'mirostat_eta',
		kind: 'slider',
		label: 'settings.personal.general.parameters.mirostatEta.label',
		tooltip:
			'Influences how quickly the algorithm responds to feedback from the generated text. A lower learning rate will result in slower adjustments, while a higher learning rate will make the algorithm more responsive.',
		defaultCustomValue: 0.1,
		min: 0,
		max: 1,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 1
	},
	{
		key: 'mirostat_tau',
		kind: 'slider',
		label: 'settings.personal.general.parameters.mirostatTau.label',
		tooltip:
			'Controls the balance between coherence and diversity of the output. A lower value will result in more focused and coherent text.',
		defaultCustomValue: 5.0,
		min: 0,
		max: 10,
		rangeStep: 0.5,
		numberStep: 'any',
		numberMax: 10
	},
	{
		key: 'repeat_last_n',
		kind: 'slider',
		label: 'settings.personal.general.parameters.repeatLastN.label',
		tooltip: 'Sets how far back for the model to look back to prevent repetition.',
		defaultCustomValue: 64,
		min: -1,
		max: 128,
		rangeStep: 1,
		numberStep: 1,
		numberMax: 128
	},
	{
		key: 'tfs_z',
		kind: 'slider',
		label: 'settings.personal.general.parameters.tfsZ.label',
		tooltip:
			'Tail free sampling is used to reduce the impact of less probable tokens from the output. A higher value (e.g., 2.0) will reduce the impact more, while a value of 1.0 disables this setting.',
		defaultCustomValue: 1,
		min: 0,
		max: 2,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 2
	},
	{
		key: 'repeat_penalty',
		kind: 'slider',
		label: 'settings.personal.general.parameters.repeatPenalty.label',
		tooltip:
			'Control the repetition of token sequences in the generated text. A higher value (e.g., 1.5) will penalize repetitions more strongly, while a lower value (e.g., 1.1) will be more lenient. At 1, it is disabled.',
		defaultCustomValue: 1.1,
		min: -2,
		max: 2,
		rangeStep: 0.05,
		numberStep: 'any',
		numberMax: 2
	},
	{
		key: 'use_mmap',
		kind: 'switch',
		adminOnly: true,
		label: 'settings.personal.general.parameters.useMmap.label',
		tooltip:
			'Enable Memory Mapping (mmap) to load model data. This option allows the system to use disk storage as an extension of RAM by treating disk files as if they were in RAM. This can improve model performance by allowing for faster data access. However, it may not work correctly with all systems and can consume a significant amount of disk space.',
		defaultCustomValue: true
	},
	{
		key: 'use_mlock',
		kind: 'switch',
		adminOnly: true,
		label: 'settings.personal.general.parameters.useMlock.label',
		tooltip:
			"Enable Memory Locking (mlock) to prevent model data from being swapped out of RAM. This option locks the model's working set of pages into RAM, ensuring that they will not be swapped out to disk. This can help maintain performance by avoiding page faults and ensuring fast data access.",
		defaultCustomValue: true
	}
] as const;
