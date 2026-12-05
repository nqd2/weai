<script lang="ts">
	import { getContext, tick } from 'svelte';
	import { mobile, models, settings, user as _user, visibleControls } from '$lib/stores';
	import { getChatSessionContext } from '../chatSessionState.svelte';
	import InputMenu from './InputMenu.svelte';
	import IntegrationsMenu from './IntegrationsMenu.svelte';
	import ModelSelector from '../ModelSelector.svelte';
	import ModelControls from './ModelControls.svelte';
	import Tooltip from '../../common/Tooltip.svelte';
	import PlusAlt from '../../icons/PlusAlt.svelte';
	import Component from '../../icons/Component.svelte';
	import CodeBrackets from '../../icons/CodeBrackets.svelte';
	import Knobs from '../../icons/Knobs.svelte';
	import Wrench from '../../icons/Wrench.svelte';
	import Cube from '../../icons/Cube.svelte';
	import GlobeAlt from '../../icons/GlobeAlt.svelte';
	import XMark from '../../icons/XMark.svelte';
	import Terminal from '../../icons/Terminal.svelte';
	import ArrowUpLeft from '../../icons/ArrowUpLeft.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface PendingOAuthTool {
		id: string;
		name?: string;
		serverId: string;
		authType?: string | null;
	}

	interface ComposerToolbarProps {
		chatId?: string;
		inputId?: string;
		multipleModels?: boolean;
		toolApprovalMode?: string;
		isActive?: boolean;
		isProcessingInputFiles?: boolean;
		fileUploadCapableModels?: string[];
		visionCapableModels?: string[];
		showWebSearchButton?: boolean;
		showCodeInterpreterButton?: boolean;
		showToolsButton?: boolean;
		showSkillsButton?: boolean;
		hasChatVariables?: boolean;
		pendingOAuthTools?: PendingOAuthTool[];
		chatInputDraft?: any;
		integrationsMenuCloseOnOutsideClick?: boolean;
		onCompare?: () => void;
		onModelSelect?: (models: string[]) => void;
		onParamChange?: (key: string, value: unknown) => void;
		onToolApprovalModeChange?: (mode: string) => void;
		screenCaptureHandler?: () => Promise<void>;
		inputFilesHandler?: (files: File[]) => Promise<void>;
		uploadFilesHandler?: () => void;
		uploadGoogleDriveHandler?: () => Promise<void>;
		onUpload?: (event: any) => void;
		onWebSearchToggle?: (enabled: boolean) => void;
		oauthRedirectHandler?: (tool: any, draft?: any) => void;
		onShowValves?: (detail: { type: string; id: string | null }) => void;
		onToggleToolsModal?: () => void;
		onToggleSkillsModal?: () => void;
		onChatVariables?: () => void;
		stopResponse?: () => void;
	}

	let {
		chatId = '',
		inputId = 'chat-input',
		multipleModels = true,
		toolApprovalMode = 'full',
		isActive = false,
		isProcessingInputFiles = false,
		fileUploadCapableModels = [],
		visionCapableModels = [],
		showWebSearchButton = false,
		showCodeInterpreterButton = false,
		showToolsButton = false,
		showSkillsButton = false,
		hasChatVariables = false,
		pendingOAuthTools = [],
		chatInputDraft = {},
		integrationsMenuCloseOnOutsideClick = true,
		onCompare = () => {},
		onModelSelect = () => {},
		onParamChange = () => {},
		onToolApprovalModeChange = () => {},
		screenCaptureHandler = async () => {},
		inputFilesHandler = async () => {},
		uploadFilesHandler = () => {},
		uploadGoogleDriveHandler = async () => {},
		onUpload = () => {},
		onWebSearchToggle = () => {},
		oauthRedirectHandler = () => {},
		onShowValves = () => {},
		onToggleToolsModal = () => {},
		onToggleSkillsModal = () => {},
		onChatVariables = () => {},
		stopResponse = () => {}
	}: ComposerToolbarProps = $props();

	let inputMenuComponent = $state<InputMenu | null>(null);
	let modelSelector = $state<ModelSelector | null>(null);

	export const openModelSelector = () => {
		modelSelector?.open();
	};

	export const openPersonalFiles = () => {
		inputMenuComponent?.openPersonalFiles();
	};
</script>

<div class="flex justify-between mt-0.5 mb-2 mx-0.5 max-w-full" dir="ltr">
	<div class="ml-1 self-end flex items-center">
		<InputMenu
			bind:this={inputMenuComponent}
			{onCompare}
			{chatId}
			bind:files={session.files}
			selectedModels={session.selectedModelIds}
			{fileUploadCapableModels}
			{visionCapableModels}
			{toolApprovalMode}
			{onToolApprovalModeChange}
			{screenCaptureHandler}
			{inputFilesHandler}
			{uploadFilesHandler}
			{uploadGoogleDriveHandler}
			{onUpload}
			onClose={async () => {
				await tick();
				const chatInput = document.getElementById(inputId);
				chatInput?.focus();
			}}
		>
			<button
				type="button"
				id="input-menu-button"
				class="bg-transparent hover:bg-gray-100/40 text-gray-700 dark:text-white dark:hover:bg-gray-800/40 rounded-full size-[1.875rem] flex justify-center items-center outline-hidden focus:outline-hidden shrink-0"
				aria-label={$i18n.t('More')}
			>
				<PlusAlt className="size-5" />
			</button>
		</InputMenu>

		{#if showWebSearchButton || showCodeInterpreterButton || showToolsButton || showSkillsButton}
			<div
				class="flex self-center w-[0.0625rem] h-4 mx-1 bg-gray-200/50 dark:bg-gray-800/50 shrink-0"
			></div>

			<IntegrationsMenu
				selectedModels={session.selectedModelIds}
				{showWebSearchButton}
				{showCodeInterpreterButton}
				bind:selectedToolIds={session.selectedToolIds}
				bind:selectedSkillIds={session.selectedSkillIds}
				bind:webSearchEnabled={session.webSearchEnabled}
				bind:codeInterpreterEnabled={session.codeInterpreterEnabled}
				oauthRedirectHandler={(tool: {
					id: string;
					serverId: string;
					authType?: string | null;
				}) => oauthRedirectHandler(tool, chatInputDraft)}
				{onWebSearchToggle}
				closeOnOutsideClick={integrationsMenuCloseOnOutsideClick}
				onShowValves={(e: { type: string; id: string }) => {
					onShowValves({ type: e.type, id: e.id });
				}}
				onClose={async () => {
					await tick();
					if (!$mobile) {
						const chatInput = document.getElementById(inputId);
						chatInput?.focus();
					}
				}}
			>
				<button
					type="button"
					id="integration-menu-button"
					class="bg-transparent hover:bg-gray-100/40 text-gray-700 dark:text-white dark:hover:bg-gray-800/40 rounded-full size-[1.875rem] flex justify-center items-center outline-hidden focus:outline-hidden shrink-0"
					aria-label={$i18n.t('Integrations')}
				>
					<Component className="size-4.5" strokeWidth="1.5" />
				</button>
			</IntegrationsMenu>
		{/if}

		{#if hasChatVariables}
			<Tooltip content={$i18n.t('Chat Variables')} placement="top">
				<button
					type="button"
					id="chat-variables-button"
					class="bg-transparent hover:bg-gray-100 text-gray-700 dark:text-white dark:hover:bg-gray-800 rounded-full size-[1.875rem] flex justify-center items-center outline-hidden focus:outline-hidden shrink-0"
					aria-label={$i18n.t('Chat Variables')}
					onclick={() => {
						onChatVariables();
					}}
				>
					<CodeBrackets className="size-4.5" strokeWidth="1.5" />
				</button>
			</Tooltip>
		{/if}
	</div>

	<div class="flex flex-1 items-center min-w-0 overflow-x-auto scrollbar-none">
		{#if session.selectedModelIds.length === 1 && ($models.find((m) => m.id === session.selectedModelIds[0]) as any)?.has_user_valves && ($_user?.role === 'admin' || ($_user?.permissions?.chat?.valves ?? true))}
			<div class="ml-1 flex gap-1.5 shrink-0">
				<Tooltip content={$i18n.t('Valves')} placement="top">
					<button
						type="button"
						id="model-valves-button"
						aria-label={$i18n.t('Valves')}
						class="bg-transparent hover:bg-gray-100 text-gray-700 dark:text-white dark:hover:bg-gray-800 rounded-full size-[1.875rem] flex justify-center items-center outline-hidden focus:outline-hidden"
						onclick={() => {
							onShowValves({
								type: 'function',
								id: session.selectedModelIds[0]?.split('.')[0] ?? null
							});
						}}
					>
						<Knobs className="size-4" strokeWidth="1.5" />
					</button>
				</Tooltip>
			</div>
		{/if}

		<div class="ml-1 flex gap-1.5 shrink-0">
			{#if (session.selectedToolIds ?? []).length > 0 && $visibleControls['chat.selected_tools']}
				<Tooltip
					content={$i18n.t('{{COUNT}} Available Tools', {
						COUNT: (session.selectedToolIds ?? []).length
					})}
				>
					<button
						class="translate-y-[0.5px] px-1 flex gap-1 items-center text-gray-600 dark:text-gray-300 hover:text-gray-700 dark:hover:text-gray-200 rounded-lg self-center transition"
						aria-label={$i18n.t('Available Tools')}
						type="button"
						onclick={() => onToggleToolsModal()}
					>
						<Wrench className="size-4" strokeWidth="1.75" />
						<span class="text-sm">{(session.selectedToolIds ?? []).length}</span>
					</button>
				</Tooltip>
			{/if}

			{#if (session.selectedSkillIds ?? []).length > 0 && $visibleControls['chat.selected_skills']}
				<Tooltip
					content={$i18n.t('{{COUNT}} Available Skills', {
						COUNT: (session.selectedSkillIds ?? []).length
					})}
				>
					<button
						class="translate-y-[0.5px] px-1 flex gap-1 items-center text-gray-600 dark:text-gray-300 hover:text-gray-700 dark:hover:text-gray-200 rounded-lg self-center transition"
						aria-label={$i18n.t('Available Skills')}
						type="button"
						onclick={() => onToggleSkillsModal()}
					>
						<Cube className="size-4" strokeWidth="1.75" />
						<span class="text-sm">{(session.selectedSkillIds ?? []).length}</span>
					</button>
				</Tooltip>
			{/if}

			{#if session.webSearchEnabled && showWebSearchButton && $visibleControls['chat.selected_web_search']}
				<Tooltip content={$i18n.t('Web Search')} placement="top">
					<button
						aria-label={$i18n.t('Web Search')}
						aria-pressed={session.webSearchEnabled}
						onclick={(e) => {
							e.preventDefault();
							session.webSearchEnabled = !session.webSearchEnabled;
						}}
						type="button"
						class="group p-[0.375rem] flex gap-1.5 items-center text-sm rounded-full transition-colors duration-300 focus:outline-hidden max-w-full overflow-hidden {session.webSearchEnabled ||
						($settings?.webSearch ?? false) === 'always'
							? ' text-sky-500 dark:text-sky-300 bg-sky-50 hover:bg-sky-100 dark:bg-sky-400/10 dark:hover:bg-sky-600/10 border border-sky-200/40 dark:border-sky-500/20'
							: 'bg-transparent text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 '}"
					>
						<GlobeAlt className="size-4" strokeWidth="1.75" />
						<div class="hidden group-hover:block">
							<XMark className="size-4" strokeWidth="1.75" />
						</div>
					</button>
				</Tooltip>
			{/if}

			{#if session.codeInterpreterEnabled && showCodeInterpreterButton && $visibleControls['chat.selected_code_interpreter']}
				<Tooltip content={$i18n.t('Code Interpreter')} placement="top">
					<button
						aria-label={session.codeInterpreterEnabled
							? $i18n.t('Disable Code Interpreter')
							: $i18n.t('Enable Code Interpreter')}
						aria-pressed={session.codeInterpreterEnabled}
						onclick={(e) => {
							e.preventDefault();
							session.codeInterpreterEnabled = !session.codeInterpreterEnabled;
						}}
						type="button"
						class=" group p-[0.375rem] flex gap-1.5 items-center text-sm transition-colors duration-300 max-w-full overflow-hidden {session.codeInterpreterEnabled
							? ' text-sky-500 dark:text-sky-300 bg-sky-50 hover:bg-sky-100 dark:bg-sky-400/10 dark:hover:bg-sky-700/10 border border-sky-200/40 dark:border-sky-500/20'
							: 'bg-transparent text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 '} {($settings?.highContrastMode ??
						false)
							? 'm-1'
							: 'focus:outline-hidden rounded-full'}"
					>
						<Terminal className="size-3.5" strokeWidth="2" />
						<div class="hidden group-hover:block">
							<XMark className="size-4" strokeWidth="1.75" />
						</div>
					</button>
				</Tooltip>
			{/if}

			{#each pendingOAuthTools as pendingTool (pendingTool.id)}
				<Tooltip content={$i18n.t('Click to connect')} placement="top">
					<button
						aria-label={`${$i18n.t('Click to connect')}: ${pendingTool.name}`}
						onclick={(e) => {
							e.preventDefault();
							oauthRedirectHandler(pendingTool, chatInputDraft);
						}}
						type="button"
						class="flex h-[1.875rem] min-w-0 max-w-full translate-y-[0.0625rem] items-center self-center gap-1 bg-transparent px-1 text-[0.8125rem] leading-none text-gray-600 transition-colors duration-150 hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gray-400 dark:text-gray-300 dark:hover:text-gray-100 dark:focus-visible:outline-gray-500"
					>
						<span class="truncate">{pendingTool.name}</span>
						<ArrowUpLeft className="size-3 shrink-0 rotate-90" strokeWidth="1.5" />
					</button>
				</Tooltip>
			{/each}
		</div>
	</div>

	<div class="self-end flex space-x-1 mr-1 min-w-0 gap-[0.03125rem]">
		<div class="flex min-w-0 max-w-[10rem] items-center sm:max-w-[13rem]">
			<ModelSelector
				bind:this={modelSelector}
				multipleEnabled={multipleModels}
				bind:selectedModels={session.selectedModels}
				{onModelSelect}
				showSetDefault={!session.history?.currentId}
				placement="auto"
				align="end"
				triggerClassName="items-center gap-1.5 rounded-lg pl-2 pr-1.5 py-1 text-[0.8125rem] font-normal text-gray-600 transition-colors duration-100 hover:bg-gray-50/40 hover:text-gray-700 dark:text-gray-300 dark:hover:bg-gray-800/40 dark:hover:text-gray-200"
			/>
		</div>
		<ModelControls
			selectedModels={session.selectedModelIds}
			bind:chatFiles={session.chatFiles}
			bind:params={session.params}
			{onParamChange}
		/>

		{#if isActive && (session.history.messages[session.history.currentId ?? '']?.user_id ?? $_user?.id) === $_user?.id && session.prompt === '' && session.files.length === 0}
			<div class=" flex items-center">
				<Tooltip content={$i18n.t('Stop')}>
					<button
						type="button"
						aria-label={$i18n.t('Stop')}
						class="bg-white hover:bg-gray-100 text-gray-800 dark:bg-gray-700 dark:text-white dark:hover:bg-gray-800 transition rounded-full p-[0.3125rem]"
						onclick={() => {
							stopResponse();
						}}
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 24 24"
							fill="currentColor"
							class="size-5"
						>
							<path
								fill-rule="evenodd"
								d="M2.25 12c0-5.385 4.365-9.75 9.75-9.75s9.75 4.365 9.75 9.75-4.365 9.75-9.75 9.75S2.25 17.385 2.25 12zm6-2.438c0-.724.588-1.312 1.313-1.312h4.874c.725 0 1.313.588 1.313 1.313v4.874c0 .725-.588 1.313-1.313 1.313H9.564a1.312 1.312 0 01-1.313-1.313V9.564z"
								clip-rule="evenodd"
							/>
						</svg>
					</button>
				</Tooltip>
			</div>
		{:else}
			<div class=" flex items-center">
				<Tooltip
					content={isProcessingInputFiles
						? $i18n.t('Waiting for upload...')
						: $i18n.t('Send message')}
				>
					<button
						id={inputId === 'chat-input' ? 'send-message-button' : `${inputId}-send-message-button`}
						aria-label={$i18n.t('Send message')}
						class="{!(session.prompt === '' && session.files.length === 0) &&
						!isProcessingInputFiles
							? 'bg-black text-white hover:bg-gray-900 dark:bg-white dark:text-black dark:hover:bg-gray-100 '
							: 'text-white bg-gray-200 dark:text-gray-900 dark:bg-gray-700 disabled'} transition rounded-full p-[0.3125rem] self-center"
						type="submit"
						disabled={isProcessingInputFiles ||
							(session.prompt === '' && session.files.length === 0)}
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							class="size-5"
						>
							<path
								fill-rule="evenodd"
								d="M8 14a.75.75 0 0 1-.75-.75V4.56L4.03 7.78a.75.75 0 0 1-1.06-1.06l4.5-4.5a.75.75 0 0 1 1.06 0l4.5 4.5a.75.75 0 0 1-1.06 1.06L8.75 4.56v8.69A.75.75 0 0 1 8 14Z"
								clip-rule="evenodd"
							/>
						</svg>
					</button>
				</Tooltip>
			</div>
		{/if}
	</div>
</div>
