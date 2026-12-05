import { DOMParser, type Node as ProseMirrorNode } from 'prosemirror-model';
import { Selection, TextSelection, type EditorState, type Transaction } from 'prosemirror-state';
import type { Editor } from '@tiptap/core';

export const getWordBoundsAtPos = (
	doc: ProseMirrorNode,
	pos: number
): { start: number; end: number; word: string } => {
	const resolvedPos = doc.resolve(pos);
	const textBlock = resolvedPos.parent;
	const paraStart = resolvedPos.start();
	const text = textBlock.textContent;

	const offset = resolvedPos.parentOffset;
	let wordStart = offset;
	let wordEnd = offset;
	while (wordStart > 0 && !/\s/.test(text[wordStart - 1])) wordStart--;
	while (wordEnd < text.length && !/\s/.test(text[wordEnd])) wordEnd++;

	return {
		start: paraStart + wordStart,
		end: paraStart + wordEnd,
		word: text.slice(wordStart, wordEnd)
	};
};

export const getWordAtDocPos = (editor: Editor | null): string => {
	if (!editor) return '';
	const { state } = editor.view;
	return getWordBoundsAtPos(state.doc, state.selection.from).word;
};

export const textToNodes = (state: EditorState, text: string): ProseMirrorNode | ProseMirrorNode[] => {
	if (!text.includes('\n')) return state.schema.text(text);
	const nodes: ProseMirrorNode[] = [];
	text.split('\n').forEach((line, i) => {
		if (i > 0) nodes.push(state.schema.nodes.hardBreak.create());
		if (line) nodes.push(state.schema.text(line));
	});
	return nodes;
};

export const findNextTemplate = (
	doc: ProseMirrorNode,
	from = 0
): { from: number; to: number } | null => {
	const patterns = [{ start: '{{', end: '}}' }];
	let result: { from: number; to: number } | null = null;

	doc.nodesBetween(from, doc.content.size, (node, pos) => {
		if (result) return false;
		if (node.isText && node.text) {
			const text = node.text;
			let index = Math.max(0, from - pos);
			while (index < text.length) {
				for (const pattern of patterns) {
					if (text.startsWith(pattern.start, index)) {
						const endIndex = text.indexOf(pattern.end, index + pattern.start.length);
						if (endIndex !== -1) {
							result = {
								from: pos + index,
								to: pos + endIndex + pattern.end.length
							};
							return false;
						}
					}
				}
				index++;
			}
		}
	});

	return result;
};

export const selectNextTemplate = (
	state: EditorState,
	dispatch?: (tr: Transaction) => void
): boolean => {
	const { doc, selection } = state;
	const from = selection.to;
	let template = findNextTemplate(doc, from);

	if (!template) {
		template = findNextTemplate(doc, 0);
	}

	if (template) {
		if (dispatch) {
			const tr = state.tr.setSelection(TextSelection.create(doc, template.from, template.to));
			dispatch(tr);
			dispatch(tr.scrollIntoView().setMeta('preventScroll', true));
		}
		return true;
	}
	return false;
};

export const replaceVariablePlaceholders = (
	text: string,
	variables: Record<string, unknown>
): string =>
	text.replace(/{{\s*([^|}]+)(?:\|[^}]*)?\s*}}/g, (match, varName: string) => {
		const trimmedVarName = varName.trim();
		return Object.prototype.hasOwnProperty.call(variables, trimmedVarName)
			? String(variables[trimmedVarName])
			: match;
	});

export const replaceVariablesInEditor = (
	editor: Editor | null,
	variables: Record<string, unknown>
): void => {
	if (!editor || !editor.view) return;
	const { state, view } = editor;
	const { doc } = state;

	let tr = state.tr;
	const replacements: Array<{ from: number; to: number; text: string }> = [];

	doc.descendants((node, pos) => {
		if (node.isText && node.text) {
			const text = node.text;
			const replacedText = replaceVariablePlaceholders(text, variables);
			if (replacedText !== text) {
				replacements.push({
					from: pos,
					to: pos + text.length,
					text: replacedText
				});
			}
		}
	});

	replacements.reverse().forEach(({ from, to, text }) => {
		tr = tr.replaceWith(from, to, text !== '' ? textToNodes(state, text) : []);
	});

	if (replacements.length > 0) {
		view.dispatch(tr);
	}
};

export const buildMentionHtmlFromText = (
	text: string,
	activeSkills: Array<{ id: string; is_active?: boolean }> = []
): string => {
	const lines = text.split('\n');
	return lines
		.map((line) => {
			if (!line) return '<p></p>';
			const escaped = line.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
			const withMentions = escaped.replace(
				/&lt;([@#$])([^|&\s]+)(?:\|([^&]*?))?&gt;|&lt;\/([\w.\-:/]+)\|([^&]*?)&gt;/g,
				(match, ch, id, label, slashSkillId, slashSkillLabel) => {
					const mentionChar = ch || '$';
					const mentionId = id || slashSkillId;
					if (
						mentionChar === '$' &&
						!activeSkills.some((skill) => skill.id === mentionId && skill.is_active)
					) {
						return match;
					}
					const display = (label || slashSkillLabel)?.length
						? label || slashSkillLabel
						: mentionId;
					const dataId = (label || slashSkillLabel)?.length
						? `${mentionId}|${display}`
						: mentionId;
					return `<span class="mention" data-type="mention" data-id="${dataId}" data-label="${display}" data-mention-suggestion-char="${mentionChar}">${mentionChar}${display}</span>`;
				}
			);
			return `<p>${withMentions}</p>`;
		})
		.join('');
};

export const replaceCommandWithTextInEditor = (opts: {
	editor: Editor;
	text: string;
	insertPromptAsRichText: boolean;
	renderSanitizedHtml: (text: string) => string;
}): void => {
	const { editor, text, insertPromptAsRichText, renderSanitizedHtml } = opts;
	const { state, dispatch } = editor.view;
	const pos = state.selection.from;
	const { start, end } = getWordBoundsAtPos(state.doc, pos);

	let tr = state.tr;

	if (insertPromptAsRichText) {
		const htmlContent = renderSanitizedHtml(text);
		const tempDiv = document.createElement('div');
		tempDiv.innerHTML = htmlContent;

		const fragment = DOMParser.fromSchema(state.schema).parse(tempDiv);
		const nodesToInsert: ProseMirrorNode[] = [];

		fragment.content.forEach((node) => {
			if (node.type.name === 'paragraph') {
				nodesToInsert.push(...node.content.content);
			} else {
				nodesToInsert.push(node);
			}
		});

		tr = tr.replaceWith(start, end, nodesToInsert);
		const newPos = start + nodesToInsert.reduce((sum, node) => sum + node.nodeSize, 0);
		tr = tr.setSelection(Selection.near(tr.doc.resolve(newPos)));
	} else if (text.includes('\n')) {
		const lines = text.split('\n');
		const nodes = lines.map((line, index) =>
			index === 0
				? state.schema.text(line)
				: state.schema.nodes.paragraph.create({}, line ? state.schema.text(line) : undefined)
		);

		tr = tr.replaceWith(start, end, nodes);
		let lastPos = start;
		for (const node of nodes) {
			lastPos += node.nodeSize;
		}
		tr = tr.setSelection(TextSelection.near(tr.doc.resolve(lastPos)));
	} else {
		tr = tr.replaceWith(start, end, text !== '' ? state.schema.text(text) : []);
		tr = tr.setSelection(TextSelection.near(tr.doc.resolve(start + text.length + 1)));
	}

	dispatch(tr);
};

export const focusEditor = (editor: Editor | null, options: FocusOptions = {}): void => {
	if (!editor || !editor.view || editor.isDestroyed) {
		return;
	}

	try {
		if (options.preventScroll && editor.view.dom instanceof HTMLElement) {
			editor.view.dom.focus(options);
		} else {
			editor.view.focus();
			editor.view.dispatch(editor.view.state.tr.scrollIntoView());
		}
	} catch (e) {
		console.warn('Error focusing editor', e);
	}
};
