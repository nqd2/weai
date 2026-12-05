<script lang="ts">
	import { getContext, tick } from 'svelte';
	import type { PickedDriveFile } from '$lib/utils/google-drive-picker';
	import { getChatSessionContext } from '../chatSessionState.svelte';
	import ToolServersModal from '../ToolServersModal.svelte';
	import SkillsModal from '../SkillsModal.svelte';
	import InputVariablesModal from './InputVariablesModal.svelte';
	import ValvesModal from '../../workspace/common/ValvesModal.svelte';
	import InputModal from '../../common/InputModal.svelte';
	import GoogleDrivePickerModal from '../GoogleDrivePickerModal.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const session = getChatSessionContext();

	interface ComposerModalsProps {
		showComparison?: boolean;
		ComparisonModal?: typeof import('../../common/DiffEditorModal.svelte').default | null;
		comparisonTarget?: { content: string } | null;
		applyComparisonToPrompt?: (content: string) => Promise<void> | void;
		showTools?: boolean;
		showSkills?: boolean;
		showInputVariablesModal?: boolean;
		inputVariables?: Record<string, any>;
		onSaveInputVariables?: (values: Record<string, any>) => void;
		showValvesModal?: boolean;
		selectedValvesType?: string;
		selectedValvesItemId?: string | null;
		onValvesClosed?: () => void;
		showInputModal?: boolean;
		inputContent?: any;
		onInputModalTyping?: (event: Event) => void;
		onInputModalChange?: (content: { html: string; json: any; md: string }) => void;
		onInputModalClose?: () => Promise<void> | void;
		showDrivePickerModal?: boolean;
		onSelectDriveFiles?: (files: PickedDriveFile[]) => void;
		onDriveAuthError?: () => void;
		oauthRedirectHandler?: (tool: any, draft?: any) => void;
		chatInputDraft?: any;
	}

	let {
		showComparison = $bindable(false),
		ComparisonModal = null,
		comparisonTarget = null,
		applyComparisonToPrompt = () => {},
		showTools = $bindable(false),
		showSkills = $bindable(false),
		showInputVariablesModal = $bindable(false),
		inputVariables = {},
		onSaveInputVariables = () => {},
		showValvesModal = $bindable(false),
		selectedValvesType = 'tool',
		selectedValvesItemId = null,
		onValvesClosed = () => {},
		showInputModal = $bindable(false),
		inputContent = $bindable<any>(null),
		onInputModalTyping = () => {},
		onInputModalChange = () => {},
		onInputModalClose = async () => {},
		showDrivePickerModal = $bindable(false),
		onSelectDriveFiles = () => {},
		onDriveAuthError = () => {},
		oauthRedirectHandler = () => {},
		chatInputDraft = {}
	}: ComposerModalsProps = $props();
</script>

{#if showComparison && ComparisonModal}
	<ComparisonModal
		bind:show={showComparison}
		title={$i18n.t('Compare text')}
		initialContent={comparisonTarget?.content ?? ''}
		applyLabel={$i18n.t('Use in prompt')}
		applyDescription={$i18n.t('Uses the proposed revision as your prompt.')}
		discardMessage={$i18n.t(
			'Your comparison changes will be discarded. Your prompt will stay unchanged.'
		)}
		onApply={applyComparisonToPrompt}
	/>
{/if}

<ToolServersModal
	bind:show={showTools}
	selectedToolIds={session.selectedToolIds}
	onConnect={(id: string) =>
		oauthRedirectHandler({ id, serverId: id.split(':').at(-1), authType: 'mcp' }, chatInputDraft)}
/>
<SkillsModal bind:show={showSkills} selectedSkillIds={session.selectedSkillIds} />

<InputVariablesModal
	bind:show={showInputVariablesModal}
	variables={inputVariables}
	onSave={onSaveInputVariables}
/>

<ValvesModal
	bind:show={showValvesModal}
	userValves={true}
	type={selectedValvesType}
	id={selectedValvesItemId ?? null}
	on:save={async () => {
		await tick();
	}}
	on:close={() => {
		onValvesClosed();
	}}
/>

<InputModal
	bind:show={showInputModal}
	oninput={onInputModalTyping}
	bind:value={session.prompt}
	bind:inputContent
	onChange={onInputModalChange}
	onClose={onInputModalClose}
/>

<GoogleDrivePickerModal
	bind:show={showDrivePickerModal}
	multiselect={true}
	on:select={(e) => onSelectDriveFiles(e.detail)}
	on:authError={() => onDriveAuthError()}
/>
