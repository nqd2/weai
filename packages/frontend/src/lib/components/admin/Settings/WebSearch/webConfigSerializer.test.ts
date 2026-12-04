import { describe, expect, it } from 'vitest';
import {
	deserializeWebConfig,
	formatArrayToCsv,
	parseCsvToArray,
	parseJsonObjectSafely,
	serializeWebConfig
} from './webConfigSerializer';

describe('webConfigSerializer', () => {
	describe('CSV helpers', () => {
		it('parses comma-separated strings with trimming and empty filtering', () => {
			expect(parseCsvToArray('example.com, site.org , , !blocked.com')).toEqual([
				'example.com',
				'site.org',
				'!blocked.com'
			]);
			expect(parseCsvToArray('')).toEqual([]);
			expect(parseCsvToArray(null)).toEqual([]);
			expect(parseCsvToArray(['en', ' fr '])).toEqual(['en', 'fr']);
		});

		it('formats arrays to comma-separated strings', () => {
			expect(formatArrayToCsv(['en', 'vi'])).toBe('en,vi');
			expect(formatArrayToCsv('en,vi')).toBe('en,vi');
			expect(formatArrayToCsv(undefined)).toBe('');
		});
	});

	describe('parseJsonObjectSafely', () => {
		it('parses valid JSON object strings', () => {
			const result = parseJsonObjectSafely('{"depth":"standard","outputType":"sourcedAnswer"}');
			expect(result).toEqual({
				ok: true,
				value: { depth: 'standard', outputType: 'sourcedAnswer' }
			});
		});

		it('returns fallback for empty string or nullish values', () => {
			expect(parseJsonObjectSafely('')).toEqual({ ok: true, value: {} });
			expect(parseJsonObjectSafely('   ')).toEqual({ ok: true, value: {} });
			expect(parseJsonObjectSafely(null)).toEqual({ ok: true, value: {} });
			expect(parseJsonObjectSafely(undefined, { a: 1 })).toEqual({ ok: true, value: { a: 1 } });
		});

		it('returns clean error and fallback on malformed JSON without throwing', () => {
			const result = parseJsonObjectSafely('{bad json');
			expect(result.ok).toBe(false);
			expect(result.value).toEqual({});
			expect(result.error).toBeTruthy();
		});

		it('rejects non-object JSON values like arrays or primitives', () => {
			expect(parseJsonObjectSafely('[1, 2, 3]').ok).toBe(false);
			expect(parseJsonObjectSafely('"hello"').ok).toBe(false);
			expect(parseJsonObjectSafely('42').ok).toBe(false);
			expect(parseJsonObjectSafely('null').ok).toBe(false);
		});
	});

	describe('deserializeWebConfig', () => {
		it('converts backend arrays, timeout strings, and Linkup params object for form display', () => {
			const raw = {
				ENABLE_WEB_SEARCH: true,
				WEB_SEARCH_DOMAIN_FILTER_LIST: ['example.com', '!spam.com'],
				YOUTUBE_LOADER_LANGUAGE: ['en', 'vi'],
				FIRECRAWL_TIMEOUT: '30',
				PLAYWRIGHT_TIMEOUT: '15000',
				LINKUP_SEARCH_PARAMS: { depth: 'standard' }
			};

			const form = deserializeWebConfig(raw);
			expect(form.WEB_SEARCH_DOMAIN_FILTER_LIST).toBe('example.com,!spam.com');
			expect(form.YOUTUBE_LOADER_LANGUAGE).toBe('en,vi');
			expect(form.FIRECRAWL_TIMEOUT).toBe(30);
			expect(form.PLAYWRIGHT_TIMEOUT).toBe(15000);
			expect(form.LINKUP_SEARCH_PARAMS).toBe('{\n  "depth": "standard"\n}');
			// Does not mutate input
			expect(raw.WEB_SEARCH_DOMAIN_FILTER_LIST).toEqual(['example.com', '!spam.com']);
		});

		it('handles nullish fields gracefully', () => {
			const form = deserializeWebConfig({
				WEB_SEARCH_DOMAIN_FILTER_LIST: null,
				YOUTUBE_LOADER_LANGUAGE: undefined,
				FIRECRAWL_TIMEOUT: 'not-a-number',
				LINKUP_SEARCH_PARAMS: null
			});
			expect(form.WEB_SEARCH_DOMAIN_FILTER_LIST).toBe('');
			expect(form.YOUTUBE_LOADER_LANGUAGE).toBe('');
			expect(form.FIRECRAWL_TIMEOUT).toBe('not-a-number');
			expect(form.LINKUP_SEARCH_PARAMS).toBe('{}');
		});
	});

	describe('serializeWebConfig', () => {
		it('serializes form values into API payload without mutating form state', () => {
			const form = {
				ENABLE_WEB_SEARCH: true,
				WEB_SEARCH_DOMAIN_FILTER_LIST: 'example.com, site.org',
				YOUTUBE_LOADER_LANGUAGE: 'en, de',
				FIRECRAWL_TIMEOUT: 45,
				PLAYWRIGHT_TIMEOUT: 20000,
				EXA_MAX_CONTENT_LENGTH: undefined,
				LINKUP_SEARCH_PARAMS: '{"depth": "deep"}'
			};

			const result = serializeWebConfig(form);
			expect(result.ok).toBe(true);
			expect(result.payload).toMatchObject({
				ENABLE_WEB_SEARCH: true,
				WEB_SEARCH_DOMAIN_FILTER_LIST: ['example.com', 'site.org'],
				YOUTUBE_LOADER_LANGUAGE: ['en', 'de'],
				FIRECRAWL_TIMEOUT: '45',
				PLAYWRIGHT_TIMEOUT: '20000',
				EXA_MAX_CONTENT_LENGTH: null,
				LINKUP_SEARCH_PARAMS: { depth: 'deep' }
			});
			// Form state remains untouched for UI display
			expect(form.WEB_SEARCH_DOMAIN_FILTER_LIST).toBe('example.com, site.org');
			expect(form.FIRECRAWL_TIMEOUT).toBe(45);
		});

		it('fails cleanly when LINKUP_SEARCH_PARAMS contains malformed JSON', () => {
			const result = serializeWebConfig({
				LINKUP_SEARCH_PARAMS: '{invalid'
			});
			expect(result.ok).toBe(false);
			expect(result.payload).toBeUndefined();
			expect(result.error).toContain('Invalid Linkup search parameters JSON');
		});
	});
});
