"""Retrieval configuration and operations."""

from __future__ import annotations

import os
from weai.env import (
    USE_SLIM,
    BASE_DIR,
    DATA_DIR,
    DATABASE_URL,
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_DB_MIGRATIONS,
    ENV,
    FRONTEND_DIR,
    FRONTEND_BUILD_DIR,
    OFFLINE_MODE,
    WEAI_DIR,
    REDIS_KEY_PREFIX,
    REDIS_SENTINEL_HOSTS,
    REDIS_SENTINEL_PORT,
    REDIS_URL,
    WEAI_AUTH,
    WEAI_FAVICON_URL,
    WEAI_NAME,
    log,
)
from weai.utils.json_codec import JSONCodec

from weai.config.paths_storage import CACHE_DIR
from weai.config.providers import OPENAI_API_BASE_URL, OPENAI_API_KEY


ENABLE_GOOGLE_DRIVE_INTEGRATION = os.getenv('ENABLE_GOOGLE_DRIVE_INTEGRATION', 'False').lower() == 'true'


GOOGLE_DRIVE_CLIENT_ID = os.getenv('GOOGLE_DRIVE_CLIENT_ID', '')


GOOGLE_DRIVE_API_KEY = os.getenv('GOOGLE_DRIVE_API_KEY', '')


GOOGLE_DRIVE_APP_ID = os.getenv('GOOGLE_DRIVE_APP_ID', '')


ENABLE_GOOGLE_WORKSPACE_CLI = os.getenv('ENABLE_GOOGLE_WORKSPACE_CLI', 'False').lower() == 'true'


GOOGLE_WORKSPACE_SCOPE_PROFILE = os.getenv('GOOGLE_WORKSPACE_SCOPE_PROFILE', '').strip().lower()


GOOGLE_WORKSPACE_CLI_SERVICES_DEFAULT = {
    cli: {'enable': True, 'access_grants': []}
    for cli in ('gdrive', 'gdocs', 'gsheets', 'gslides', 'gmail')
}


CONTENT_EXTRACTION_ENGINE = os.getenv('CONTENT_EXTRACTION_ENGINE', '').lower()


content_extraction_supported_media_mime_types = os.getenv('CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES')


CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES = (
    [mime_type.strip() for mime_type in content_extraction_supported_media_mime_types.split(',') if mime_type.strip()]
    if content_extraction_supported_media_mime_types is not None
    else None
)


DATALAB_MARKER_API_KEY = os.getenv('DATALAB_MARKER_API_KEY', '')


DATALAB_MARKER_API_BASE_URL = os.getenv('DATALAB_MARKER_API_BASE_URL', '')


DATALAB_MARKER_ADDITIONAL_CONFIG = os.getenv('DATALAB_MARKER_ADDITIONAL_CONFIG', '')


DATALAB_MARKER_USE_LLM = os.getenv('DATALAB_MARKER_USE_LLM', 'false').lower() == 'true'


DATALAB_MARKER_SKIP_CACHE = os.getenv('DATALAB_MARKER_SKIP_CACHE', 'false').lower() == 'true'


DATALAB_MARKER_FORCE_OCR = os.getenv('DATALAB_MARKER_FORCE_OCR', 'false').lower() == 'true'


DATALAB_MARKER_PAGINATE = os.getenv('DATALAB_MARKER_PAGINATE', 'false').lower() == 'true'


DATALAB_MARKER_STRIP_EXISTING_OCR = os.getenv('DATALAB_MARKER_STRIP_EXISTING_OCR', 'false').lower() == 'true'


DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION = (
    os.getenv('DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION', 'false').lower() == 'true'
)


DATALAB_MARKER_FORMAT_LINES = os.getenv('DATALAB_MARKER_FORMAT_LINES', 'false').lower() == 'true'


DATALAB_MARKER_OUTPUT_FORMAT = os.getenv('DATALAB_MARKER_OUTPUT_FORMAT', 'markdown')


MINERU_API_MODE = os.getenv('MINERU_API_MODE', 'local')


MINERU_API_URL = os.getenv('MINERU_API_URL', 'http://localhost:8000')


MINERU_API_TIMEOUT = os.getenv('MINERU_API_TIMEOUT', '300')


MINERU_API_KEY = os.getenv('MINERU_API_KEY', '')


mineru_params = os.getenv('MINERU_PARAMS', '')


try:
    mineru_params = JSONCodec.loads(mineru_params)
except JSONCodec.JSONDecodeError:
    mineru_params = {}


MINERU_PARAMS = mineru_params


MINERU_FILE_EXTENSIONS = [ext.strip() for ext in os.getenv('MINERU_FILE_EXTENSIONS', 'pdf').split(',') if ext.strip()]


EXTERNAL_DOCUMENT_LOADER_URL = os.getenv('EXTERNAL_DOCUMENT_LOADER_URL', '')


EXTERNAL_DOCUMENT_LOADER_API_KEY = os.getenv('EXTERNAL_DOCUMENT_LOADER_API_KEY', '')


external_document_loader_headers = os.getenv('EXTERNAL_DOCUMENT_LOADER_HEADERS', '')


try:
    external_document_loader_headers = JSONCodec.loads(external_document_loader_headers)
except JSONCodec.JSONDecodeError:
    external_document_loader_headers = {}


if not isinstance(external_document_loader_headers, dict):
    external_document_loader_headers = {}


EXTERNAL_DOCUMENT_LOADER_HEADERS = external_document_loader_headers


TIKA_SERVER_URL = os.getenv('TIKA_SERVER_URL', 'http://tika:9998')


TIKA_SERVER_VERSION = os.getenv('TIKA_SERVER_VERSION', '3')


DOCLING_SERVER_URL = os.getenv('DOCLING_SERVER_URL', 'http://docling:5001')


DOCLING_API_KEY = os.getenv('DOCLING_API_KEY', '')


docling_params = os.getenv('DOCLING_PARAMS', '')


try:
    docling_params = JSONCodec.loads(docling_params)
except JSONCodec.JSONDecodeError:
    docling_params = {}


DOCLING_PARAMS = docling_params


DOCUMENT_INTELLIGENCE_ENDPOINT = os.getenv('DOCUMENT_INTELLIGENCE_ENDPOINT', '')


DOCUMENT_INTELLIGENCE_KEY = os.getenv('DOCUMENT_INTELLIGENCE_KEY', '')


DOCUMENT_INTELLIGENCE_MODEL = os.getenv('DOCUMENT_INTELLIGENCE_MODEL', 'prebuilt-layout')


MISTRAL_OCR_API_BASE_URL = os.getenv('MISTRAL_OCR_API_BASE_URL', 'https://api.mistral.ai/v1')


MISTRAL_OCR_API_KEY = os.getenv('MISTRAL_OCR_API_KEY', '')


MISTRAL_OCR_USE_BASE64 = os.getenv('MISTRAL_OCR_USE_BASE64', 'False').lower() == 'true'


mistral_ocr_params = os.getenv('MISTRAL_OCR_PARAMS', '')


try:
    mistral_ocr_params = JSONCodec.loads(mistral_ocr_params)
except JSONCodec.JSONDecodeError:
    mistral_ocr_params = {}


if not isinstance(mistral_ocr_params, dict):
    mistral_ocr_params = {}


MISTRAL_OCR_PARAMS = mistral_ocr_params


PADDLEOCR_VL_BASE_URL = os.getenv('PADDLEOCR_VL_BASE_URL', 'http://localhost:8080')


PADDLEOCR_VL_TOKEN = os.getenv('PADDLEOCR_VL_TOKEN', '')


BYPASS_EMBEDDING_AND_RETRIEVAL = os.getenv('BYPASS_EMBEDDING_AND_RETRIEVAL', 'False').lower() == 'true'


RAG_TOP_K = int(os.getenv('RAG_TOP_K', '3'))


RAG_TOP_K_RERANKER = int(os.getenv('RAG_TOP_K_RERANKER', '3'))


RAG_RELEVANCE_THRESHOLD = float(os.getenv('RAG_RELEVANCE_THRESHOLD', '0.0'))


RAG_HYBRID_BM25_WEIGHT = float(os.getenv('RAG_HYBRID_BM25_WEIGHT', '0.5'))


ENABLE_RAG_HYBRID_SEARCH = os.getenv('ENABLE_RAG_HYBRID_SEARCH', '').lower() == 'true'


ENABLE_RAG_HYBRID_SEARCH_ENRICHED_TEXTS = (
    os.getenv('ENABLE_RAG_HYBRID_SEARCH_ENRICHED_TEXTS', 'False').lower() == 'true'
)


RAG_FULL_CONTEXT = os.getenv('RAG_FULL_CONTEXT', 'False').lower() == 'true'


RAG_FILE_MAX_COUNT = int(os.getenv('RAG_FILE_MAX_COUNT')) if os.getenv('RAG_FILE_MAX_COUNT') else None


KNOWLEDGE_MAX_UPLOAD_COUNT = (
    int(os.getenv('KNOWLEDGE_MAX_UPLOAD_COUNT')) if os.getenv('KNOWLEDGE_MAX_UPLOAD_COUNT') else None
)


KNOWLEDGE_MAX_FILE_COUNT = int(os.getenv('KNOWLEDGE_MAX_FILE_COUNT')) if os.getenv('KNOWLEDGE_MAX_FILE_COUNT') else None


KNOWLEDGE_MAX_FILE_SIZE = int(os.getenv('KNOWLEDGE_MAX_FILE_SIZE')) if os.getenv('KNOWLEDGE_MAX_FILE_SIZE') else None


if KNOWLEDGE_MAX_UPLOAD_COUNT is not None and KNOWLEDGE_MAX_UPLOAD_COUNT <= 0:
    raise ValueError('KNOWLEDGE_MAX_UPLOAD_COUNT must be a positive integer or unset')


if KNOWLEDGE_MAX_FILE_COUNT is not None and KNOWLEDGE_MAX_FILE_COUNT <= 0:
    raise ValueError('KNOWLEDGE_MAX_FILE_COUNT must be a positive integer or unset')


if KNOWLEDGE_MAX_FILE_SIZE is not None and KNOWLEDGE_MAX_FILE_SIZE <= 0:
    raise ValueError('KNOWLEDGE_MAX_FILE_SIZE must be a positive integer or unset')


RAG_FILE_MAX_SIZE = int(os.getenv('RAG_FILE_MAX_SIZE')) if os.getenv('RAG_FILE_MAX_SIZE') else None


ENABLE_KNOWLEDGE_FILE_RETENTION = os.getenv('ENABLE_KNOWLEDGE_FILE_RETENTION', 'False').lower() == 'true'


RAG_FILE_CONTENT_SEARCH_MAX_CHARS = int(os.getenv('RAG_FILE_CONTENT_SEARCH_MAX_CHARS', str(64 * 1024 * 1024)))


FILE_IMAGE_COMPRESSION_WIDTH = (
    int(os.getenv('FILE_IMAGE_COMPRESSION_WIDTH')) if os.getenv('FILE_IMAGE_COMPRESSION_WIDTH') else None
)


FILE_IMAGE_COMPRESSION_HEIGHT = (
    int(os.getenv('FILE_IMAGE_COMPRESSION_HEIGHT')) if os.getenv('FILE_IMAGE_COMPRESSION_HEIGHT') else None
)


RAG_ALLOWED_FILE_EXTENSIONS = [
    ext.strip() for ext in os.getenv('RAG_ALLOWED_FILE_EXTENSIONS', '').split(',') if ext.strip()
]


RAG_EMBEDDING_ENGINE = os.getenv('RAG_EMBEDDING_ENGINE', '')


PDF_EXTRACT_IMAGES = os.getenv('PDF_EXTRACT_IMAGES', 'False').lower() == 'true'


PDF_LOADER_MODE = os.getenv('PDF_LOADER_MODE', 'page')


RAG_EMBEDDING_MODEL = os.getenv('RAG_EMBEDDING_MODEL', 'sentence-transformers/all-MiniLM-L6-v2')


log.info('Embedding model set: %s', RAG_EMBEDDING_MODEL)


RAG_TOKENIZER_MODEL = os.getenv('RAG_TOKENIZER_MODEL', '')


RAG_EMBEDDING_MODEL_AUTO_UPDATE = (
    not OFFLINE_MODE and os.getenv('RAG_EMBEDDING_MODEL_AUTO_UPDATE', 'True').lower() == 'true'
)


RAG_EMBEDDING_MODEL_TRUST_REMOTE_CODE = os.getenv('RAG_EMBEDDING_MODEL_TRUST_REMOTE_CODE', 'True').lower() == 'true'


RAG_EMBEDDING_BATCH_SIZE = int(
    os.getenv('RAG_EMBEDDING_BATCH_SIZE') or os.getenv('RAG_EMBEDDING_OPENAI_BATCH_SIZE', '1')
)


ENABLE_ASYNC_EMBEDDING = os.getenv('ENABLE_ASYNC_EMBEDDING', 'True').lower() == 'true'


RAG_EMBEDDING_CONCURRENT_REQUESTS = int(os.getenv('RAG_EMBEDDING_CONCURRENT_REQUESTS', '0'))


RAG_EMBEDDING_QUERY_PREFIX = os.getenv('RAG_EMBEDDING_QUERY_PREFIX', None)


RAG_EMBEDDING_CONTENT_PREFIX = os.getenv('RAG_EMBEDDING_CONTENT_PREFIX', None)


RAG_EMBEDDING_PREFIX_FIELD_NAME = os.getenv('RAG_EMBEDDING_PREFIX_FIELD_NAME', None)


RAG_RERANKING_ENGINE = os.getenv('RAG_RERANKING_ENGINE', '')


RAG_RERANKING_MODEL = os.getenv('RAG_RERANKING_MODEL', '')


if RAG_RERANKING_MODEL != '':
    log.info('Reranking model set: %s', RAG_RERANKING_MODEL)


RAG_RERANKING_MODEL_AUTO_UPDATE = (
    not OFFLINE_MODE and os.getenv('RAG_RERANKING_MODEL_AUTO_UPDATE', 'True').lower() == 'true'
)


RAG_RERANKING_MODEL_TRUST_REMOTE_CODE = os.getenv('RAG_RERANKING_MODEL_TRUST_REMOTE_CODE', 'True').lower() == 'true'


RAG_RERANKING_BATCH_SIZE = int(os.getenv('RAG_RERANKING_BATCH_SIZE', '32'))


RAG_EXTERNAL_RERANKER_URL = os.getenv('RAG_EXTERNAL_RERANKER_URL', '')


RAG_EXTERNAL_RERANKER_API_KEY = os.getenv('RAG_EXTERNAL_RERANKER_API_KEY', '')


RAG_EXTERNAL_RERANKER_TIMEOUT = os.getenv('RAG_EXTERNAL_RERANKER_TIMEOUT', '')


RAG_TEXT_SPLITTER = os.getenv('RAG_TEXT_SPLITTER', '')


ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER = os.getenv('ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER', 'True').lower() == 'true'


TIKTOKEN_CACHE_DIR = os.getenv('TIKTOKEN_CACHE_DIR', f'{CACHE_DIR}/tiktoken')


TIKTOKEN_ENCODING_NAME = os.getenv('TIKTOKEN_ENCODING_NAME', 'cl100k_base')


CHUNK_SIZE = int(os.getenv('CHUNK_SIZE', '1000'))


CHUNK_MIN_SIZE_TARGET = int(os.getenv('CHUNK_MIN_SIZE_TARGET', '0'))


CHUNK_OVERLAP = int(os.getenv('CHUNK_OVERLAP', '100'))


RAG_OPENAI_API_BASE_URL = os.getenv('RAG_OPENAI_API_BASE_URL', OPENAI_API_BASE_URL)


RAG_OPENAI_API_KEY = os.getenv('RAG_OPENAI_API_KEY', OPENAI_API_KEY)


RAG_AZURE_OPENAI_BASE_URL = os.getenv('RAG_AZURE_OPENAI_BASE_URL', '')


RAG_AZURE_OPENAI_API_KEY = os.getenv('RAG_AZURE_OPENAI_API_KEY', '')


RAG_AZURE_OPENAI_API_VERSION = os.getenv('RAG_AZURE_OPENAI_API_VERSION', '')


ENABLE_LOCAL_WEB_FETCH = (
    os.getenv(
        'ENABLE_LOCAL_WEB_FETCH',
        os.getenv('ENABLE_RAG_LOCAL_WEB_FETCH', 'False'),
    ).lower()
    == 'true'
)


ENABLE_RAG_LOCAL_WEB_FETCH = ENABLE_LOCAL_WEB_FETCH


DEFAULT_WEB_FETCH_FILTER_LIST = [
    '!169.254.169.254',
    '!fd00:ec2::254',
    '!metadata.google.internal',
    '!metadata.azure.com',
    '!100.100.100.200',
    '!168.63.129.16',  # Azure platform channel, reachable from every Azure VM
    '!192.88.99.0/24',  # 6to4 relay anycast, deprecated by RFC 7526
    '!224.0.0.0/4',  # IPv4 multicast
    '!::ffff:0:0:0/96',  # IPv4-translated (SIIT, RFC 2765), never routed
    '!64:ff9b:1::/48',  # NAT64 local-use prefix, RFC 8215, not a public destination
    '!100:0:0:1::/64',  # dummy prefix, RFC 9780
    '!2001:1::1',  # PCP anycast, RFC 7723, answered by the local network's own edge device
    '!2001:1::2',  # TURN anycast, RFC 8155, likewise
    '!2001:20::/28',  # ORCHIDv2, RFC 7343, never routed
    '!2001:30::/28',  # DRIP, RFC 9374, never routed
    '!5f00::/16',  # SRv6 SIDs, RFC 9602, internal to one segment routing domain
    '!fec0::/10',  # IPv6 site-local, deprecated by RFC 3879
    '!ff00::/8',  # IPv6 multicast
]


web_fetch_filter_list = os.getenv('WEB_FETCH_FILTER_LIST', '')


if web_fetch_filter_list == '':
    web_fetch_filter_list = []
else:
    web_fetch_filter_list = [item.strip() for item in web_fetch_filter_list.split(',') if item.strip()]


WEB_FETCH_FILTER_LIST = list(set(DEFAULT_WEB_FETCH_FILTER_LIST + web_fetch_filter_list))


YOUTUBE_LOADER_LANGUAGE = os.getenv('YOUTUBE_LOADER_LANGUAGE', 'en').split(',')


YOUTUBE_LOADER_PROXY_URL = os.getenv('YOUTUBE_LOADER_PROXY_URL', '')


ENABLE_WEB_SEARCH = os.getenv('ENABLE_WEB_SEARCH', 'False').lower() == 'true'


ENABLE_WEB_SEARCH_CONFIRMATION = os.getenv('ENABLE_WEB_SEARCH_CONFIRMATION', 'False').lower() == 'true'


WEB_SEARCH_CONFIRMATION_CONTENT = os.getenv(
    'WEB_SEARCH_CONFIRMATION_CONTENT',
    'Your query will be sent to the configured web search provider.',
)


WEB_SEARCH_ENGINE = os.getenv('WEB_SEARCH_ENGINE', '')


BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL = (
    os.getenv('BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL', 'False').lower() == 'true'
)


BYPASS_WEB_SEARCH_WEB_LOADER = os.getenv('BYPASS_WEB_SEARCH_WEB_LOADER', 'False').lower() == 'true'


WEB_SEARCH_RESULT_COUNT = int(os.getenv('WEB_SEARCH_RESULT_COUNT', '3'))


try:
    web_search_domain_filter_list = JSONCodec.loads(os.getenv('WEB_SEARCH_DOMAIN_FILTER_LIST', '[]'))
except Exception as e:
    web_search_domain_filter_list = [
        # "wikipedia.com",
        # "wikimedia.org",
        # "wikidata.org",
        # "!stackoverflow.com",
    ]


WEB_SEARCH_DOMAIN_FILTER_LIST = web_search_domain_filter_list


WEB_SEARCH_CONCURRENT_REQUESTS = int(os.getenv('WEB_SEARCH_CONCURRENT_REQUESTS', '0'))


WEB_FETCH_MAX_CONTENT_LENGTH = (
    int(os.getenv('WEB_FETCH_MAX_CONTENT_LENGTH')) if os.getenv('WEB_FETCH_MAX_CONTENT_LENGTH') else None
)


WEB_LOADER_ENGINE = os.getenv('WEB_LOADER_ENGINE', '')


WEB_LOADER_CONCURRENT_REQUESTS = int(os.getenv('WEB_LOADER_CONCURRENT_REQUESTS', '10'))


WEB_LOADER_TIMEOUT = os.getenv('WEB_LOADER_TIMEOUT', '')


ENABLE_WEB_LOADER_SSL_VERIFICATION = os.getenv('ENABLE_WEB_LOADER_SSL_VERIFICATION', 'True').lower() == 'true'


WEB_SEARCH_TRUST_ENV = os.getenv('WEB_SEARCH_TRUST_ENV', 'True').lower() == 'true'


SEARXNG_QUERY_URL = os.getenv('SEARXNG_QUERY_URL', '')


OPENSERP_BASE_URL = os.getenv('OPENSERP_BASE_URL', 'http://localhost:7000')


SEARXNG_LANGUAGE = os.getenv('SEARXNG_LANGUAGE', 'all')


YACY_QUERY_URL = os.getenv('YACY_QUERY_URL', '')


YACY_USERNAME = os.getenv('YACY_USERNAME', '')


YACY_PASSWORD = os.getenv('YACY_PASSWORD', '')


GOOGLE_PSE_API_KEY = os.getenv('GOOGLE_PSE_API_KEY', '')


GOOGLE_PSE_ENGINE_ID = os.getenv('GOOGLE_PSE_ENGINE_ID', '')


BRAVE_SEARCH_API_KEY = os.getenv('BRAVE_SEARCH_API_KEY', '')


BRAVE_SEARCH_CONTEXT_TOKENS = int(os.getenv('BRAVE_SEARCH_CONTEXT_TOKENS', '8192'))


KAGI_SEARCH_API_KEY = os.getenv('KAGI_SEARCH_API_KEY', '')


MOJEEK_SEARCH_API_KEY = os.getenv('MOJEEK_SEARCH_API_KEY', '')


BOCHA_SEARCH_API_KEY = os.getenv('BOCHA_SEARCH_API_KEY', '')


SERPSTACK_API_KEY = os.getenv('SERPSTACK_API_KEY', '')


SERPSTACK_HTTPS = os.getenv('SERPSTACK_HTTPS', 'True').lower() == 'true'


SERPER_API_KEY = os.getenv('SERPER_API_KEY', '')


SERPLY_API_KEY = os.getenv('SERPLY_API_KEY', '')


SERPHOUSE_API_KEY = os.getenv('SERPHOUSE_API_KEY', '')


SERPHOUSE_DOMAIN = os.getenv('SERPHOUSE_DOMAIN', 'google.com')


DDGS_BACKEND = os.getenv('DDGS_BACKEND', 'auto')


JINA_API_KEY = os.getenv('JINA_API_KEY', '')


JINA_API_BASE_URL = os.getenv('JINA_API_BASE_URL', '')


SEARCHAPI_API_KEY = os.getenv('SEARCHAPI_API_KEY', '')


SEARCHAPI_ENGINE = os.getenv('SEARCHAPI_ENGINE', '')


SERPAPI_API_KEY = os.getenv('SERPAPI_API_KEY', '')


SERPAPI_ENGINE = os.getenv('SERPAPI_ENGINE', '')


BING_SEARCH_V7_ENDPOINT = os.getenv('BING_SEARCH_V7_ENDPOINT', 'https://api.bing.microsoft.com/v7.0/search')


BING_SEARCH_V7_SUBSCRIPTION_KEY = os.getenv('BING_SEARCH_V7_SUBSCRIPTION_KEY', '')


AZURE_AI_SEARCH_API_KEY = os.getenv('AZURE_AI_SEARCH_API_KEY', '')


AZURE_AI_SEARCH_ENDPOINT = os.getenv('AZURE_AI_SEARCH_ENDPOINT', '')


AZURE_AI_SEARCH_INDEX_NAME = os.getenv('AZURE_AI_SEARCH_INDEX_NAME', '')


EXA_API_KEY = os.getenv('EXA_API_KEY', '')


EXA_MAX_CONTENT_LENGTH = int(os.environ['EXA_MAX_CONTENT_LENGTH']) if os.getenv('EXA_MAX_CONTENT_LENGTH') else None


if EXA_MAX_CONTENT_LENGTH is not None and EXA_MAX_CONTENT_LENGTH <= 0:
    raise ValueError('EXA_MAX_CONTENT_LENGTH must be a positive integer or unset')


PERPLEXITY_API_KEY = os.getenv('PERPLEXITY_API_KEY', '')


PERPLEXITY_MODEL = os.getenv('PERPLEXITY_MODEL', 'sonar')


PERPLEXITY_SEARCH_CONTEXT_USAGE = os.getenv('PERPLEXITY_SEARCH_CONTEXT_USAGE', 'medium')


PERPLEXITY_SEARCH_API_URL = os.getenv('PERPLEXITY_SEARCH_API_URL', 'https://api.perplexity.ai/search')


MICROSOFT_WEB_IQ_API_BASE_URL = os.getenv('MICROSOFT_WEB_IQ_API_BASE_URL', 'https://api.microsoft.ai/v3')


MICROSOFT_WEB_IQ_API_KEY = os.getenv('MICROSOFT_WEB_IQ_API_KEY', '')


MICROSOFT_WEB_IQ_LANGUAGE = os.getenv('MICROSOFT_WEB_IQ_LANGUAGE', 'en')


SOUGOU_API_SID = os.getenv('SOUGOU_API_SID', '')


SOUGOU_API_SK = os.getenv('SOUGOU_API_SK', '')


TAVILY_API_KEY = os.getenv('TAVILY_API_KEY', '')


TAVILY_EXTRACT_DEPTH = os.getenv('TAVILY_EXTRACT_DEPTH', 'basic')


TAVILY_SEARCH_DEPTH = os.getenv('TAVILY_SEARCH_DEPTH', 'basic')


STAAN_API_KEY = os.getenv('STAAN_API_KEY', '')


STAAN_MARKET = os.getenv('STAAN_MARKET', 'en-us')


STAAN_MAX_SNIPPETS = int(os.getenv('STAAN_MAX_SNIPPETS', '0'))


PLAYWRIGHT_WS_URL = os.getenv('PLAYWRIGHT_WS_URL', '')


PLAYWRIGHT_TIMEOUT = int(os.getenv('PLAYWRIGHT_TIMEOUT', '10000'))


FIRECRAWL_API_KEY = os.getenv('FIRECRAWL_API_KEY', '')


FIRECRAWL_API_BASE_URL = os.getenv('FIRECRAWL_API_BASE_URL', 'https://api.firecrawl.dev')


FIRECRAWL_TIMEOUT = os.getenv('FIRECRAWL_TIMEOUT', '')


EXTERNAL_WEB_SEARCH_URL = os.getenv('EXTERNAL_WEB_SEARCH_URL', '')


EXTERNAL_WEB_SEARCH_API_KEY = os.getenv('EXTERNAL_WEB_SEARCH_API_KEY', '')


EXTERNAL_WEB_LOADER_URL = os.getenv('EXTERNAL_WEB_LOADER_URL', '')


EXTERNAL_WEB_LOADER_API_KEY = os.getenv('EXTERNAL_WEB_LOADER_API_KEY', '')


YANDEX_WEB_SEARCH_URL = os.getenv('YANDEX_WEB_SEARCH_URL', '')


YANDEX_WEB_SEARCH_API_KEY = os.getenv('YANDEX_WEB_SEARCH_API_KEY', '')


YANDEX_WEB_SEARCH_CONFIG = os.getenv('YANDEX_WEB_SEARCH_CONFIG', '')


YOUCOM_API_KEY = os.getenv('YOUCOM_API_KEY', os.getenv('YDC_API_KEY', ''))


LINKUP_API_KEY = os.getenv('LINKUP_API_KEY', '')


linkup_search_params = os.getenv('LINKUP_SEARCH_PARAMS', '')


try:
    linkup_search_params = JSONCodec.loads(linkup_search_params)
except JSONCodec.JSONDecodeError:
    linkup_search_params = {}


LINKUP_SEARCH_PARAMS = linkup_search_params
