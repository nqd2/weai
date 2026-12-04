import { it, expect } from 'vitest';
import { serializeDocumentsConfig } from './documentsConfigMapper';
it('distinguishes cleared limits from zero and normalizes CSV and JSON fields', () => {
	const draft = {
		FILE_MAX_COUNT: 0,
		FILE_MAX_SIZE: null,
		ALLOWED_FILE_EXTENSIONS: ' pdf, , docx ',
		MINERU_FILE_EXTENSIONS: 'pdf',
		CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES: null,
		DOCLING_PARAMS: '{"lang":"vi"}',
		EXTERNAL_DOCUMENT_LOADER_HEADERS: '',
		MISTRAL_OCR_PARAMS: '',
		MINERU_PARAMS: ''
	};
	const serialized = serializeDocumentsConfig(draft);
	expect(serialized).toMatchObject({
		FILE_MAX_COUNT: 0,
		FILE_MAX_SIZE: '',
		ALLOWED_FILE_EXTENSIONS: ['pdf', 'docx'],
		DOCLING_PARAMS: { lang: 'vi' },
		EXTERNAL_DOCUMENT_LOADER_HEADERS: {},
		CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES: undefined
	});
	expect(draft.ALLOWED_FILE_EXTENSIONS).toBe(' pdf, , docx ');
});
it('rejects invalid additional JSON before preparing a save', () => {
	expect(() =>
		serializeDocumentsConfig({ ALLOWED_FILE_EXTENSIONS: '', DOCLING_PARAMS: '{invalid' })
	).toThrow(SyntaxError);
});
