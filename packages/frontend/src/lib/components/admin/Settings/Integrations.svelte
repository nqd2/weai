<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { createEventDispatcher, onMount, getContext, tick } from 'svelte';
	import { v4 as uuidv4 } from 'uuid';
	import { getBackendConfig } from '$lib/apis/system';
	import { getModels as _getModels } from '$lib/apis/models';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	const dispatch = createEventDispatcher();
	const i18n = getContext<Writable<i18nType>>('i18n');

	import { config } from '$lib/stores';

	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Select from '$lib/components/common/Select.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import Connection from '$lib/components/chat/Settings/Tools/Connection.svelte';

	import AddToolServerModal from '$lib/components/AddToolServerModal.svelte';
	import ExternalKnowledge from './ExternalKnowledge.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';

	import {
		getConnectionsConfig,
		setConnectionsConfig,
		getToolServerConnections,
		setToolServerConnections,
		getGoogleWorkspaceCliConfig,
		setGoogleWorkspaceCliConfig,
		type GoogleWorkspaceCliConfigForm
	} from '$lib/apis/configs';

	// svelte-ignore export_let_unused
	export let saveSettings: Function;

	type ToolServerConnection = any;

	let servers: ToolServerConnection[] | null = null;
	let connectionsConfig: any = null;
	let googleWorkspaceCliConfig: GoogleWorkspaceCliConfigForm | null = null;
	let showConnectionModal = false;

	const cliServiceLabels: Record<string, string> = {
		gdrive: 'Google Drive (gdrive)',
		gsheets: 'Google Sheets (gsheets)',
		gdocs: 'Google Docs (gdocs)',
		gslides: 'Google Slides (gslides)',
		gmail: 'Gmail (gmail)'
	};

	const updateGoogleWorkspaceCli = async () => {
		if (!googleWorkspaceCliConfig) return;
		const res = await setGoogleWorkspaceCliConfig(localStorage.token, googleWorkspaceCliConfig).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			googleWorkspaceCliConfig = res;
			toast.success($i18n.t('Google Workspace CLI settings updated'));
			await config.set(await getBackendConfig());
		}
	};

	const updateDirectIntegrations = async () => {
		const res = await setConnectionsConfig(localStorage.token, connectionsConfig).catch((error) => {
			toast.error(`${error}`);
		});

		if (res) {
			toast.success($i18n.t('Connections settings updated'));
			await config.set(await getBackendConfig());
		}
	};

	const addConnectionHandler = async (server: ToolServerConnection) => {
		servers = [...(servers ?? []), server];
		await updateHandler();
	};

	const updateHandler = async () => {
		const res = await setToolServerConnections(localStorage.token, {
			TOOL_SERVER_CONNECTIONS: servers
		}).catch((err) => {
			toast.error($i18n.t('Failed to save connections'));
			return null;
		});

		if (res) {
			toast.success($i18n.t('Connections saved successfully'));
		}
	};

	onMount(async () => {
		const [connRes, toolServersRes, gwsCliRes] = await Promise.all([
			getConnectionsConfig(localStorage.token).catch((err) => {
				console.error(err);
				return {};
			}),
			getToolServerConnections(localStorage.token).catch((err) => {
				console.error(err);
				return { TOOL_SERVER_CONNECTIONS: [] };
			}),
			getGoogleWorkspaceCliConfig(localStorage.token).catch((err) => {
				console.error(err);
				return null;
			})
		]);
		connectionsConfig = connRes ?? {};
		servers = (toolServersRes?.TOOL_SERVER_CONNECTIONS ?? []) as ToolServerConnection[];
		googleWorkspaceCliConfig = gwsCliRes;
	});
</script>

<AddToolServerModal bind:show={showConnectionModal} onSubmit={addConnectionHandler} />

<form
	class="flex h-full flex-col justify-between text-sm"
	on:submit|preventDefault={() => {
		updateHandler();
	}}
>
	<h2 class="text-sm font-medium text-gray-900 dark:text-white mb-4">
		{$i18n.t('settings.admin.integrations.title')}
	</h2>

	<div class="flex-1 min-h-0 overflow-y-auto scrollbar-hover pr-1.5">
		{#if servers !== null && connectionsConfig !== null}
			<fieldset
				disabled={!$config?.features?.enable_tool_servers}
				class="min-w-0 disabled:opacity-50"
			>
				<AdminSettingSection
					title={$i18n.t('settings.admin.integrations.sections.tools.title')}
					first
				>
					<div>
						<div class="mb-2 flex items-center justify-between gap-2">
							<div class="text-xs font-medium text-gray-700 dark:text-gray-300">
								{$i18n.t('settings.admin.integrations.externalToolServers.label')}
							</div>

							<button
								aria-label={$i18n.t('settings.admin.integrations.addConnection.label')}
								class="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 hover:text-gray-900 dark:border-white/[0.1] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08] dark:hover:text-white"
								on:click={() => {
									showConnectionModal = true;
								}}
								type="button"
							>
								<Plus className="size-3.5" />
								<span>{$i18n.t('Add')}</span>
							</button>
						</div>

						<div class="flex flex-col gap-1.5">
							{#each servers ?? [] as server, idx}
								<Connection
									bind:connection={server}
									onSubmit={() => {
										updateHandler();
									}}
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

						<div class="mt-1.5 text-[0.6875rem] text-gray-500 dark:text-gray-400">
							{$i18n.t('Connect to your own OpenAPI or MCP compatible external tool servers.')}
						</div>
					</div>
				</AdminSettingSection>
			</fieldset>

			<AdminSettingSection title={$i18n.t('settings.admin.integrations.sections.knowledge.title')}>
				<ExternalKnowledge />
			</AdminSettingSection>

			<AdminSettingSection
				title={$i18n.t('settings.admin.connections.sections.userConnections.title')}
			>
				<AdminSettingRow
					label={$i18n.t('settings.admin.connections.directIntegrations.label')}
					description={$i18n.t('settings.admin.connections.directIntegrations.description')}
					let:labelId
				>
					<Switch
						disabled={!$config?.features?.enable_tool_servers}
						bind:state={connectionsConfig.ENABLE_DIRECT_INTEGRATIONS}
						on:change={updateDirectIntegrations}
						ariaLabelledbyId={labelId}
					/>
				</AdminSettingRow>
			</AdminSettingSection>

			{#if googleWorkspaceCliConfig !== null}
				<AdminSettingSection title={$i18n.t('Google Workspace CLI')}>
					<AdminSettingRow
						label={$i18n.t('Enable Google Workspace CLI')}
						description={$i18n.t('Use sandboxed gdrive, gsheets, gdocs, gslides, and gmail CLIs instead of legacy Google MCP servers.')}
						let:labelId
					>
						<Switch
							bind:state={googleWorkspaceCliConfig.ENABLE_GOOGLE_WORKSPACE_CLI}
							on:change={updateGoogleWorkspaceCli}
							ariaLabelledbyId={labelId}
						/>
					</AdminSettingRow>

					{#if googleWorkspaceCliConfig.ENABLE_GOOGLE_WORKSPACE_CLI}
						<AdminSettingRow
							label={$i18n.t('OAuth Scope Profile')}
							description={$i18n.t('Full grants Drive, Sheets, Docs, Slides, and Gmail scopes; drive_file restricts access to Picker-selected files.')}
							let:labelId
						>
							<Select
								id={labelId}
								ariaLabel={$i18n.t('OAuth Scope Profile')}
								bind:value={googleWorkspaceCliConfig.GOOGLE_WORKSPACE_SCOPE_PROFILE}
								items={[
									{ value: 'full', label: $i18n.t('full (Recommended)') },
									{ value: 'drive_file', label: $i18n.t('drive_file (Picker only)') }
								]}
								onChange={updateGoogleWorkspaceCli}
								triggerClass="flex h-7 w-fit items-center justify-between gap-2 rounded-lg border border-gray-200/80 bg-white px-2.5 text-xs text-gray-800 outline-hidden transition hover:bg-gray-50 dark:border-white/[0.08] dark:bg-gray-900 dark:text-gray-100 dark:hover:bg-white/[0.06]"
							/>
						</AdminSettingRow>

						<div class="mt-2 rounded-lg border border-gray-200/80 p-3 dark:border-white/[0.08]">
							<div class="mb-2 text-xs font-medium text-gray-700 dark:text-gray-300">
								{$i18n.t('Enabled CLI Services')}
							</div>
							<div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
								{#each Object.entries(googleWorkspaceCliConfig.SERVICES ?? {}) as [cliKey, entry]}
									<div class="flex items-center justify-between rounded-md border border-gray-200/80 px-2.5 py-1.5 text-xs dark:border-white/[0.08]">
										<span class="text-gray-700 dark:text-gray-200">
											{cliServiceLabels[cliKey] ?? cliKey}
										</span>
										<Switch
											bind:state={entry.enable}
											on:change={updateGoogleWorkspaceCli}
										/>
									</div>
								{/each}
							</div>
						</div>
					{/if}
				</AdminSettingSection>
			{/if}
		{:else}
			<div class="flex h-full justify-center">
				<div class="my-auto">
					<Spinner variant="brand" />
				</div>
			</div>
		{/if}
	</div>

	<div class="flex justify-end pt-6 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
