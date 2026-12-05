<script lang="ts">
	import { resolveLocalizedResource } from '$lib/utils/localizedContent';
	import { toast } from 'svelte-sonner';

	import { config, tools } from '$lib/stores';
	import { createEventDispatcher, getContext, tick } from 'svelte';

	import {
		getUserValvesSpecById as getToolUserValvesSpecById,
		getUserValvesById as getToolUserValvesById,
		updateUserValvesById as updateToolUserValvesById,
		getTools
	} from '$lib/apis/tools';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import Valves from '$lib/components/common/Valves.svelte';
	import Select from '$lib/components/common/Select.svelte';

	const dispatch = createEventDispatcher();

	const i18n = getContext('i18n');

	export let show = false;

	let selectedId = '';

	let loading = false;

	let valvesSpec = null;
	let valves = {};

	let debounceTimer;

	const debounceSubmitHandler = async () => {
		if (debounceTimer) {
			clearTimeout(debounceTimer);
		}

		// Set a new timer
		debounceTimer = setTimeout(() => {
			submitHandler();
		}, 500); // 0.5 second debounce
	};

	const getUserValves = async () => {
		loading = true;
		valves = await getToolUserValvesById(localStorage.token, selectedId);
		valvesSpec = await getToolUserValvesSpecById(localStorage.token, selectedId);

		if (valvesSpec) {
			// Convert array to string
			for (const property in valvesSpec.properties) {
				if (valvesSpec.properties[property]?.type === 'array') {
					if (valvesSpec.properties[property]?.input?.type === 'multiselect') {
						continue;
					}
					if (valves[property] != null) {
						valves[property] = (Array.isArray(valves[property]) ? valves[property] : []).join(',');
					} else {
						valves[property] = null;
					}
				}
			}
		}

		loading = false;
	};

	const submitHandler = async () => {
		if (valvesSpec) {
			// Convert string to array
			for (const property in valvesSpec.properties) {
				if (valvesSpec.properties[property]?.type === 'array') {
					if (typeof valves[property] === 'string') {
						valves[property] = (valves[property] ?? '')
							.split(',')
							.map((v) => v.trim())
							.filter((v) => v.length > 0);
					} else if (valves[property] == null) {
						valves[property] = null;
					}
				}
			}

			const res = await updateToolUserValvesById(localStorage.token, selectedId, valves).catch(
				(error) => {
					toast.error(`${error}`);
					return null;
				}
			);

			if (res) {
				toast.success($i18n.t('Valves updated'));
				valves = res;
			}
		}
	};

	$: if (selectedId) {
		getUserValves();
	}

	$: if (show) {
		init();
	}

	const init = async () => {
		loading = true;

		if ($tools === null) {
			tools.set(await getTools(localStorage.token));
		}

		loading = false;
	};
</script>

{#if show && !loading}
	<form
		class="flex flex-col h-full justify-between space-y-2 text-xs"
		on:submit|preventDefault={() => {
			submitHandler();
			dispatch('save');
		}}
	>
		<div class="flex flex-col">
			<div class="space-y-1">
				<div class="flex gap-2">
					<div class="flex-1">
						<Select
							ariaLabel={$i18n.t('Select a tool')}
							placeholder={$i18n.t('Select a tool')}
							bind:value={selectedId}
							items={[
								{ value: '', label: $i18n.t('Select a tool'), disabled: true },
								...$tools
									.filter((tool) => !tool?.id?.startsWith('server:'))
									.sort((a, b) => (a.name ?? '').localeCompare(b.name ?? ''))
									.map((tool) => ({
										value: tool.id,
										label: resolveLocalizedResource(tool, $i18n.language)
									}))
							]}
							onChange={async () => {
								await tick();
							}}
							triggerClass="flex w-full items-center justify-between gap-2 rounded-lg bg-transparent py-1 px-1.5 text-xs text-gray-700 outline-hidden transition hover:bg-gray-100/70 dark:text-gray-200 dark:hover:bg-white/[0.05]"
						/>
					</div>
				</div>
			</div>

			{#if selectedId}
				<div class="my-1 text-xs">
					{#if !loading}
						<div class="chat-control-valves">
							<Valves
								{valvesSpec}
								meta={$tools?.find((item) => item.id === selectedId)?.meta}
								userValves
								bind:valves
								on:change={() => {
									debounceSubmitHandler();
								}}
							/>
						</div>
					{:else}
						<Spinner variant="brand" />
					{/if}
				</div>
			{/if}
		</div>
	</form>
{:else}
	<Spinner variant="brand" />
{/if}

<style>
	.chat-control-valves :global(input),
	.chat-control-valves :global(select),
	.chat-control-valves :global(textarea) {
		font-size: 0.75rem;
		line-height: 1rem;
	}
</style>
