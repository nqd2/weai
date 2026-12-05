<script lang="ts">
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import GlobeAlt from '$lib/components/icons/GlobeAlt.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Select from '$lib/components/common/Select.svelte';
	import { getContext } from 'svelte';
	import availableLanguages from '$lib/i18n/locales/languages.json';

	const i18n = getContext<any>('i18n');

	export let value = '';
	export let languages: { code: string; title: string }[] = availableLanguages;
	export let translatedLocales: string[] = [];
	export let className = '';
	export let includeDefault = true;

	$: options = languages;

	const statusFor = (code: string) => (translatedLocales.includes(code) ? ' *' : '');

	$: items = [
		...(includeDefault ? [{ value: '', label: $i18n.t('Default') }] : []),
		...options.map((language) => ({
			value: language.code,
			label: `${language.title}${statusFor(language.code)}`
		}))
	];
</script>

<Tooltip
	content={$i18n.t('Editing language')}
	className="relative inline-flex max-w-full shrink-0 rounded-lg bg-gray-50 text-gray-900 transition ring-1 ring-inset ring-gray-200 hover:bg-gray-100 dark:bg-gray-850 dark:text-gray-100 dark:ring-gray-800 dark:hover:bg-gray-800 {className ||
		'w-fit'}"
>
	<Select
		bind:value
		{items}
		ariaLabel={$i18n.t('Editing language')}
		triggerClass="focus-ring flex w-full min-w-0 max-w-full cursor-pointer items-center gap-1.5 rounded-lg bg-transparent px-2 py-1 text-xs font-normal outline-hidden"
	>
		<svelte:fragment slot="trigger" let:selectedLabel>
			<GlobeAlt className="size-3 shrink-0" />
			<span class="min-w-0 flex-1 truncate text-left">{selectedLabel}</span>
			<ChevronDown className="size-3 shrink-0" strokeWidth="2" />
		</svelte:fragment>
	</Select>
</Tooltip>
