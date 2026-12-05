<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { onMount, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { getToolServersData } from '$lib/apis/toolServers';

	const i18n = getContext<Writable<i18nType>>('i18n');

	import { settings, toolServers } from '$lib/stores';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import Connection from './Tools/Connection.svelte';
	import UserSettingSection from './UserSettingSection.svelte';

	import AddToolServerModal from '$lib/components/AddToolServerModal.svelte';

	type ToolServerConnection = any;

	export let saveSettings: (settings: any) => void | Promise<void>;

	let servers: ToolServerConnection[] | null = null;
	let showConnectionModal = false;

	const addConnectionHandler = async (server: ToolServerConnection) => {
		servers = [...(servers ?? []), server];
		await updateHandler();
	};

	const updateHandler = async () => {
		await saveSettings({
			toolServers: servers
		});

		let toolServersData = await getToolServersData($settings?.toolServers ?? []);
		toolServersData = toolServersData.filter((data: any) => {
			if (data.error) {
				toast.error(
					$i18n.t(`Failed to connect to {{URL}} OpenAPI tool server`, { URL: data?.url })
				);
				return false;
			}
			return true;
		});
		toolServers.set(toolServersData as any);
	};

	onMount(async () => {
		servers = $settings?.toolServers ?? [];
	});
</script>

<AddToolServerModal bind:show={showConnectionModal} onSubmit={addConnectionHandler} direct />

<form
	id="tab-tools"
	class="flex flex-col h-full justify-between text-sm"
	on:submit|preventDefault={() => {
		updateHandler();
	}}
>
	<h2 class="text-sm font-medium text-gray-900 dark:text-white mb-4">
		{$i18n.t('settings.personal.tools.title')}
	</h2>

	<div class="flex flex-1 min-h-0 flex-col overflow-y-auto scrollbar-hover pr-1.5">
		{#if servers !== null}
			<UserSettingSection first>
				<div>
					<div class="mb-3 flex items-start justify-between gap-3">
						<div class="min-w-0">
							<h3 id="tool-servers-heading" class="text-xs font-medium text-gray-700 dark:text-gray-300">
								{$i18n.t('settings.personal.tools.sections.externalToolServers.title')}
							</h3>
							<p class="mt-1 text-[0.6875rem] leading-relaxed text-gray-500 dark:text-gray-400">
								{$i18n.t('settings.personal.tools.addConnection.description')}
							</p>
						</div>

						<button
							aria-label={$i18n.t('settings.personal.tools.addConnection.label')}
							class="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 hover:text-gray-900 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] dark:hover:text-white"
							on:click={() => (showConnectionModal = true)}
							type="button"
						>
							<Plus className="size-3.5" />
							<span>{$i18n.t('Add')}</span>
						</button>
					</div>

					<div class="flex flex-col gap-1.5">
						{#each servers as server, idx}
							<Connection
								bind:connection={server}
								direct
								onSubmit={() => updateHandler()}
								onDelete={() => {
									servers = (servers ?? []).filter((_, i) => i !== idx);
									updateHandler();
								}}
							/>
						{/each}
					</div>

					{#if (servers ?? []).length === 0}
						<div class="rounded-lg border border-dashed border-gray-200 px-3 py-2.5 text-xs text-gray-500 dark:border-white/[0.08] dark:text-gray-400">
							{$i18n.t('No tool server connections configured.')}
						</div>
					{/if}
				</div>
			</UserSettingSection>

			<div class="mt-6">
				<div
					class="space-y-2 border-t border-gray-200/70 pt-4 text-[0.6875rem] leading-relaxed text-gray-500 dark:border-white/[0.06] dark:text-gray-400"
				>
					<p>
						{$i18n.t(
							'Connections managed through the Admin Panel are recommended for everyday use. Direct connections provide convenient access to your own endpoints, but rely on your browser session to keep requests running, making them better suited to testing and temporary use.'
						)}
					</p>
					<p>
						{$i18n.t(
							'CORS must be properly configured by the provider to allow requests from WeAI.'
						)}
					</p>
				</div>
			</div>
		{:else}
			<div class="flex h-full justify-center">
				<div class="my-auto">
					<Spinner variant="brand" />
				</div>
			</div>
		{/if}
	</div>

	<div class="shrink-0 flex justify-end pt-3 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
