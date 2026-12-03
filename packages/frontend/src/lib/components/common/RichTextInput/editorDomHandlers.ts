import { DOMSerializer, Fragment, Slice, type Node, type Schema } from 'prosemirror-model';
import type { EditorState } from 'prosemirror-state';
import type { Editor } from '@tiptap/core';
import type { EditorProps } from 'prosemirror-view';

import { PASTED_TEXT_CHARACTER_LIMIT } from '$lib/constants';
import { selectNextTemplate } from './editorCommands';

export const getMentionText = ({
	node,
	suggestion
}: {
	node: any;
	suggestion?: any;
}): string => {
	const id = node.attrs.id ?? '';
	const label = node.attrs.label ?? id;
	const ch = node.attrs.mentionSuggestionChar ?? suggestion?.char ?? '@';
	const char = ch === '/' ? '$' : ch;
	return `${char}${label}`;
};

// Plain-text mode still preserves mention identities from the clipboard's HTML.
export const plainMentionPaste = (slice: Slice, schema: Schema): Fragment | null => {
	const nodes: Node[] = [];
	let hasMention = false;
	let firstBlock = true;
	slice.content.descendants((node) => {
		if (node.isTextblock) {
			if (!firstBlock) nodes.push(schema.nodes.hardBreak.create());
			firstBlock = false;
		}
		if (node.type.name === 'mention') {
			hasMention = true;
			nodes.push(node.mark([]));
			return false;
		}
		if (node.isText && node.text) nodes.push(schema.text(node.text));
		else if (node.type.name === 'hardBreak') nodes.push(node.mark([]));
	});
	return hasMention ? Fragment.fromArray(nodes) : null;
};

const stripMentionLinks = (fragment: Fragment): Fragment => {
	const nodes: Node[] = [];
	fragment.forEach((node) => {
		nodes.push(
			node.type.name === 'mention'
				? node.mark(
						node.marks.filter((mark) => !['link', 'underline'].includes(mark.type.name))
					)
				: node.isLeaf
					? node
					: node.copy(stripMentionLinks(node.content))
		);
	});
	return Fragment.fromArray(nodes);
};

const createHardBreakLinesFragment = (schema: Schema, text: string): Fragment => {
	const lines = text.split('\n');
	const nodes: Node[] = [];
	lines.forEach((line, index) => {
		if (index > 0) {
			nodes.push(schema.nodes.hardBreak.create());
		}
		if (line.length > 0) {
			nodes.push(schema.text(line));
		}
	});
	return Fragment.fromArray(nodes);
};

const isInsideNodeTypes = (state: EditorState, nodeTypes: string[]): boolean => {
	let currentNode: any = state.selection.$head;
	while (currentNode) {
		if (nodeTypes.includes(currentNode.parent.type.name)) {
			return true;
		}
		if (!currentNode.depth) break;
		currentNode = state.doc.resolve(currentNode.before());
	}
	return false;
};

export interface EditorDomHandlerDeps {
	getId: () => string;
	getPlaceholder: () => string;
	getRichText: () => boolean;
	getAutoFormat: () => boolean;
	getMessageInput: () => boolean;
	getShiftEnter: () => boolean;
	getLargeTextAsFile: () => boolean;
	getEditor: () => Editor | null;
	onCompositionStart: (event: CompositionEvent) => void;
	onCompositionEnd: (event: CompositionEvent) => void;
	onFocus: (event: FocusEvent) => void;
	onKeyup: (event: KeyboardEvent) => void;
	onKeydown: (event: KeyboardEvent) => void;
	onPaste: (event: ClipboardEvent) => void;
}

export const createRichTextEditorProps = (deps: EditorDomHandlerDeps): EditorProps => ({
	// the tiptap placeholder never becomes the field's accessible name;
	// function form so a placeholder change is picked up after mount
	attributes: () => ({
		id: deps.getId(),
		role: 'textbox',
		'aria-multiline': 'true',
		'aria-label': deps.getPlaceholder()
	}),
	transformPasted: (slice) =>
		new Slice(stripMentionLinks(slice.content), slice.openStart, slice.openEnd),
	handleDrop: (_view, event) => {
		// Intercept sidebar chat item drops to prevent ProseMirror
		// from inserting the raw JSON as text. The actual handling
		// (adding as Reference Chat) is done by MessageInput's onDrop.
		const textData = event.dataTransfer?.getData('text/plain');
		if (textData) {
			try {
				const data = JSON.parse(textData);
				if (data.type === 'chat' && data.id) {
					return true;
				}
			} catch {
				// Not JSON, let ProseMirror handle normally
			}
		}
		return false;
	},
	handlePaste: (view, event, slice) => {
		if (!deps.getRichText() || !deps.getAutoFormat()) {
			event.preventDefault();
			const { state, dispatch } = view;
			const plainText = (event.clipboardData?.getData('text/plain') ?? '').replace(
				/\r\n/g,
				'\n'
			);

			if (state.selection.$from.parent.type.spec.code) {
				dispatch(state.tr.insertText(plainText).scrollIntoView());
				return true;
			}

			const mentions = plainMentionPaste(slice, state.schema);
			if (mentions) {
				dispatch(
					state.tr
						.replaceWith(state.selection.from, state.selection.to, mentions)
						.setMeta('paste', true)
						.scrollIntoView()
				);
				return true;
			}

			const fragment = createHardBreakLinesFragment(state.schema, plainText);
			dispatch(
				state.tr
					.replaceWith(state.selection.from, state.selection.to, fragment)
					.setMeta('paste', true)
					.scrollIntoView()
			);
			return true;
		}
		return false;
	},
	handleDOMEvents: {
		compositionstart: (_view, event) => {
			deps.onCompositionStart(event as CompositionEvent);
			return false;
		},
		compositionend: (_view, event) => {
			deps.onCompositionEnd(event as CompositionEvent);
			return false;
		},
		beforeinput: (view, event) => {
			// Workaround for Gboard's clipboard suggestion strip which sends
			// multi-line pastes as 'insertText' rather than a standard paste event.
			const isAndroid = /Android/i.test(navigator.userAgent);
			const inputEvent = event as InputEvent;
			if (isAndroid && inputEvent.inputType === 'insertText' && inputEvent.data?.includes('\n')) {
				event.preventDefault();
				const { state, dispatch } = view;
				const { from, to } = state.selection;
				const fragment = createHardBreakLinesFragment(state.schema, inputEvent.data);
				dispatch(state.tr.replaceWith(from, to, fragment).scrollIntoView());
				return true;
			}
			return false;
		},
		focus: (_view, event) => {
			deps.onFocus(event as FocusEvent);
			return false;
		},
		keyup: (_view, event) => {
			deps.onKeyup(event as KeyboardEvent);
			return false;
		},
		keydown: (view, event) => {
			const editor = deps.getEditor();
			if (deps.getMessageInput() && editor) {
				const { state } = view;

				if (event.key === 'Tab') {
					if (isInsideNodeTypes(state, ['codeBlock'])) {
						editor.commands.insertContent('\t');
						event.preventDefault();
						return true;
					}
					const handled = selectNextTemplate(view.state, view.dispatch);
					if (handled) {
						event.preventDefault();
						return true;
					}
				}

				if (event.key === 'Enter') {
					const isCtrlPressed = event.ctrlKey || event.metaKey;
					const { $from } = state.selection;
					const lineStart = $from.before($from.depth);
					const lineEnd = $from.after($from.depth);
					const lineText = state.doc.textBetween(lineStart, lineEnd, '\n', '\0').trim();

					if (event.shiftKey && !isCtrlPressed) {
						if (lineText.startsWith('```')) {
							return false;
						}
						editor.commands.enter();
						view.dispatch(view.state.tr.scrollIntoView());
						event.preventDefault();
						return true;
					}

					const isInCodeBlock = isInsideNodeTypes(state, ['codeBlock']);
					const isInList = isInsideNodeTypes(state, [
						'listItem',
						'bulletList',
						'orderedList',
						'taskList'
					]);
					const isInHeading = isInsideNodeTypes(state, ['heading']);

					if (isInCodeBlock || isInList || isInHeading) {
						return false;
					}

					const suggestionsElement = document.getElementById('suggestions-container');
					if (lineText.startsWith('#') && suggestionsElement) {
						return true;
					}
				}

				if (deps.getShiftEnter()) {
					if (event.key === 'Enter' && event.shiftKey && !event.ctrlKey && !event.metaKey) {
						editor.commands.setHardBreak();
						view.dispatch(view.state.tr.scrollIntoView());
						event.preventDefault();
						return true;
					}
				}
			}

			deps.onKeydown(event as KeyboardEvent);
			return false;
		},
		paste: (view, event) => {
			const clipEvent = event as ClipboardEvent;
			if (clipEvent.clipboardData) {
				const plainText = clipEvent.clipboardData.getData('text/plain');
				if (plainText) {
					if (deps.getLargeTextAsFile() && plainText.length > PASTED_TEXT_CHARACTER_LIMIT) {
						deps.onPaste(clipEvent);
						clipEvent.preventDefault();
						return true;
					}

					const isMobile = /Android|iPhone|iPad|iPod|Windows Phone/i.test(navigator.userAgent);
					const isWebView =
						typeof window !== 'undefined' &&
						(/wv/i.test(navigator.userAgent) ||
							(navigator.userAgent.includes('Android') && !navigator.userAgent.includes('Chrome')) ||
							(navigator.userAgent.includes('Safari') && !navigator.userAgent.includes('Version')));

					if (isMobile && isWebView && plainText.includes('\n')) {
						const { state, dispatch } = view;
						const { from, to } = state.selection;
						const fragment = createHardBreakLinesFragment(state.schema, plainText);
						const tr = state.tr.replaceWith(from, to, fragment).setMeta('paste', true);
						dispatch(tr.scrollIntoView());
						clipEvent.preventDefault();
						return true;
					}
					return false;
				}

				const hasImageFile = Array.from(clipEvent.clipboardData.files).some((file) =>
					file.type.startsWith('image/')
				);
				const hasImageItem = Array.from(clipEvent.clipboardData.items).some((item) =>
					item.type.startsWith('image/')
				);
				const hasFile = Array.from(clipEvent.clipboardData.files).length > 0;

				if (hasImageFile || hasImageItem || hasFile) {
					deps.onPaste(clipEvent);
					clipEvent.preventDefault();
					return true;
				}
			}

			view.dispatch(view.state.tr.scrollIntoView());
			return false;
		},
		copy: (view, event) => {
			const clipEvent = event as ClipboardEvent;
			if (!clipEvent.clipboardData) return false;
			if (deps.getRichText()) return false;

			const { state } = view;
			const { from, to } = state.selection;
			const plain = state.doc.textBetween(from, to, '\n');
			const slice = state.doc.cut(from, to);

			const tempDiv = document.createElement('div');
			tempDiv.appendChild(DOMSerializer.fromSchema(state.schema).serializeFragment(slice.content));
			const html = tempDiv.innerHTML;

			clipEvent.clipboardData.setData('text/plain', plain);
			clipEvent.clipboardData.setData('text/html', html);

			clipEvent.preventDefault();
			return true;
		}
	}
});
