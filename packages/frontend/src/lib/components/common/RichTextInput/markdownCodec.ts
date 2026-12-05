import { Marked, type MarkedOptions } from 'marked';
import DOMPurify from 'dompurify';
import TurndownService from 'turndown';
import { gfm } from '@joplin/turndown-plugin-gfm';

export const createRichTextMarked = (): Marked => {
	const instance = new Marked({
		breaks: true,
		gfm: true
	});

	instance.use({
		renderer: {
			list(body: string, ordered: boolean, start: number) {
				if (body.includes('data-checked=')) {
					return `<ul data-type="taskList">${body}</ul>`;
				}
				const type = ordered ? 'ol' : 'ul';
				const startatt = ordered && start !== 1 ? ` start="${start}"` : '';
				return `<${type}${startatt}>${body}</${type}>`;
			},
			listitem(text: string, task: boolean, checked: boolean) {
				if (task) {
					return `<li data-type="taskItem" data-checked="${checked ? 'true' : 'false'}">${text}</li>`;
				}
				return `<li>${text}</li>`;
			}
		}
	});

	return instance;
};

export interface TurndownOptions {
	preserveBreaks?: boolean;
}

export const createTurndownService = ({ preserveBreaks = false }: TurndownOptions = {}): TurndownService => {
	const service = new TurndownService({
		codeBlockStyle: 'fenced',
		headingStyle: 'atx'
	});
	service.escape = (str) => str;

	service.addRule('singleNewlineParagraphs', {
		filter: 'p',
		replacement: (content) => `\n${content}\n`
	});
	service.use(gfm);
	service.addRule('tableHeaders', {
		filter: 'th',
		replacement: (content) => content
	});
	service.addRule('tables', {
		filter: 'table',
		replacement: (content, node) => {
			const rows = Array.from((node as HTMLTableElement).rows);
			if (rows.length === 0) return content;

			let markdown = '\n';
			rows.forEach((row, rowIndex) => {
				const cells = Array.from(row.cells);
				const cellContents = cells.map((cell) =>
					service
						.turndown(cell.innerHTML)
						.trim()
						.replace(/^\n+|\n+$/g, '')
						.replace(/\n/g, '<br>')
				);
				markdown += '| ' + cellContents.join(' | ') + ' |\n';
				if (rowIndex === 0) {
					markdown += '| ' + cells.map(() => '---').join(' | ') + ' |\n';
				}
			});
			return markdown + '\n';
		}
	});
	service.addRule('taskItemCheckbox', {
		filter: (node) => node.nodeName === 'INPUT' && node.getAttribute('type') === 'checkbox',
		replacement: () => ''
	});
	service.addRule('taskListItems', {
		filter: (node) =>
			node.nodeName === 'LI' &&
			(node.getAttribute('data-checked') === 'true' ||
				node.getAttribute('data-checked') === 'false'),
		replacement: (content, node) => {
			const checked = (node as HTMLElement).getAttribute('data-checked') === 'true';
			return `- [${checked ? 'x' : ' '}] ${content.trim().replace(/\n(?=.)/g, '\n    ')}\n`;
		}
	});
	service.addRule('mentions', {
		filter: (node) => node.nodeName === 'SPAN' && node.getAttribute('data-type') === 'mention',
		replacement: (_content, node) => {
			const el = node as HTMLElement;
			const id = el.getAttribute('data-id') || '';
			const ch = el.getAttribute('data-mention-suggestion-char') || '@';
			return `<${ch === '/' ? '$' : ch}${id}>`;
		}
	});
	service.addRule('underline', {
		filter: 'u',
		replacement: (content) => `<u>${content}</u>`
	});

	if (preserveBreaks) {
		service.addRule('preserveBreaks', {
			filter: 'br',
			replacement: () => '<br/>'
		});
	}

	return service;
};

export interface RichTextMarkdownCodec {
	parseMarkdown: (markdown: string, options?: MarkedOptions) => string;
	htmlToMarkdown: (html: string, options?: { isRichText?: boolean }) => string;
	renderSanitizedHtml: (markdown: string) => string;
}

export const createMarkdownCodec = ({ preserveBreaks = false }: TurndownOptions = {}): RichTextMarkdownCodec => {
	const markedInstance = createRichTextMarked();
	const turndownService = createTurndownService({ preserveBreaks });

	const parseMarkdown = (markdown: string, options?: MarkedOptions): string =>
		markedInstance.parse(markdown, options) as string;

	const htmlToMarkdown = (
		html: string,
		{ isRichText = true }: { isRichText?: boolean } = {}
	): string => {
		const normalizedHtml = isRichText
			? html.replace(/<p><\/p>/g, '<br/>').replace(/ {2,}/g, (m) => m.replace(/ /g, '\u00a0'))
			: html
					.replace(/<p><\/p>/g, '<br/>')
					.replace(/ {2,}/g, (m) => m.replace(/ /g, '\u00a0'))
					.replace(/\t/g, '\u00a0\u00a0\u00a0\u00a0');
		return turndownService.turndown(normalizedHtml).replace(/\u00a0/g, ' ');
	};

	const renderSanitizedHtml = (markdown: string): string =>
		DOMPurify.sanitize(parseMarkdown(markdown, { breaks: true, gfm: true }).trim());

	return {
		parseMarkdown,
		htmlToMarkdown,
		renderSanitizedHtml
	};
};
