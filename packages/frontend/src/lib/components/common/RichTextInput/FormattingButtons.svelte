<script lang="ts">
	import { getContext } from 'svelte';
	import type { Editor } from '@tiptap/core';
	import Bold from '$lib/components/icons/Bold.svelte';
	import CodeBracket from '$lib/components/icons/CodeBracket.svelte';
	import H1 from '$lib/components/icons/H1.svelte';
	import H2 from '$lib/components/icons/H2.svelte';
	import H3 from '$lib/components/icons/H3.svelte';
	import Italic from '$lib/components/icons/Italic.svelte';
	import ListBullet from '$lib/components/icons/ListBullet.svelte';
	import NumberedList from '$lib/components/icons/NumberedList.svelte';
	import Strikethrough from '$lib/components/icons/Strikethrough.svelte';
	import Underline from '$lib/components/icons/Underline.svelte';
	import Tooltip from '../Tooltip.svelte';
	import CheckBox from '$lib/components/icons/CheckBox.svelte';
	import ArrowLeftTag from '$lib/components/icons/ArrowLeftTag.svelte';
	import ArrowRightTag from '$lib/components/icons/ArrowRightTag.svelte';
	import EmojiPicker from '../EmojiPicker.svelte';
	import FaceSmile from '$lib/components/icons/FaceSmile.svelte';
	import { shortCodesToEmojis } from '$lib/stores';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	let {
		editor = null,
		revision = 0
	}: {
		editor?: Editor | null;
		revision?: number;
	} = $props();

	const isActive = (name: string, attrs?: Record<string, any>): boolean => {
		void revision;
		return editor?.isActive(name, attrs) ?? false;
	};
</script>

<div
	class="flex gap-0.5 p-0.5 rounded-xl shadow-lg bg-white text-gray-800 dark:text-white dark:bg-gray-850 min-w-fit border border-gray-100 dark:border-gray-800"
>
	<Tooltip placement="top" content={$i18n.t('H1')}>
		<button
			aria-label={$i18n.t('H1')}
			aria-pressed={isActive('heading', { level: 1 })}
			onclick={() => editor?.chain().focus().toggleHeading({ level: 1 }).run()}
			class="{isActive('heading', { level: 1 })
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<H1 />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('H2')}>
		<button
			aria-label={$i18n.t('H2')}
			aria-pressed={isActive('heading', { level: 2 })}
			onclick={() => editor?.chain().focus().toggleHeading({ level: 2 }).run()}
			class="{isActive('heading', { level: 2 })
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<H2 />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('H3')}>
		<button
			aria-label={$i18n.t('H3')}
			aria-pressed={isActive('heading', { level: 3 })}
			onclick={() => editor?.chain().focus().toggleHeading({ level: 3 }).run()}
			class="{isActive('heading', { level: 3 })
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<H3 />
		</button>
	</Tooltip>

	{#if isActive('bulletList') || isActive('orderedList') || isActive('taskList')}
		<Tooltip placement="top" content={$i18n.t('Lift List')}>
			<button
				aria-label={$i18n.t('Lift List')}
				onclick={() => {
					editor?.commands.liftListItem(isActive('taskList') ? 'taskItem' : 'listItem');
				}}
				class="hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
				type="button"
			>
				<ArrowLeftTag />
			</button>
		</Tooltip>
		<Tooltip placement="top" content={$i18n.t('Sink List')}>
			<button
				aria-label={$i18n.t('Sink List')}
				onclick={() =>
					editor?.commands.sinkListItem(isActive('taskList') ? 'taskItem' : 'listItem')}
				class="hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
				type="button"
			>
				<ArrowRightTag />
			</button>
		</Tooltip>
	{/if}

	<Tooltip placement="top" content={$i18n.t('Bullet List')}>
		<button
			aria-label={$i18n.t('Bullet List')}
			aria-pressed={isActive('bulletList')}
			onclick={() => editor?.chain().focus().toggleBulletList().run()}
			class="{isActive('bulletList')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<ListBullet />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Ordered List')}>
		<button
			aria-label={$i18n.t('Ordered List')}
			aria-pressed={isActive('orderedList')}
			onclick={() => editor?.chain().focus().toggleOrderedList().run()}
			class="{isActive('orderedList')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<NumberedList />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Task List')}>
		<button
			aria-label={$i18n.t('Task List')}
			aria-pressed={isActive('taskList')}
			onclick={() => editor?.chain().focus().toggleTaskList().run()}
			class="{isActive('taskList')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<CheckBox />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Bold')}>
		<button
			aria-label={$i18n.t('Bold')}
			aria-pressed={isActive('bold')}
			onclick={() => editor?.chain().focus().toggleBold().run()}
			class="{isActive('bold')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<Bold />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Italic')}>
		<button
			aria-label={$i18n.t('Italic')}
			aria-pressed={isActive('italic')}
			onclick={() => editor?.chain().focus().toggleItalic().run()}
			class="{isActive('italic')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<Italic />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Underline')}>
		<button
			aria-label={$i18n.t('Underline')}
			aria-pressed={isActive('underline')}
			onclick={() => editor?.chain().focus().toggleUnderline().run()}
			class="{isActive('underline')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<Underline />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Strikethrough')}>
		<button
			aria-label={$i18n.t('Strikethrough')}
			aria-pressed={isActive('strike')}
			onclick={() => editor?.chain().focus().toggleStrike().run()}
			class="{isActive('strike')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<Strikethrough />
		</button>
	</Tooltip>

	<Tooltip placement="top" content={$i18n.t('Code Block')}>
		<button
			aria-label={$i18n.t('Code Block')}
			aria-pressed={isActive('codeBlock')}
			onclick={() => editor?.chain().focus().toggleCodeBlock().run()}
			class="{isActive('codeBlock')
				? 'bg-gray-50 dark:bg-gray-700'
				: ''} hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
			type="button"
		>
			<CodeBracket />
		</button>
	</Tooltip>

	<EmojiPicker
		onSubmit={(shortCode) => {
			const codepoint = $shortCodesToEmojis[shortCode];
			if (codepoint) {
				const emoji = codepoint
					.split('-')
					.map((cp) => String.fromCodePoint(parseInt(cp, 16)))
					.join('');
				editor?.chain().focus().insertContent(emoji).run();
			}
		}}
	>
		<Tooltip placement="top" content={$i18n.t('Emoji')}>
			<button
				aria-label={$i18n.t('Emoji')}
				class="hover:bg-gray-50 dark:hover:bg-gray-700 rounded-lg p-1.5 transition-all"
				type="button"
			>
				<FaceSmile className="size-4" />
			</button>
		</Tooltip>
	</EmojiPicker>
</div>
