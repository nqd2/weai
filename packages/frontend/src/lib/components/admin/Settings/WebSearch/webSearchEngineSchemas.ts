export type WebFieldKind = 'text' | 'number' | 'sensitive' | 'select' | 'datalist' | 'textarea';

export interface WebFieldOption {
	value: string;
	label: string;
}

export interface WebFieldSchema {
	key: string;
	kind: WebFieldKind;
	id?: string;
	label: string;
	description?: string;
	placeholder?: string;
	translatePlaceholder?: boolean;
	tooltip?: string;
	required?: boolean;
	min?: number;
	max?: number;
	step?: number;
	datalistId?: string;
	options?: WebFieldOption[];
	/** Render using AdminSettingField wrapper (used when field has a description or explicit card layout). */
	useSettingField?: boolean;
	/** Hide this field when web search is enabled with the given search engine. */
	hideWhenSearchEngine?: string;
	/** Optional two-column paired fields rendered side-by-side (e.g. YaCy username/password). */
	rowFields?: WebFieldSchema[];
}

export interface SearchEngineOption {
	id: string;
	label?: string;
	disabledWhenSlim?: boolean;
}

export interface WebLoaderOption {
	id: string;
	disabledWhenSlim?: boolean;
}

export interface WebLoaderSchema {
	/** When web search is enabled with this engine, show a shared-key notice instead of the duplicate key field. */
	sharedKeyNoticeWhenSearchEngine?: {
		engine: string;
		message: string;
	};
	/** Hide all loader-specific fields when web search is enabled with this engine. */
	hideAllWhenSearchEngine?: string;
	/** Whether to also render default timeout + SSL verification controls. */
	includeDefaultControls?: boolean;
	fields: WebFieldSchema[];
}

export const WEB_SEARCH_ENGINE_OPTIONS: readonly SearchEngineOption[] = [
	{ id: 'perplexity_search' },
	{ id: 'searxng' },
	{ id: 'yacy' },
	{ id: 'google_pse' },
	{ id: 'brave' },
	{ id: 'brave_llm_context' },
	{ id: 'kagi' },
	{ id: 'mojeek' },
	{ id: 'bocha' },
	{ id: 'serpstack' },
	{ id: 'serper' },
	{ id: 'serphouse', label: 'SERPHouse' },
	{ id: 'serply' },
	{ id: 'searchapi' },
	{ id: 'serpapi' },
	{ id: 'duckduckgo', label: 'DDGS', disabledWhenSlim: true },
	{ id: 'tavily' },
	{ id: 'staan' },
	{ id: 'jina' },
	{ id: 'bing' },
	{ id: 'exa' },
	{ id: 'perplexity' },
	{ id: 'microsoft_web_iq' },
	{ id: 'sougou' },
	{ id: 'firecrawl' },
	{ id: 'external' },
	{ id: 'yandex' },
	{ id: 'youcom' },
	{ id: 'linkup' },
	{ id: 'openserp' }
] as const;

export const WEB_LOADER_ENGINE_OPTIONS: readonly WebLoaderOption[] = [
	{ id: 'playwright', disabledWhenSlim: true },
	{ id: 'firecrawl' },
	{ id: 'tavily' },
	{ id: 'exa' },
	{ id: 'microsoft_web_iq' },
	{ id: 'external' }
] as const;

export const SEARCH_ENGINE_FIELD_SCHEMAS: Record<string, WebFieldSchema[]> = {
	perplexity_search: [
		{
			key: 'PERPLEXITY_SEARCH_API_URL',
			kind: 'text',
			id: 'perplexity-search-api-url',
			label: 'settings.admin.web.perplexitySearchApiUrl.label',
			placeholder: 'Enter Perplexity Search API URL'
		},
		{
			key: 'PERPLEXITY_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.perplexityApiKey.label',
			placeholder: 'Enter Perplexity API Key'
		}
	],
	searxng: [
		{
			key: 'SEARXNG_QUERY_URL',
			kind: 'text',
			id: 'searxng-query-url',
			label: 'settings.admin.web.searxngQueryUrl.label',
			placeholder: 'Enter Searxng Query URL',
			required: true
		},
		{
			key: 'SEARXNG_LANGUAGE',
			kind: 'text',
			id: 'searxng-language',
			label: 'settings.admin.web.searxngSearchLanguageAllEnEsDeFrEtc.label',
			placeholder: 'Enter Searxng search language',
			required: true
		}
	],
	yacy: [
		{
			key: 'YACY_QUERY_URL',
			kind: 'text',
			id: 'yacy-query-url',
			label: 'settings.admin.web.yacyInstanceUrl.label',
			placeholder: 'Enter Yacy URL (e.g. http://yacy.example.com:8090)'
		},
		{
			key: 'YACY_CREDENTIALS',
			kind: 'text',
			label: '',
			rowFields: [
				{
					key: 'YACY_USERNAME',
					kind: 'text',
					id: 'yacy-username',
					label: 'settings.admin.web.yacyUsername.label',
					placeholder: 'Enter Yacy Username',
					required: true
				},
				{
					key: 'YACY_PASSWORD',
					kind: 'sensitive',
					label: 'settings.admin.web.yacyPassword.label',
					placeholder: 'Enter Yacy Password'
				}
			]
		}
	],
	google_pse: [
		{
			key: 'GOOGLE_PSE_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.googlePseApiKey.label',
			placeholder: 'Enter Google PSE API Key'
		},
		{
			key: 'GOOGLE_PSE_ENGINE_ID',
			kind: 'text',
			id: 'google-pse-engine-id',
			label: 'settings.admin.web.googlePseEngineId.label',
			placeholder: 'Enter Google PSE Engine Id'
		}
	],
	brave: [
		{
			key: 'BRAVE_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.braveSearchApiKey.label',
			placeholder: 'Enter Brave Search API Key'
		}
	],
	brave_llm_context: [
		{
			key: 'BRAVE_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.braveSearchApiKey.label',
			placeholder: 'Enter Brave Search API Key'
		},
		{
			key: 'BRAVE_SEARCH_CONTEXT_TOKENS',
			kind: 'number',
			id: 'brave-context-tokens',
			label: 'settings.admin.web.contextTokens.label',
			placeholder: 'Max tokens to retrieve (1024-32768, default 8192)',
			min: 1024,
			max: 32768,
			step: 1024
		}
	],
	kagi: [
		{
			key: 'KAGI_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.kagiSearchApiKey.label',
			placeholder: 'Enter Kagi Search API Key'
		}
	],
	mojeek: [
		{
			key: 'MOJEEK_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.mojeekSearchApiKey.label',
			placeholder: 'Enter Mojeek Search API Key'
		}
	],
	bocha: [
		{
			key: 'BOCHA_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.bochaSearchApiKey.label',
			placeholder: 'Enter Bocha Search API Key'
		}
	],
	serpstack: [
		{
			key: 'SERPSTACK_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.serpstackApiKey.label',
			placeholder: 'Enter Serpstack API Key'
		}
	],
	serper: [
		{
			key: 'SERPER_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.serperApiKey.label',
			placeholder: 'Enter Serper API Key'
		}
	],
	serphouse: [
		{
			key: 'SERPHOUSE_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.serphouseApiKey.label',
			placeholder: 'Enter SERPHouse API Key'
		},
		{
			key: 'SERPHOUSE_DOMAIN',
			kind: 'text',
			id: 'serphouse-domain',
			label: 'settings.admin.web.serphouseDomain.label',
			placeholder: 'google.com',
			translatePlaceholder: false
		}
	],
	serply: [
		{
			key: 'SERPLY_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.serplyApiKey.label',
			placeholder: 'Enter Serply API Key'
		}
	],
	searchapi: [
		{
			key: 'SEARCHAPI_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.searchapiApiKey.label',
			placeholder: 'Enter SearchApi API Key'
		},
		{
			key: 'SEARCHAPI_ENGINE',
			kind: 'text',
			id: 'searchapi-engine',
			label: 'settings.admin.web.searchapiEngine.label',
			placeholder: 'Enter SearchApi Engine'
		}
	],
	serpapi: [
		{
			key: 'SERPAPI_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.serpapiApiKey.label',
			placeholder: 'Enter SerpApi API Key'
		},
		{
			key: 'SERPAPI_ENGINE',
			kind: 'text',
			id: 'serpapi-engine',
			label: 'settings.admin.web.serpapiEngine.label',
			placeholder: 'Enter SerpApi Engine'
		}
	],
	duckduckgo: [
		{
			key: 'DDGS_BACKEND',
			kind: 'select',
			id: 'ddgs-backend',
			label: 'settings.admin.web.ddgsBackend.label',
			options: [
				{ value: 'auto', label: 'Auto (Random)' },
				{ value: 'bing', label: 'Bing' },
				{ value: 'brave', label: 'Brave' },
				{ value: 'duckduckgo', label: 'DuckDuckGo' },
				{ value: 'google', label: 'Google' },
				{ value: 'grokipedia', label: 'Grokipedia' },
				{ value: 'mojeek', label: 'Mojeek' },
				{ value: 'wikipedia', label: 'Wikipedia' },
				{ value: 'yahoo', label: 'Yahoo' },
				{ value: 'yandex', label: 'Yandex' }
			]
		}
	],
	tavily: [
		{
			key: 'TAVILY_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.tavilyApiKey.label',
			placeholder: 'Enter Tavily API Key'
		},
		{
			key: 'TAVILY_SEARCH_DEPTH',
			kind: 'select',
			id: 'tavily-search-depth',
			label: 'settings.admin.web.tavilySearchDepth.label',
			options: [
				{ value: 'ultra-fast', label: 'Ultra-fast' },
				{ value: 'fast', label: 'Fast' },
				{ value: 'basic', label: 'Basic' },
				{ value: 'advanced', label: 'Advanced' }
			]
		}
	],
	staan: [
		{
			key: 'STAAN_API_KEY',
			kind: 'sensitive',
			label: 'Staan API Key',
			placeholder: 'Enter Staan API Key'
		},
		{
			key: 'STAAN_MARKET',
			kind: 'text',
			id: 'staan-market',
			label: 'Market',
			description: 'Region and language of the search results, e.g. en-us.',
			placeholder: 'en-us',
			translatePlaceholder: false,
			useSettingField: true
		},
		{
			key: 'STAAN_MAX_SNIPPETS',
			kind: 'number',
			id: 'staan-max-snippets',
			label: 'Max Snippets',
			description: 'Maximum extra snippets returned per result. Set to 0 to disable them.',
			min: 0,
			step: 1,
			useSettingField: true
		}
	],
	jina: [
		{
			key: 'JINA_API_BASE_URL',
			kind: 'text',
			id: 'jina-api-base-url',
			label: 'settings.admin.web.jinaApiBaseUrl.label',
			placeholder: 'Enter Jina API Base URL'
		},
		{
			key: 'JINA_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.jinaApiKey.label',
			placeholder: 'Enter Jina API Key'
		}
	],
	bing: [
		{
			key: 'BING_SEARCH_V7_ENDPOINT',
			kind: 'text',
			id: 'bing-search-v7-endpoint',
			label: 'settings.admin.web.bingSearchV7Endpoint.label',
			placeholder: 'Enter Bing Search V7 Endpoint'
		},
		{
			key: 'BING_SEARCH_V7_SUBSCRIPTION_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.bingSearchV7SubscriptionKey.label',
			placeholder: 'Enter Bing Search V7 Subscription Key'
		}
	],
	exa: [
		{
			key: 'EXA_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.exaApiKey.label',
			placeholder: 'Enter Exa API Key'
		},
		{
			key: 'EXA_MAX_CONTENT_LENGTH',
			kind: 'number',
			id: 'exa-max-content-length',
			label: 'settings.admin.web.maxContentLength.label',
			description: 'settings.admin.web.maxContentLength.description',
			placeholder: 'No limit',
			min: 1,
			step: 1,
			useSettingField: true
		}
	],
	perplexity: [
		{
			key: 'PERPLEXITY_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.perplexityApiKey.label',
			placeholder: 'Enter Perplexity API Key'
		},
		{
			key: 'PERPLEXITY_MODEL',
			kind: 'datalist',
			id: 'perplexity-model',
			datalistId: 'perplexity-model-list',
			label: 'settings.admin.web.perplexityModel.label',
			options: [
				{ value: 'sonar', label: 'Sonar' },
				{ value: 'sonar-pro', label: 'Sonar Pro' },
				{ value: 'sonar-reasoning', label: 'Sonar Reasoning' },
				{ value: 'sonar-reasoning-pro', label: 'Sonar Reasoning Pro' },
				{ value: 'sonar-deep-research', label: 'Sonar Deep Research' }
			]
		},
		{
			key: 'PERPLEXITY_SEARCH_CONTEXT_USAGE',
			kind: 'select',
			id: 'perplexity-search-context-usage',
			label: 'settings.admin.web.perplexitySearchContextUsage.label',
			options: [
				{ value: 'low', label: 'Low' },
				{ value: 'medium', label: 'Medium' },
				{ value: 'high', label: 'High' }
			]
		}
	],
	microsoft_web_iq: [
		{
			key: 'MICROSOFT_WEB_IQ_API_BASE_URL',
			kind: 'text',
			id: 'microsoft-web-iq-api-base-url',
			label: 'settings.admin.web.microsoftWebIqApiBaseUrl.label',
			placeholder: 'Enter Microsoft Web IQ API Base URL'
		},
		{
			key: 'MICROSOFT_WEB_IQ_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.microsoftWebIqApiKey.label',
			placeholder: 'Enter Microsoft Web IQ API Key'
		},
		{
			key: 'MICROSOFT_WEB_IQ_LANGUAGE',
			kind: 'text',
			id: 'microsoft-web-iq-language',
			label: 'settings.admin.web.language.label',
			placeholder: 'Enter language'
		}
	],
	sougou: [
		{
			key: 'SOUGOU_API_SID',
			kind: 'sensitive',
			label: 'settings.admin.web.sougouSearchApiSid.label',
			placeholder: 'Enter Sougou Search API sID'
		},
		{
			key: 'SOUGOU_API_SK',
			kind: 'sensitive',
			label: 'settings.admin.web.sougouSearchApiSk.label',
			placeholder: 'Enter Sougou Search API SK'
		}
	],
	firecrawl: [
		{
			key: 'FIRECRAWL_API_BASE_URL',
			kind: 'text',
			id: 'firecrawl-api-base-url',
			label: 'settings.admin.web.firecrawlApiBaseUrl.label',
			placeholder: 'Enter Firecrawl API Base URL'
		},
		{
			key: 'FIRECRAWL_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.firecrawlApiKey.label',
			placeholder: 'Enter Firecrawl API Key'
		},
		{
			key: 'FIRECRAWL_TIMEOUT',
			kind: 'number',
			id: 'firecrawl-timeout',
			label: 'settings.admin.web.firecrawlTimeoutS.label',
			placeholder: 'Enter Firecrawl Timeout'
		}
	],
	external: [
		{
			key: 'EXTERNAL_WEB_SEARCH_URL',
			kind: 'text',
			id: 'external-web-search-url',
			label: 'settings.admin.web.externalWebSearchUrl.label',
			placeholder: 'Enter External Web Search URL'
		},
		{
			key: 'EXTERNAL_WEB_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.externalWebSearchApiKey.label',
			placeholder: 'Enter External Web Search API Key'
		}
	],
	yandex: [
		{
			key: 'YANDEX_WEB_SEARCH_URL',
			kind: 'text',
			id: 'yandex-web-search-url',
			label: 'settings.admin.web.yandexWebSearchUrl.label',
			placeholder: 'Enter Yandex Web Search URL'
		},
		{
			key: 'YANDEX_WEB_SEARCH_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.yandexWebSearchApiKey.label',
			placeholder: 'Enter Yandex Web Search API Key'
		},
		{
			key: 'YANDEX_WEB_SEARCH_CONFIG',
			kind: 'textarea',
			label: 'settings.admin.web.yandexWebSearchConfig.label',
			tooltip:
				'Leave empty to use the default config, or enter a valid json (see https://yandex.cloud/en/docs/search-api/api-ref/WebSearch/search#yandex.cloud.searchapi.v2.WebSearchRequest)',
			placeholder:
				'Leave empty to use the default config, or enter a valid json (see https://yandex.cloud/en/docs/search-api/api-ref/WebSearch/search#yandex.cloud.searchapi.v2.WebSearchRequest)'
		}
	],
	youcom: [
		{
			key: 'YOUCOM_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.youComApiKey.label',
			placeholder: 'Enter You.com API Key'
		}
	],
	linkup: [
		{
			key: 'LINKUP_API_KEY',
			kind: 'sensitive',
			label: 'settings.admin.web.linkupApiKey.label',
			placeholder: 'Enter Linkup API Key'
		},
		{
			key: 'LINKUP_SEARCH_PARAMS',
			kind: 'textarea',
			label: 'settings.admin.web.parameters.label',
			placeholder: '{\n  "depth": "standard",\n  "outputType": "sourcedAnswer"\n}',
			translatePlaceholder: false
		}
	],
	openserp: [
		{
			key: 'OPENSERP_BASE_URL',
			kind: 'text',
			id: 'openserp-base-url',
			label: 'settings.admin.web.openserpUrl.label',
			placeholder: 'Enter OpenSERP Base URL',
			required: true
		}
	]
};

export const WEB_LOADER_FIELD_SCHEMAS: Record<string, WebLoaderSchema> = {
	'': {
		includeDefaultControls: true,
		fields: []
	},
	safe_web: {
		includeDefaultControls: true,
		fields: []
	},
	exa: {
		includeDefaultControls: true,
		sharedKeyNoticeWhenSearchEngine: {
			engine: 'exa',
			message: 'Exa search and web loading share the API key configured above.'
		},
		fields: [
			{
				key: 'EXA_API_KEY',
				kind: 'sensitive',
				label: 'settings.admin.web.exaApiKey.label',
				placeholder: 'Enter Exa API Key',
				useSettingField: true,
				hideWhenSearchEngine: 'exa'
			}
		]
	},
	playwright: {
		fields: [
			{
				key: 'PLAYWRIGHT_WS_URL',
				kind: 'text',
				id: 'playwright-ws-url',
				label: 'settings.admin.web.playwrightWebsocketUrl.label',
				placeholder: 'Enter Playwright WebSocket URL'
			},
			{
				key: 'PLAYWRIGHT_TIMEOUT',
				kind: 'text',
				id: 'playwright-timeout',
				label: 'settings.admin.web.playwrightTimeoutMs.label',
				placeholder: 'Enter Playwright Timeout'
			}
		]
	},
	firecrawl: {
		hideAllWhenSearchEngine: 'firecrawl',
		fields: [
			{
				key: 'FIRECRAWL_API_BASE_URL',
				kind: 'text',
				id: 'web-loader-firecrawl-api-base-url',
				label: 'settings.admin.web.firecrawlApiBaseUrl.label',
				placeholder: 'Enter Firecrawl API Base URL'
			},
			{
				key: 'FIRECRAWL_API_KEY',
				kind: 'sensitive',
				label: 'settings.admin.web.firecrawlApiKey.label',
				placeholder: 'Enter Firecrawl API Key'
			}
		]
	},
	tavily: {
		fields: [
			{
				key: 'TAVILY_EXTRACT_DEPTH',
				kind: 'text',
				id: 'tavily-extract-depth',
				label: 'settings.admin.web.tavilyExtractDepth.label',
				placeholder: 'Enter Tavily Extract Depth'
			},
			{
				key: 'TAVILY_API_KEY',
				kind: 'sensitive',
				label: 'settings.admin.web.tavilyApiKey.label',
				placeholder: 'Enter Tavily API Key',
				hideWhenSearchEngine: 'tavily'
			}
		]
	},
	microsoft_web_iq: {
		hideAllWhenSearchEngine: 'microsoft_web_iq',
		fields: [
			{
				key: 'MICROSOFT_WEB_IQ_API_BASE_URL',
				kind: 'text',
				id: 'web-loader-microsoft-web-iq-api-base-url',
				label: 'settings.admin.web.microsoftWebIqApiBaseUrl.label',
				placeholder: 'Enter Microsoft Web IQ API Base URL'
			},
			{
				key: 'MICROSOFT_WEB_IQ_API_KEY',
				kind: 'sensitive',
				label: 'settings.admin.web.microsoftWebIqApiKey.label',
				placeholder: 'Enter Microsoft Web IQ API Key'
			},
			{
				key: 'MICROSOFT_WEB_IQ_LANGUAGE',
				kind: 'text',
				id: 'web-loader-microsoft-web-iq-language',
				label: 'settings.admin.web.language.label',
				placeholder: 'Enter language'
			}
		]
	},
	external: {
		fields: [
			{
				key: 'EXTERNAL_WEB_LOADER_URL',
				kind: 'text',
				id: 'external-web-loader-url',
				label: 'settings.admin.web.externalWebLoaderUrl.label',
				placeholder: 'Enter External Web Loader URL'
			},
			{
				key: 'EXTERNAL_WEB_LOADER_API_KEY',
				kind: 'sensitive',
				label: 'settings.admin.web.externalWebLoaderApiKey.label',
				placeholder: 'Enter External Web Loader API Key'
			}
		]
	}
};

export function isFieldHiddenBySearchEngine(
	field: WebFieldSchema,
	enableWebSearch: boolean,
	searchEngine: string
): boolean {
	return Boolean(enableWebSearch && field.hideWhenSearchEngine && searchEngine === field.hideWhenSearchEngine);
}
