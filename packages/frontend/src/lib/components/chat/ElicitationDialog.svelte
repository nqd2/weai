<script lang="ts">
	import { getContext } from 'svelte';
	import Modal from '../common/Modal.svelte';
	import XMark from '../icons/XMark.svelte';
	import Select from '../common/Select.svelte';
	import MultiSelect from '../common/MultiSelect.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	export let data;
	export let onResponse: (value: any) => void;

	let show = true;
	const fields: [string, any][] = Object.entries(data.requestedSchema?.properties ?? {});
	let values = Object.fromEntries(fields.map(([name, field]) => [name, field.default]));
	let error = '';
	$: if (!show) onResponse({ action: 'cancel' });

	const options = (field: any): { const: string; title?: string }[] =>
		field.enum?.map((value: string, index: number) => ({
			const: value,
			title: field.enumNames?.[index] ?? value
		})) ??
		field.oneOf ??
		field.anyOf ??
		[];
	const supported = fields.every(([, field]) =>
		field.type === 'array'
			? options(field.items ?? {}).length > 0
			: ['string', 'number', 'integer', 'boolean'].includes(field.type)
	);

	const submit = () => {
		for (const [name, field] of fields) {
			if (field.type === 'array' && values[name] !== undefined) {
				const count = values[name]?.length ?? 0;
				if (count < (field.minItems ?? 0) || count > (field.maxItems ?? Infinity)) {
					error = `${field.title ?? name}: ${$i18n.t('Invalid value')}`;
					return;
				}
			}
		}
		onResponse({
			action: 'accept',
			content: Object.fromEntries(Object.entries(values).filter(([, value]) => value !== undefined))
		});
	};
</script>

<Modal ariaLabel={data?.server_name} bind:show size="sm">
	<div class="flex justify-between dark:text-gray-300 px-4 pt-3 pb-1">
		<div class="text-sm font-medium self-center">{data.server_name}</div>
		<button
			type="button"
			aria-label={$i18n.t('Close')}
			class="self-center rounded-lg py-1 text-gray-500 transition hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200 px-0"
			on:click={() => (show = false)}
		>
			<XMark className="size-4" />
		</button>
	</div>
	<form class="flex flex-col gap-3 px-4 pb-4 dark:text-gray-200" on:submit|preventDefault={submit}>
		<p class="text-sm whitespace-pre-wrap break-words">{data.message}</p>

		{#if data.mode === 'url'}
			<p class="text-sm text-gray-500">{$i18n.t('Open this link to continue:')}</p>
			<a
				href={data.url}
				target="_blank"
				rel="noopener noreferrer"
				class="text-sm underline break-all"
				on:click={() => onResponse({ action: 'accept' })}>{data.url}</a
			>
		{:else if supported}
			{#each fields as [name, field], index}
				{@const id = `elicitation-${index}`}
				{@const required = data.requestedSchema.required?.includes(name) ?? false}
				<div class="flex flex-col gap-1.5 text-sm">
					<label for={id} class="text-xs font-normal">
						{field.title ?? name}
						{#if required}<span class="ml-1 text-gray-500">* {$i18n.t('required')}</span>{/if}
					</label>
					{#if field.description}
						<p id={`${id}-description`} class="text-xs text-gray-500 whitespace-pre-wrap">
							{field.description}
						</p>
					{/if}
					{#if field.type === 'array'}
						<MultiSelect
							className="w-full"
							placeholder={$i18n.t('Select an option')}
							bind:value={values[name]}
							options={options(field.items ?? {}).map((option) => ({
								value: option.const,
								label: option.title ?? option.const
							}))}
						/>
					{:else if field.type === 'boolean' || options(field).length}
						<Select
							{id}
							{required}
							ariaDescribedby={field.description ? `${id}-description` : undefined}
							ariaLabel={field.title ?? name}
							bind:value={values[name]}
							items={[
								{ value: undefined, label: $i18n.t('Select an option') },
								...(field.type === 'boolean'
									? [
											{ value: true, label: $i18n.t('Yes') },
											{ value: false, label: $i18n.t('No') }
										]
									: options(field).map((option) => ({
											value: option.const,
											label: option.title ?? option.const
										})))
							]}
							triggerClass="flex w-full items-center justify-between gap-2 rounded-lg border border-gray-100/30 bg-white px-4 py-2 text-sm text-gray-800 outline-hidden transition hover:bg-gray-50 dark:border-gray-850/30 dark:bg-gray-850 dark:text-gray-300 dark:hover:bg-gray-800/70"
						/>
					{:else if field.type === 'number' || field.type === 'integer'}
						<input
							{id}
							type="number"
							{required}
							aria-describedby={field.description ? `${id}-description` : undefined}
							min={field.minimum}
							max={field.maximum}
							step={field.type === 'integer' ? 1 : 'any'}
							class="w-full rounded-lg py-2 px-4 text-sm dark:text-gray-300 dark:bg-gray-850 outline-hidden border border-gray-100/30 dark:border-gray-850/30"
							bind:value={values[name]}
						/>
					{:else}
						<input
							{id}
							type={['email', 'date'].includes(field.format)
								? field.format
								: field.format === 'uri'
									? 'url'
									: 'text'}
							placeholder={field.format === 'date-time' ? 'YYYY-MM-DDTHH:mm:ssZ' : undefined}
							{required}
							aria-describedby={field.description ? `${id}-description` : undefined}
							minlength={field.minLength}
							maxlength={field.maxLength}
							class="w-full rounded-lg py-2 px-4 text-sm dark:text-gray-300 dark:bg-gray-850 outline-hidden border border-gray-100/30 dark:border-gray-850/30"
							bind:value={values[name]}
						/>
					{/if}
				</div>
			{/each}
		{:else}
			<p role="alert">{$i18n.t('Unsupported input format')}</p>
		{/if}
		{#if error}<p role="alert" class="text-sm text-red-500">{error}</p>{/if}
		<div class="flex justify-end gap-1.5 pt-3 text-sm font-normal">
			<button
				type="button"
				class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 bg-white hover:bg-gray-100 text-black dark:bg-black dark:text-white dark:hover:bg-gray-900"
				on:click={() => onResponse({ action: 'cancel' })}>{$i18n.t('Cancel')}</button
			>
			<button
				type="button"
				class="flex h-7 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 bg-gray-100 hover:bg-gray-100/70 text-gray-800 dark:bg-gray-850 dark:hover:bg-gray-850/60 dark:text-white"
				on:click={() => onResponse({ action: 'decline' })}>{$i18n.t('Decline')}</button
			>
			{#if data.mode !== 'url' && supported}
				<button
					type="submit"
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
					>{$i18n.t('Submit')}</button
				>
			{/if}
		</div>
	</form>
</Modal>
