<script lang="ts">
	import { Editor } from '@tiptap/core';
	import type { SuggestionOptions } from '@tiptap/suggestion';
	import { onMount, onDestroy, tick, getContext, getAllContexts, untrack } from 'svelte';

	import { skills } from '$lib/stores';
	import { equalEditorJSON } from '$lib/utils/editorJson';
	import { setFollowUpSuggestion } from './RichTextInput/AutoCompletion.js';
	import type { SocketIOCollaborationProvider } from './RichTextInput/Collaboration';
	import FormattingButtons from './RichTextInput/FormattingButtons.svelte';
	import BlockHandle from './RichTextInput/BlockHandle.svelte';
	import { buildEditorExtensions } from './RichTextInput/extensions';
	import {
		buildMentionHtmlFromText,
		focusEditor,
		getWordAtDocPos as getWordAtEditorDocPos,
		replaceCommandWithTextInEditor,
		replaceVariablesInEditor,
		selectNextTemplate
	} from './RichTextInput/editorCommands';
	import { createRichTextEditorProps, getMentionText } from './RichTextInput/editorDomHandlers';
	import { createMarkdownCodec } from './RichTextInput/markdownCodec';
	import { attachReadOnlyPresence } from './RichTextInput/presenceLifecycle';

	interface RichTextInputProps {
		id?: string;
		value?: any;
		html?: string;
		json?: boolean;
		raw?: boolean;
		editable?: boolean;
		collaboration?: boolean;
		showFormattingToolbar?: boolean;
		preserveBreaks?: boolean;
		autocomplete?: boolean;
		followUpSuggestion?: string;
		messageInput?: boolean;
		shiftEnter?: boolean;
		largeTextAsFile?: boolean;
		insertPromptAsRichText?: boolean;
		floatingMenuPlacement?: string;
		socket?: any;
		user?: any;
		files?: any[];
		documentId?: string;
		className?: string;
		placeholder?: string;
		richText?: boolean;
		autoFormat?: boolean;
		dragHandle?: boolean;
		link?: boolean;
		image?: boolean;
		fileHandler?: boolean;
		attachments?: boolean;
		suggestions?: Partial<SuggestionOptions>[] | null;
		cursorTarget?: any;
		generateAutoCompletion?: (text: string) => Promise<string | null>;
		oncompositionstart?: (event: CompositionEvent) => void;
		oncompositionend?: (event: CompositionEvent) => void;
		onChange?: (content: { html: string; json: any; md: string }) => void;
		onSelectionUpdate?: (event: any) => void;
		onFileDrop?: (currentEditor: any, files: File[], pos: number) => void;
		onFilePaste?: (currentEditor: any, files: File[], htmlContent?: string) => void;
		onKeydown?: (detail: { event: KeyboardEvent }) => void;
		onKeyup?: (detail: { event: KeyboardEvent }) => void;
		onPaste?: (detail: { event: ClipboardEvent }) => void;
		onPasted?: () => void;
		onFocus?: (detail: { event: FocusEvent }) => void;
		onEditor?: (editor: Editor | null) => void;
	}

	const defaultFileDrop = (currentEditor: any, droppedFiles: File[], pos: number) => {
		droppedFiles.forEach((file) => {
			const fileReader = new FileReader();
			fileReader.readAsDataURL(file);
			fileReader.onload = () => {
				currentEditor
					.chain()
					.insertContentAt(pos, { type: 'image', attrs: { src: fileReader.result } })
					.focus()
					.run();
			};
		});
	};

	const defaultFilePaste = (currentEditor: any, pastedFiles: File[], htmlContent?: string) => {
		pastedFiles.forEach((file) => {
			if (htmlContent) {
				console.log(htmlContent);
				return false;
			}
			const fileReader = new FileReader();
			fileReader.readAsDataURL(file);
			fileReader.onload = () => {
				currentEditor
					.chain()
					.insertContentAt(currentEditor.state.selection.anchor, {
						type: 'image',
						attrs: { src: fileReader.result }
					})
					.focus()
					.run();
			};
		});
	};

	let {
		id = '',
		value = $bindable<any>(''),
		html = '',
		json = false,
		raw = false,
		editable = true,
		collaboration = false,
		showFormattingToolbar = true,
		preserveBreaks = false,
		autocomplete = false,
		followUpSuggestion = '',
		messageInput = false,
		shiftEnter = false,
		largeTextAsFile = false,
		insertPromptAsRichText = false,
		floatingMenuPlacement = 'bottom-start',
		socket = null,
		user = null,
		files = [],
		documentId = '',
		className = 'input-prose min-h-fit h-full',
		placeholder = undefined,
		richText = true,
		autoFormat = true,
		dragHandle = false,
		link = false,
		image = false,
		fileHandler = false,
		attachments = false,
		suggestions = null,
		cursorTarget = $bindable<any>(null),
		generateAutoCompletion = async () => null,
		oncompositionstart = () => {},
		oncompositionend = () => {},
		onChange = () => {},
		onSelectionUpdate = () => {},
		onFileDrop = defaultFileDrop,
		onFilePaste = defaultFilePaste,
		onKeydown,
		onKeyup,
		onPaste,
		onPasted,
		onFocus,
		onEditor
	}: RichTextInputProps = $props();

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const componentContext = getAllContexts();

	let editor = $state.raw<Editor | null>(null);
	let editorRevision = $state(0);
	let _placeholder = $state('');
	let provider: SocketIOCollaborationProvider | null = null;

	let floatingMenuElement = $state<HTMLElement | null>(null);
	let bubbleMenuElement = $state<HTMLElement | null>(null);
	let element = $state<HTMLElement | null>(null);

	let htmlValue = '';
	let jsonValue: any = null;
	let mdValue = '';
	let pendingUpdate: number | null = null;
	let destroyed = false;

	const codec = $derived(createMarkdownCodec({ preserveBreaks }));

	const serializeContent = (isRichText: boolean) => {
		if (!editor) return;
		htmlValue = editor.getHTML();
		jsonValue = editor.getJSON();
		mdValue = codec.htmlToMarkdown(htmlValue, { isRichText });
	};

	const selectTemplate = () => {
		if (value !== '') {
			setTimeout(() => {
				if (destroyed || !editor || editor.isDestroyed) return;
				if (!selectNextTemplate(editor.view.state, editor.view.dispatch)) {
					editor.commands.focus('end');
				}
			}, 0);
		}
	};

	const onValueChange = () => {
		if (!editor) return;
		if (value !== '' && value === jsonValue) return;

		const editorJsonValue = editor.getJSON();
		const currentHtml = editor.getHTML();
		const currentMd = codec.htmlToMarkdown(currentHtml, { isRichText: true });

		if (value === '') {
			editor.commands.clearContent();
			selectTemplate();
			return;
		}
		if (json) {
			if (!equalEditorJSON(value, editorJsonValue)) {
				editor.commands.setContent(value);
				selectTemplate();
			}
		} else if (raw) {
			if (value !== currentHtml) {
				editor.commands.setContent(value);
				selectTemplate();
			}
		} else if (value !== currentMd) {
			editor.commands.setContent(
				preserveBreaks
					? value
					: codec.parseMarkdown(String(value).replaceAll('\n<br/>', '<br/>'), { breaks: false })
			);
			selectTemplate();
		}
	};

	export const flush = async () => {
		await tick();
		await provider?.flush();
	};
	export const getWordAtDocPos = () => getWordAtEditorDocPos(editor);
	export const replaceCommandWithText = async (text: string) => {
		if (!editor) return;
		replaceCommandWithTextInEditor({
			editor,
			text,
			insertPromptAsRichText,
			renderSanitizedHtml: codec.renderSanitizedHtml
		});
		await tick();
	};
	export const setText = (text: string) => {
		if (!editor || !editor.view) return;
		if (text === '') {
			editor.commands.clearContent();
		} else {
			editor.commands.setContent(buildMentionHtmlFromText(text, $skills ?? []));
		}
		selectNextTemplate(editor.view.state, editor.view.dispatch);
		focus();
	};
	export const insertContent = (content: string) => {
		if (!editor || !editor.view) return;
		editor.commands.insertContent(codec.parseMarkdown(content));
		focus();
	};
	export const replaceVariables = (variables: Record<string, unknown>) =>
		replaceVariablesInEditor(editor, variables);
	export const focus = (options: FocusOptions = {}) => focusEditor(editor, options);
	export const setContent = (content: any) => {
		editor?.commands.setContent(content);
	};

	$effect(() => {
		onEditor?.(editor);
	});
	$effect(() => {
		const nextPlaceholder = placeholder ?? $i18n.t('Type here...');
		if (nextPlaceholder !== _placeholder) {
			_placeholder = nextPlaceholder;
			if (editor) editor.view.dispatch(editor.state.tr);
		}
	});
	$effect(() => {
		if (editor && !editor.isDestroyed) {
			setFollowUpSuggestion(editor.view, followUpSuggestion);
		}
	});
	$effect(() => {
		serializeContent(richText);
	});
	$effect(() => {
		if (cursorTarget && editor) {
			const target = cursorTarget;
			cursorTarget = null;
			if (provider) provider.revealCursor(target);
			else editor.commands.focus(Math.min(target.cursor_position ?? 0, editor.state.doc.content.size));
		}
	});
	$effect(() => {
		if (editor) editor.setOptions({ editable });
	});
	$effect(() => {
		if (value === null && html !== null && editor && !provider) {
			editor.commands.setContent(html);
		}
	});
	$effect(() => {
		if (value !== null && value !== undefined && editor && !collaboration) {
			untrack(() => onValueChange());
		}
	});

	onMount(() => {
		const cleanupPresence = attachReadOnlyPresence({
			collaboration,
			editable,
			documentId,
			socket,
			user
		});

		const initEditor = async () => {
			let initialContent: any = value;
			if (json) {
				if (!initialContent) initialContent = html || null;
			} else if (!raw) {
				const tryParse = async (val: string, attempts = 3, interval = 100): Promise<string> => {
					try {
						return codec.parseMarkdown(val.replaceAll('\n<br/>', '<br/>'), { breaks: false });
					} catch {
						if (attempts <= 1) return val;
						await new Promise((resolve) => setTimeout(resolve, interval));
						return tryParse(val, attempts - 1, interval);
					}
				};
				initialContent = await tryParse(String(value ?? ''));
			}

			if (collaboration && editable && documentId && socket && user) {
				const { SocketIOCollaborationProvider } = await import('./RichTextInput/Collaboration');
				if (destroyed) return;
				provider = new SocketIOCollaborationProvider(documentId, socket, user, initialContent);
			}
			if (destroyed || !element) return;

			const instance = new Editor({
				element,
				extensions: buildEditorExtensions({
					link,
					autoFormat,
					messageInput,
					richText,
					dragHandle,
					getPlaceholder: () => _placeholder,
					translate: (key) => $i18n.t(key),
					suggestions,
					getMentionText,
					image,
					attachments,
					componentContext,
					fileHandler,
					onFileDrop,
					onFilePaste,
					autocomplete,
					generateAutoCompletion,
					showFormattingToolbar,
					bubbleMenuElement,
					floatingMenuElement,
					floatingMenuPlacement,
					collaborationExtension: collaboration && provider ? provider.getEditorExtension() : null
				}),
				content: provider ? undefined : initialContent,
				editable,
				autofocus: messageInput,
				onTransaction: ({ transaction }) => {
					if (destroyed || !editor || editor.isDestroyed || !element?.isConnected) return;
					if (!pendingUpdate) {
						pendingUpdate = requestAnimationFrame(() => {
							pendingUpdate = null;
							if (editor && !editor.isDestroyed) editorRevision += 1;
						});
					}
					const docChanged = transaction.docChanged || transaction.before !== editor.state.doc;
					if (jsonValue === '' || docChanged) {
						serializeContent(richText);
					}
					if (docChanged || transaction.selectionSet) {
						onChange({ html: htmlValue, json: jsonValue, md: mdValue });
					}
					if (transaction.getMeta('paste')) onPasted?.();

					if (docChanged) {
						if (json) {
							value = jsonValue;
						} else if (raw) {
							value = htmlValue;
						} else {
							const nextMd = preserveBreaks ? mdValue : mdValue.replace(/<br\/>/g, '');
							if (value !== nextMd) {
								value = nextMd;
								if (editor.isActive('paragraph') && value === '') {
									editor.commands.clearContent();
								}
							}
						}
					}
				},
				editorProps: createRichTextEditorProps({
					getId: () => id,
					getPlaceholder: () => _placeholder,
					getRichText: () => richText,
					getAutoFormat: () => autoFormat,
					getMessageInput: () => messageInput,
					getShiftEnter: () => shiftEnter,
					getLargeTextAsFile: () => largeTextAsFile,
					getEditor: () => editor,
					onCompositionStart: oncompositionstart,
					onCompositionEnd: oncompositionend,
					onFocus: (event) => onFocus?.({ event }),
					onKeyup: (event) => onKeyup?.({ event }),
					onKeydown: (event) => onKeydown?.({ event }),
					onPaste: (event) => onPaste?.({ event })
				}),
				onBeforeCreate: ({ editor: created }) => {
					if (files) (created.storage as any).files = files;
				},
				onSelectionUpdate,
				onBlur: () => {
					if (bubbleMenuElement) {
						bubbleMenuElement.style.visibility = 'hidden';
						bubbleMenuElement.style.opacity = '0';
					}
					if (floatingMenuElement) {
						floatingMenuElement.style.visibility = 'hidden';
						floatingMenuElement.style.opacity = '0';
					}
				},
				enableInputRules: richText && autoFormat,
				enablePasteRules: richText && autoFormat
			});

			editor = instance;
			provider?.setEditor(instance, () => ({ md: mdValue, html: htmlValue, json: jsonValue }));
			if (messageInput) selectTemplate();
		};

		void initEditor();
		return cleanupPresence;
	});

	onDestroy(() => {
		destroyed = true;
		if (pendingUpdate) cancelAnimationFrame(pendingUpdate);
		provider?.destroy();
		const activeEditor = untrack(() => editor);
		if (activeEditor) {
			activeEditor.destroy();
		}
	});
</script>

{#if richText && showFormattingToolbar}
	<div
		bind:this={bubbleMenuElement}
		id="bubble-menu"
		class="p-0"
		style="visibility: hidden; opacity: 0; position: absolute; z-index: 9999;"
	>
		<FormattingButtons {editor} revision={editorRevision} />
	</div>

	<div
		bind:this={floatingMenuElement}
		id="floating-menu"
		class="p-0"
		style="visibility: hidden; opacity: 0; position: absolute; z-index: 9999;"
	>
		<FormattingButtons {editor} revision={editorRevision} />
	</div>
{/if}

<div
	bind:this={element}
	dir="auto"
	class="relative w-full min-w-full {className} {!editable ? 'cursor-not-allowed' : ''}"
></div>

{#if dragHandle && editor && editable}
	<BlockHandle {editor} />
{/if}
