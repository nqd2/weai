import { marked as globalMarked } from 'marked';
import { describe, expect, it } from 'vitest';
import { createMarkdownCodec } from './markdownCodec';

describe('RichTextInput markdownCodec isolation', () => {
	it('does not mutate the global marked singleton renderer', () => {
		const codec = createMarkdownCodec();
		const isolatedHtml = codec.parseMarkdown('- [x] Ship Phase B');
		const globalHtml = globalMarked.parse('- [x] Ship Phase B') as string;

		expect(isolatedHtml).toContain('data-type="taskList"');
		expect(isolatedHtml).toContain('data-type="taskItem" data-checked="true"');

		expect(globalHtml).not.toContain('data-type="taskList"');
		expect(globalHtml).not.toContain('data-type="taskItem"');
	});

	it('isolates preserveBreaks per instance without cross-talk between concurrent codecs', () => {
		const preserving = createMarkdownCodec({ preserveBreaks: true });
		const plain = createMarkdownCodec({ preserveBreaks: false });
		// Re-creating a preserving codec after a non-preserving one must not alter `plain`.
		const preservingSecond = createMarkdownCodec({ preserveBreaks: true });

		const sampleHtml = '<p>line1<br>line2</p>';
		expect(preserving.htmlToMarkdown(sampleHtml)).toContain('<br/>');
		expect(preservingSecond.htmlToMarkdown(sampleHtml)).toContain('<br/>');
		expect(plain.htmlToMarkdown(sampleHtml)).not.toContain('<br/>');
	});

	it('converts TipTap mentions and underline tags to serialized markdown tokens', () => {
		const codec = createMarkdownCodec();
		const md = codec.htmlToMarkdown(
			'<p>Hello <span data-type="mention" data-id="skill-1" data-mention-suggestion-char="/">/skill-1</span> and <u>underlined</u></p>'
		);

		expect(md).toContain('<$skill-1>');
		expect(md).toContain('<u>underlined</u>');
	});
});
