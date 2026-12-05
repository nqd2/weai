export function serializeDocumentsConfig(RAGConfig: Record<string, any>) {
	return {
		...RAGConfig,
		// Convert null (from cleared number inputs) to empty string so the backend
		// can distinguish "clear this field" from "don't change this field"
		FILE_MAX_SIZE: RAGConfig.FILE_MAX_SIZE ?? '',
		FILE_MAX_COUNT: RAGConfig.FILE_MAX_COUNT ?? '',
		KNOWLEDGE_MAX_UPLOAD_COUNT: RAGConfig.KNOWLEDGE_MAX_UPLOAD_COUNT ?? '',
		KNOWLEDGE_MAX_FILE_COUNT: RAGConfig.KNOWLEDGE_MAX_FILE_COUNT ?? '',
		KNOWLEDGE_MAX_FILE_SIZE: RAGConfig.KNOWLEDGE_MAX_FILE_SIZE ?? '',
		FILE_IMAGE_COMPRESSION_WIDTH: RAGConfig.FILE_IMAGE_COMPRESSION_WIDTH ?? '',
		FILE_IMAGE_COMPRESSION_HEIGHT: RAGConfig.FILE_IMAGE_COMPRESSION_HEIGHT ?? '',
		ALLOWED_FILE_EXTENSIONS: RAGConfig.ALLOWED_FILE_EXTENSIONS.split(',')
			.map((ext) => ext.trim())
			.filter((ext) => ext !== ''),
		DOCLING_PARAMS:
			typeof RAGConfig.DOCLING_PARAMS === 'string' && RAGConfig.DOCLING_PARAMS.trim() !== ''
				? JSON.parse(RAGConfig.DOCLING_PARAMS)
				: {},
		EXTERNAL_DOCUMENT_LOADER_HEADERS:
			typeof RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS === 'string' &&
			RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS.trim() !== ''
				? JSON.parse(RAGConfig.EXTERNAL_DOCUMENT_LOADER_HEADERS)
				: {},
		CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES:
			RAGConfig.CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES === null
				? undefined
				: RAGConfig.CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES.split(',')
						.map((mimeType: string) => mimeType.trim())
						.filter((mimeType: string) => mimeType !== ''),
		MISTRAL_OCR_PARAMS:
			typeof RAGConfig.MISTRAL_OCR_PARAMS === 'string' && RAGConfig.MISTRAL_OCR_PARAMS.trim() !== ''
				? JSON.parse(RAGConfig.MISTRAL_OCR_PARAMS)
				: {},
		MINERU_PARAMS:
			typeof RAGConfig.MINERU_PARAMS === 'string' && RAGConfig.MINERU_PARAMS.trim() !== ''
				? JSON.parse(RAGConfig.MINERU_PARAMS)
				: {},
		MINERU_FILE_EXTENSIONS: RAGConfig.MINERU_FILE_EXTENSIONS.split(',')
			.map((ext) => ext.trim())
			.filter((ext) => ext !== '')
	};
}
