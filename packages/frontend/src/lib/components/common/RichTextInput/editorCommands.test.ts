import { describe, expect, it } from 'vitest';
import { Schema } from 'prosemirror-model';
import { EditorState, TextSelection } from 'prosemirror-state';
import {
	buildMentionHtmlFromText,
	findNextTemplate,
	getWordBoundsAtPos,
	replaceVariablePlaceholders,
	selectNextTemplate,
	textToNodes
} from './editorCommands';

const schema = new Schema({
	nodes: {
		doc: { content: 'block+' },
		paragraph: {
			group: 'block',
			content: 'inline*',
			toDOM: () => ['p', 0]
		},
		text: { group: 'inline' },
		hardBreak: {
			inline: true,
			group: 'inline',
			selectable: false,
			toDOM: () => ['br']
		}
	}
});

const createDocState = (text: string, anchor?: number) => {
	const doc = schema.node('doc', null, [
		schema.node('paragraph', null, text ? [schema.text(text)] : [])
	]);
	const state = EditorState.create({ doc });
	if (typeof anchor === 'number') {
		return state.apply(state.tr.setSelection(TextSelection.create(doc, anchor)));
	}
	return state;
};

describe('RichTextInput editorCommands', () => {
	it('computes word bounds around cursor position', () => {
		const state = createDocState('hello /prompt world', 9);
		const bounds = getWordBoundsAtPos(state.doc, state.selection.from);
		expect(bounds.word).toBe('/prompt');
		expect(state.doc.textBetween(bounds.start, bounds.end)).toBe('/prompt');
	});

	it('finds and selects {{template}} placeholders sequentially and wraps around', () => {
		const state = createDocState('Hi {{name}}, welcome to {{place}}!', 1);
		const first = findNextTemplate(state.doc, 0);
		expect(first).toEqual({ from: 4, to: 12 });

		const second = findNextTemplate(state.doc, 12);
		expect(second).toEqual({ from: 25, to: 34 });

		let latestState = state;
		const ok = selectNextTemplate(latestState, (tr) => {
			latestState = latestState.apply(tr);
		});
		expect(ok).toBe(true);
		expect(latestState.doc.textBetween(latestState.selection.from, latestState.selection.to)).toBe(
			'{{name}}'
		);

		// Searching past last template wraps around to the first template
		const okWrap = selectNextTemplate(
			latestState.apply(latestState.tr.setSelection(TextSelection.create(latestState.doc, 35))),
			(tr) => {
				latestState = latestState.apply(tr);
			}
		);
		expect(okWrap).toBe(true);
		expect(latestState.doc.textBetween(latestState.selection.from, latestState.selection.to)).toBe(
			'{{name}}'
		);
	});

	it('replaces variable placeholders while preserving unmatched keys', () => {
		expect(
			replaceVariablePlaceholders('Hello {{ user | default }}, id={{id}}, {{missing}}', {
				user: 'Alice',
				id: 42
			})
		).toBe('Hello Alice, id=42, {{missing}}');
	});

	it('converts multiline text into hardBreak nodes', () => {
		const state = createDocState('');
		const nodes = textToNodes(state, 'line1\nline2');
		expect(Array.isArray(nodes)).toBe(true);
		expect((nodes as any[]).map((n) => n.type.name)).toEqual(['text', 'hardBreak', 'text']);
	});

	it('escapes HTML and converts valid active skill and mention tags to mention spans', () => {
		const html = buildMentionHtmlFromText('Hi <@user1|Alice> and <$skill1|Run> & <$inactive|Off>', [
			{ id: 'skill1', is_active: true },
			{ id: 'inactive', is_active: false }
		]);
		expect(html).toContain(
			'<span class="mention" data-type="mention" data-id="user1|Alice" data-label="Alice" data-mention-suggestion-char="@">@Alice</span>'
		);
		expect(html).toContain(
			'<span class="mention" data-type="mention" data-id="skill1|Run" data-label="Run" data-mention-suggestion-char="$">$Run</span>'
		);
		expect(html).toContain('&lt;$inactive|Off&gt;');
	});
});
