import { DOMSerializer } from 'prosemirror-model';
import { Plugin, PluginKey } from 'prosemirror-state';
import { Decoration, DecorationSet } from 'prosemirror-view';
import { Extension, markInputRule, type AnyExtension } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import BubbleMenu from '@tiptap/extension-bubble-menu';
import FloatingMenu, { FloatingMenuView } from '@tiptap/extension-floating-menu';
import { TableKit } from '@tiptap/extension-table';
import { ListKit } from '@tiptap/extension-list';
import { Placeholder, CharacterCount } from '@tiptap/extensions';
import FileHandler from '@tiptap/extension-file-handler';
import Typography from '@tiptap/extension-typography';
import Code from '@tiptap/extension-code';
import Italic from '@tiptap/extension-italic';
import CodeBlockLowlight from '@tiptap/extension-code-block-lowlight';
import Mention from '@tiptap/extension-mention';
import type { SuggestionOptions } from '@tiptap/suggestion';
import { createLowlight } from 'lowlight';
import hljs from 'highlight.js';
import { toast } from 'svelte-sonner';

import { copyToClipboard } from '$lib/utils/clipboard';
import { AIAutocompletion } from './AutoCompletion.js';
import Image from './Image/index.js';
import FileAttachment from './FileAttachment';
import { listDragHandlePlugin } from './listDragHandlePlugin.js';

let cachedLowlight: ReturnType<typeof createLowlight> | null = null;

export const getLowlight = () => {
	if (!cachedLowlight) {
		cachedLowlight = createLowlight(
			hljs.listLanguages().reduce(
				(obj, lang) => {
					obj[lang] = () => hljs.getLanguage(lang) as any;
					return obj;
				},
				{} as Record<string, any>
			)
		);
	}
	return cachedLowlight;
};

class MountedFloatingMenuView extends FloatingMenuView {
	updatePosition() {
		// Tiptap leaves a pending resize timer alive after destroying a menu.
		// Switching note tabs can destroy its view before that timer runs.
		if (this.editor.isDestroyed || this.view.isDestroyed) return;
		super.updatePosition();
	}
}

export const MountedFloatingMenu = FloatingMenu.extend({
	addProseMirrorPlugins() {
		const element = this.options.element;
		if (!element) return [];
		return [
			new Plugin({
				key:
					typeof this.options.pluginKey === 'string'
						? new PluginKey(this.options.pluginKey)
						: this.options.pluginKey,
				view: (view) =>
					new MountedFloatingMenuView({ ...this.options, element, editor: this.editor, view })
			})
		];
	}
});

export const createCopyableCodeBlock = (translate: (key: string) => string) =>
	CodeBlockLowlight.extend({
		addNodeView() {
			return ({ node, editor, getPos }) => {
				const dom = document.createElement('div');
				dom.className = 'relative my-6';
				const { dom: pre, contentDOM } = DOMSerializer.renderSpec(
					document,
					DOMSerializer.fromSchema(editor.schema).nodes[node.type.name](node)
				);
				(pre as HTMLElement).classList.add('hljs');
				(pre as HTMLElement).style.margin = '0';
				const button = document.createElement('button');
				button.type = 'button';
				button.contentEditable = 'false';
				button.className =
					'not-prose absolute end-2 top-2 rounded-lg px-2.5 py-1 text-xs font-normal text-gray-600 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-850';
				button.textContent = translate('Copy');
				button.onclick = async () => {
					const pos = getPos();
					if (typeof pos !== 'number') return;
					const code = editor.state.doc.nodeAt(pos);
					if (!code) return;
					if (await copyToClipboard(code.textContent)) {
						toast.success(translate('Copied to clipboard'));
					} else {
						toast.error(translate('Could not copy to clipboard. Please try again.'));
					}
				};
				dom.append(button, pre);
				return {
					dom,
					contentDOM: contentDOM as HTMLElement,
					stopEvent: (event) => button.contains(event.target as globalThis.Node)
				};
			};
		}
	});

// Use lookbehind so the backtick rule does not capture and delete the preceding character.
// Upstream fix: https://github.com/ueberdosis/tiptap/pull/7124
const backtickInputRegex = /(?<=\s|^)`([^`]+)`(?!`)$/;
export const FixedCode = Code.extend({
	addInputRules() {
		return [
			markInputRule({
				find: backtickInputRegex,
				type: this.type
			})
		];
	}
});

// Prompt inputs need literal asterisks preserved, while toolbar-applied italic should still work.
export const PromptItalic = Italic.extend({
	addInputRules() {
		return [];
	},
	addPasteRules() {
		return [];
	}
});

export const SelectionDecoration = Extension.create({
	name: 'selectionDecoration',
	addProseMirrorPlugins() {
		return [
			new Plugin({
				key: new PluginKey('selection'),
				props: {
					decorations: (state) => {
						const { selection } = state;
						const { isFocused } = this.editor;

						if (isFocused || selection.empty) {
							return null;
						}

						return DecorationSet.create(state.doc, [
							Decoration.inline(selection.from, selection.to, {
								class: 'editor-selection'
							})
						]);
					}
				}
			})
		];
	}
});

export const ListItemDragHandle = Extension.create({
	name: 'listItemDragHandle',
	addProseMirrorPlugins() {
		return [
			listDragHandlePlugin({
				itemTypeNames: ['listItem', 'taskItem'],
				getEditor: () => this.editor
			})
		];
	}
});

export interface BuildExtensionsOptions {
	link: boolean;
	autoFormat: boolean;
	messageInput: boolean;
	richText: boolean;
	dragHandle: boolean;
	getPlaceholder: () => string;
	translate: (key: string) => string;
	suggestions: Partial<SuggestionOptions>[] | null;
	getMentionText: (args: { node: any; suggestion?: any }) => string;
	image: boolean;
	attachments: boolean;
	componentContext: Map<any, any>;
	fileHandler: boolean;
	onFileDrop: (currentEditor: any, files: File[], pos: number) => void;
	onFilePaste: (currentEditor: any, files: File[], htmlContent?: string) => void;
	autocomplete: boolean;
	generateAutoCompletion: (text: string) => Promise<string | null>;
	showFormattingToolbar: boolean;
	bubbleMenuElement: HTMLElement | null;
	floatingMenuElement: HTMLElement | null;
	floatingMenuPlacement: string;
	collaborationExtension?: AnyExtension | null;
}

export const buildEditorExtensions = (opts: BuildExtensionsOptions): AnyExtension[] => {
	const CopyableCodeBlock = createCopyableCodeBlock(opts.translate);

	return [
		StarterKit.configure({
			link: opts.link ? { autolink: opts.autoFormat, linkOnPaste: opts.autoFormat } : false,
			code: false,
			...(opts.messageInput ? { italic: false } : {}),
			...(opts.richText
				? {
						codeBlock: false,
						bulletList: false,
						orderedList: false,
						listItem: false,
						listKeymap: false
					}
				: {}),
			...(opts.richText ? {} : { strike: false })
		}),
		FixedCode,
		...(opts.messageInput ? [PromptItalic] : []),
		...(opts.dragHandle ? [ListItemDragHandle] : []),
		Placeholder.configure({
			placeholder: opts.getPlaceholder,
			showOnlyWhenEditable: false
		}),
		...(opts.messageInput ? [] : [SelectionDecoration]),
		...(opts.richText
			? [
					CopyableCodeBlock.configure({
						lowlight: getLowlight()
					}),
					Typography,
					TableKit.configure({
						table: { resizable: true }
					}),
					ListKit.configure({
						taskItem: {
							nested: true
						}
					})
				]
			: []),
		...(opts.suggestions
			? [
					Mention.configure({
						HTMLAttributes: { class: 'mention' },
						renderText: opts.getMentionText as any,
						renderHTML: ({ options, node, suggestion }: any) => [
							'span',
							options.HTMLAttributes,
							opts.getMentionText({ node, suggestion })
						],
						suggestions: opts.suggestions as any
					})
				]
			: []),
		CharacterCount.configure({}),
		...(opts.image ? [Image.configure({ allowBase64: opts.attachments })] : []),
		...(opts.attachments ? [FileAttachment.configure({ context: opts.componentContext })] : []),
		...(opts.fileHandler
			? [
					FileHandler.configure({
						onDrop: opts.onFileDrop,
						onPaste: opts.onFilePaste
					})
				]
			: []),
		...(opts.autocomplete || opts.messageInput
			? [
					AIAutocompletion.configure({
						generateCompletion: async (text: string) => {
							if (!opts.autocomplete || text.trim().length === 0) {
								return null;
							}

							const suggestion = await opts.generateAutoCompletion(text).catch(() => null);
							if (!suggestion || suggestion.trim().length === 0) {
								return null;
							}

							return suggestion;
						}
					})
				]
			: []),
		...(opts.richText && opts.showFormattingToolbar
			? [
					BubbleMenu.configure({
						element: opts.bubbleMenuElement,
						appendTo: () => document.body,
						options: {
							strategy: 'fixed',
							placement: 'top',
							offset: 2
						} as any,
						shouldShow: ({ editor, view, from, to }) => {
							if (!editor || !editor.view || editor.isDestroyed) {
								return false;
							}
							return view.hasFocus() && from !== to;
						}
					}),
					MountedFloatingMenu.configure({
						element: opts.floatingMenuElement,
						appendTo: () => document.body,
						options: {
							strategy: 'fixed',
							placement: opts.floatingMenuPlacement as any,
							offset: 4
						},
						shouldShow: ({ editor, view, state }) => {
							if (!editor || !editor.view || editor.isDestroyed) {
								return false;
							}
							const { selection } = state;
							const { $anchor, empty } = selection;
							const isRootDepth = $anchor.depth === 1;
							const isEmptyTextBlock =
								$anchor.parent.isTextblock &&
								!$anchor.parent.type.spec.code &&
								!$anchor.parent.textContent &&
								$anchor.parent.childCount === 0;

							return view.hasFocus() && empty && isRootDepth && isEmptyTextBlock && editor.isEditable;
						}
					})
				]
			: []),
		...(opts.collaborationExtension ? [opts.collaborationExtension] : [])
	];
};
