<script lang="ts">
	import { copyEditorDraft } from '../copyEditorDraft.svelte';
	import { getChatVariablesPreview, serializeModelEditor } from './modelEditorSerializer';
	import ModelVersionBar from './ModelVersionBar.svelte';
	import ModelIdentitySection from './ModelIdentitySection.svelte';
	import ModelPromptVariablesSection from './ModelPromptVariablesSection.svelte';
	import ModelEditor from './ModelEditor.svelte';
	import ModelSettingsLabel from './ModelSettingsLabel.svelte';
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import { beforeNavigate, goto } from '$app/navigation';
	import { getModels } from '$lib/apis/models';
	import ModelHistory from './ModelHistory.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import DiffEditorModal from '$lib/components/common/DiffEditorModal.svelte';
	import { onMount, onDestroy, getContext, tick } from 'svelte';
	import { config, models, tools, user, settings, visibleControls } from '$lib/stores';
	import { WEAI_API_BASE_URL, WEAI_BASE_URL, DEFAULT_CAPABILITIES } from '$lib/constants';
	import { getTools } from '$lib/apis/tools';
	import { getSkills } from '$lib/apis/skills';
	import { getModelsDefaults } from '$lib/apis/configs';
	import { getLanguages } from '$lib/i18n';
	import {
		getBaseModelTags,
		updateModelAccessGrants,
		getModelTags,
		type ModelHistoryEntry,
		type ModelSnapshot
	} from '$lib/apis/models';
	import { uploadFile, deleteFileById } from '$lib/apis/files';
	import AdvancedParams from '$lib/components/chat/Settings/Advanced/AdvancedParams.svelte';
	import ModelControls from '$lib/components/admin/Settings/Models/ModelControls.svelte';

	import Knowledge from '$lib/components/workspace/Models/Knowledge.svelte';
	import ToolsSelector from '$lib/components/workspace/Models/ToolsSelector.svelte';
	import TypeaheadSelector from './TypeaheadSelector.svelte';
	import SkillsSelector from '$lib/components/workspace/Models/SkillsSelector.svelte';
	import Capabilities from '$lib/components/workspace/Models/Capabilities.svelte';
	import Textarea from '$lib/components/common/Textarea.svelte';

	import Spinner from '$lib/components/common/Spinner.svelte';

	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import ModelSettingsSection from './ModelSettingsSection.svelte';
	import ProviderDetails from './ProviderDetails.svelte';

	import LocalizedPromptSuggestions from './LocalizedPromptSuggestions.svelte';
	import PromptSuggestionsWithSlots from './PromptSuggestions.svelte';

	import AccessControlModal from '../common/AccessControlModal.svelte';

	import { copyToClipboard } from '$lib/utils/clipboard';

	import {
		modelControlTranslationSource,
		resolveLocalizedPromptSuggestions
	} from '$lib/utils/localizedContent';
	const i18n: any = getContext('i18n');
	const formId = `model-editor-${uuidv4()}`;
	let loading = $state(false);
	let historyMenu: ModelHistory = $state.raw();
	let selectedVersion: (ModelHistoryEntry & { snapshot: ModelSnapshot }) | null = $state(null);
	let selectingVersion = $state(false);
	let promotingVersion = $state(false);
	let commitMessage = $state('');
	let savedDraft = $state('');
	let defaultMeta: Record<string, any> = $state({});
	let allowNavigation = $state(false);
	let showDiscard = $state(false);
	let afterDiscard: (() => void) | null = $state(null);
	const discardThen = (action: () => void) => {
		if (!dirty) return action();
		afterDiscard = action;
		showDiscard = true;
	};
	beforeNavigate(({ cancel, to, willUnload }) => {
		if (readOnly || !dirty || allowNavigation) return;
		cancel();
		if (!willUnload && to)
			discardThen(() => {
				allowNavigation = true;
				goto(to.url.href);
			});
	});
	let backgroundFile: File | null = $state(null);
	let backgroundInput: HTMLInputElement = $state();
	let backgroundPreview: string | null = $state(null);
	const clearBackgroundPreview = () => {
		if (backgroundPreview) URL.revokeObjectURL(backgroundPreview);
		backgroundPreview = null;
	};
	onDestroy(clearBackgroundPreview);
	let success = false;
	let filesInputElement = $state.raw<HTMLInputElement>();
	let inputFiles = $state.raw<FileList>();
	let showSystemPrompt = $state(true);
	let showAdvanced = $state(false);
	let showPreview = $state(false);
	let customPromptDraft: any[] | null = $state(null);
	let showAccessControlModal = $state(false);
	let loaded = $state(false);
	// ///////////
	// model
	// ///////////
	let id = $state('');
	let name = $state('');
	let languages: { code: string; title: string }[] = $state([]);
	let editingLocale = $state('');
	let enableDescription = $state(true);
	let system = $state('');
	let showComparison = $state(false);
	let comparison: {
		id: string;
		modelId: string | undefined;
		versionId: string | null | undefined;
		content: string;
	} | null = $state(null);
	const compareRevision = () => {
		if (!loaded || readOnly || historical || loading || promotingVersion) return;
		comparison = { id, modelId: model?.id, versionId: model?.version_id, content: system };
		showComparison = true;
	};
	const applyComparison = (content: string) => {
		if (
			!comparison ||
			readOnly ||
			historical ||
			loading ||
			promotingVersion ||
			comparison.id !== id ||
			comparison.modelId !== model?.id ||
			comparison.versionId !== model?.version_id ||
			comparison.content !== system
		)
			throw new Error($i18n.t('The model has changed. Reopen the comparison before applying.'));
		system = content;
		showSystemPrompt = true;
	};
	let info: any = $state({
		id: '',
		base_model_id: null,
		name: '',
		meta: {
			profile_image_url: `${WEAI_BASE_URL}/static/favicon.png`,
			background_image_url: null as string | null,
			subagents: undefined as { model_ids: string[] } | undefined,
			description: '',
			i18n: {} as Record<string, Record<string, any>>,
			suggestion_prompts: null,
			tags: []
		},
		params: {
			system: ''
		}
	});
	let params: Record<string, any> = $state({
		system: ''
	});
	let knowledge = $state([]);
	let toolIds = $state([]);
	let subagents = $state({ model_ids: [] as string[] });
	let skillIds = $state([]);
	let skillsList = $state([]);
	let capabilities = $state({ ...DEFAULT_CAPABILITIES });
	let defaultFeatureIds = $state([]);
	let builtinTools: Record<string, boolean> = $state({});
	let accessGrants: any[] = $state([]);
	interface Props {
		onSubmit?: Function;
		onAccessUpdate?: Function;
		readOnly?: boolean;
		onBack?: null | Function;
		model?: any;
		providerModel?: unknown;
		edit?: boolean;
		admin?: boolean;
		preset?: boolean;
		suggestionTags?: { name: string }[];
	}
	let {
		onSubmit = () => {},
		onAccessUpdate = () => {},
		readOnly = false,
		onBack = null,
		model = $bindable(null),
		providerModel = null,
		edit = false,
		admin = false,
		preset = true,
		suggestionTags = $bindable([])
	}: Props = $props();
	const setLocalizedField = (field: string, value: string) => {
		if (!editingLocale) return;
		info.meta.i18n = {
			...(info.meta.i18n ?? {}),
			[editingLocale]: {
				...(info.meta.i18n?.[editingLocale] ?? {}),
				[field]: value
			}
		};
		info = info;
	};
	const clearLocalizedField = (field: string) => {
		if (!editingLocale || !info.meta.i18n?.[editingLocale]) return;
		const nextLocale = { ...info.meta.i18n[editingLocale] };
		delete nextLocale[field];
		const nextI18n = { ...(info.meta.i18n ?? {}) };
		if (Object.keys(nextLocale).length === 0) {
			delete nextI18n[editingLocale];
		} else {
			nextI18n[editingLocale] = nextLocale;
		}
		info.meta.i18n = nextI18n;
		info = info;
	};
	const getBaseModelItems = (models: any[] = []) => {
		const currentModelId = (model as any)?.id;
		return models
			.filter(
				(baseModel) =>
					(!currentModelId ||
						baseModel.id !== currentModelId ||
						(edit && baseModel.id === info.base_model_id)) &&
					(!baseModel?.preset || (edit && baseModel.id === info.base_model_id)) &&
					baseModel?.owned_by !== 'arena' &&
					!(baseModel?.direct ?? false) &&
					(includeHidden ||
						!(baseModel?.info?.meta?.hidden ?? false) ||
						baseModel.id === info.base_model_id)
			)
			.map((baseModel) => ({
				value: baseModel.id,
				label: baseModel.name,
				model: baseModel
			}));
	};
	const loadSuggestionTags = async () => {
		const res: string[] = await (preset ? getModelTags : getBaseModelTags)(
			localStorage.token
		).catch(() => []);
		suggestionTags = res.map((tag) => ({ name: tag }));
	};
	const preventReadOnlyEdit = (event: Event) => {
		if (readOnly && event.target instanceof Element && event.target.closest('fieldset:disabled')) {
			if (event instanceof KeyboardEvent && event.key === 'Tab') return;
			event.preventDefault();
			event.stopPropagation();
		}
	};
	const submitHandler = async () => {
		if (readOnly || loading || historical || (edit && !configurationChanged)) return;
		loading = true;
		if (id === '') {
			toast.error($i18n.t('Model ID is required.'));
			loading = false;
			return;
		}
		if (/\s/.test(id)) {
			toast.error($i18n.t('Model ID cannot contain whitespace.'));
			loading = false;
			return;
		}
		if (name === '') {
			toast.error($i18n.t('Model Name is required.'));
			loading = false;
			return;
		}
		if (preset && !info.base_model_id) {
			toast.error($i18n.t('Base Model is required.'));
			loading = false;
			return;
		}
		if (knowledge.some((item) => item.status === 'uploading')) {
			toast.error($i18n.t('Please wait until all files are uploaded.'));
			loading = false;
			return;
		}
		info = copyEditorDraft(modelInfo);
		let saveAttempted = false;
		let uploadedId: string | null = null;
		const previousBackground = info.meta.background_image_url;
		try {
			if (backgroundFile) {
				const uploaded = await uploadFile(localStorage.token, backgroundFile, null, false, false);
				if (!uploaded?.id) throw new Error($i18n.t('Failed to upload background image.'));
				uploadedId = uploaded.id;
				info.meta.background_image_url = `${WEAI_API_BASE_URL}/files/${uploaded.id}/content`;
			}
			saveAttempted = true;
			allowNavigation = true;
			const saved = await onSubmit({ ...info, commit_message: commitMessage || undefined });
			if (!saved) throw new Error($i18n.t('Failed to save model'));
			if (typeof saved === 'object') await loadModel(saved);
			commitMessage = '';
			backgroundFile = null;
			clearBackgroundPreview();
			await tick();
			savedDraft = JSON.stringify(modelInfo);
			allowNavigation = false;
		} catch (error: any) {
			info.meta.background_image_url = previousBackground;
			allowNavigation = false;
			// A lost response can follow a committed version. Keep its uploads until the outcome is known.
			if (!saveAttempted) {
				for (const fileId of [...(uploadedId ? [uploadedId] : [])]) {
					await deleteFileById(localStorage.token, fileId).catch(() => {});
				}
			}
			toast.error(`${error?.detail ?? error?.message ?? error}`);
		} finally {
			loading = false;
			success = false;
		}
	};
	const loadModel = async (value: any) => {
		customPromptDraft = null;
		model = value ? copyEditorDraft(value) : null;
		backgroundFile = null;
		commitMessage = '';
		editingLocale = '';
		clearBackgroundPreview();
		if (model) {
			model.meta ??= {};
			name = model.name;
			await tick();
			id = model.id;
			enableDescription = model?.meta?.description !== null;
			if (model.base_model_id) {
				const base_model = $models
					.filter(
						(m) =>
							(!('preset' in m && m.preset) && !('arena' in m && m.arena)) ||
							(edit && m.id === model.base_model_id)
					)
					.find((m) => [model.base_model_id, `${model.base_model_id}:latest`].includes(m.id));
				console.log('base_model', base_model);
				if (base_model) {
					model.base_model_id = base_model.id;
				} else if (!edit) {
					model.base_model_id = null;
				}
			}
			system = model?.params?.system ?? '';
			showSystemPrompt = !system.trim();
			params = { system: '', ...model?.params };
			params.stop = params?.stop
				? (typeof params.stop === 'string' ? params.stop.split(',') : (params?.stop ?? [])).join(
						','
					)
				: null;
			knowledge = (model?.meta?.knowledge ?? []).map((item) => {
				if (item?.collection_name && item?.type !== 'file') {
					return {
						id: item.collection_name,
						name: item.name,
						legacy: true
					};
				} else if (item?.collection_names) {
					return {
						name: item.name,
						type: 'collection',
						collection_names: item.collection_names,
						legacy: true
					};
				} else {
					return item;
				}
			});
			toolIds = model?.meta?.toolIds ?? [];
			subagents = { model_ids: model?.meta?.subagents?.model_ids ?? [] };
			skillIds = model?.meta?.skillIds ?? [];
			// Per-model overrides take precedence over admin defaults
			capabilities = {
				...DEFAULT_CAPABILITIES,
				...(defaultMeta.capabilities ?? {}),
				...(model?.meta?.capabilities ?? {})
			};
			defaultFeatureIds = model?.meta?.defaultFeatureIds ?? defaultMeta.defaultFeatureIds ?? [];
			builtinTools = model?.meta?.builtinTools ?? defaultMeta.builtinTools ?? {};
			accessGrants = model?.access_grants ?? [];
			info = copyEditorDraft(model);
			info.meta.i18n = info.meta.i18n ?? {};
		}
		await tick();
		savedDraft = JSON.stringify(modelInfo);
	};
	const productionHandler = async (value: any) => {
		await loadModel(value);
		try {
			models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections
						? ($settings?.directConnections ?? null)
						: null
				)
			);
		} catch (error) {
			toast.error(`${error}`);
		}
	};
	onMount(async () => {
		languages = await getLanguages();
		await tools.set((await getTools(localStorage.token).catch(() => null)) ?? []);
		skillsList = (await getSkills(localStorage.token).catch(() => null)) ?? [];
		if (suggestionTags.length === 0) {
			await loadSuggestionTags();
		}
		// Fetch admin-configured default model metadata so the editor
		// reflects the actual defaults rather than hardcoded values
		const modelsConfig = await getModelsDefaults(localStorage.token).catch(() => null);
		defaultMeta = modelsConfig?.DEFAULT_MODEL_METADATA ?? {};
		// Use admin defaults as base, falling back to hardcoded defaults
		capabilities = { ...DEFAULT_CAPABILITIES, ...(defaultMeta.capabilities ?? {}) };
		defaultFeatureIds = defaultMeta.defaultFeatureIds ?? [];
		builtinTools = defaultMeta.builtinTools ?? {};
		// Scroll to top 'workspace-container' element
		const workspaceContainer = document.getElementById('workspace-container');
		if (workspaceContainer) {
			workspaceContainer.scrollTop = 0;
		}
		await loadModel(model);
		loaded = true;
	});
	let historical = $derived(!!selectedVersion || selectingVersion);
	$effect(() => {
		if (!edit) {
			if (name) {
				id = name
					.replace(/\s+/g, '-')
					.replace(/[^a-zA-Z0-9-]/g, '')
					.toLowerCase();
			}
		}
	});
	let modelInfo = $derived(
		serializeModelEditor({
			info,
			id,
			name,
			params,
			edit,
			accessGrants,
			capabilities,
			subagents,
			enableDescription,
			knowledge,
			toolIds,
			skillIds,
			defaultFeatureIds,
			builtinTools,
			defaultMeta,
			system
		})
	);
	let configurationChanged = $derived(
		!!savedDraft && (JSON.stringify(modelInfo) !== savedDraft || !!backgroundFile)
	);
	let dirty = $derived(configurationChanged || (!!savedDraft && !!commitMessage));
	let reportedModel = $derived(
		providerModel ??
			$models.find((entry) => entry.id === (info.base_model_id || id)) ??
			(info.base_model_id ? null : model)
	);
	let modifiedParamCount = $derived(
		Object.entries(params).reduce((count, [key, value]) => {
			if (key === 'system' || key === 'model_controls') return count;
			if (key === 'custom_params') {
				return count + Object.keys(value ?? {}).filter((name) => name.trim()).length;
			}
			return count + (value != null && value !== '' ? 1 : 0);
		}, 0)
	);
	let translatedLocales = $derived(
		Object.entries(info?.meta?.i18n ?? {})
			.filter(([_, value]: [string, any]) => Object.keys(value ?? {}).length > 0)
			.map(([locale]) => locale)
	);
	let editingLocaleLabel = $derived(
		languages.find((language) => language.code === editingLocale)?.title
	);
	let localizedField = $derived(
		(field: string) => info?.meta?.i18n?.[editingLocale]?.[field] ?? ''
	);
	let chatVariablesPreview = $derived(getChatVariablesPreview(system ?? ''));
	let includeHidden = $derived(
		$user?.role === 'admin' || ($user?.permissions?.workspace?.models_hidden ?? false)
	);
	import type { NamedSlotComponent } from '$lib/components/common/namedSlotComponent';
	const PromptSuggestions = PromptSuggestionsWithSlots as unknown as NamedSlotComponent<
		typeof PromptSuggestionsWithSlots,
		'label'
	>;
</script>

{#if loaded}
	<DiffEditorModal
		bind:show={showComparison}
		initialContent={comparison?.content ?? ''}
		filePath="system-prompt.md"
		onApply={applyComparison}
	/>
	<input
		bind:this={backgroundInput}
		type="file"
		accept="image/png,image/jpeg,image/webp,image/gif"
		hidden
		onchange={async () => {
			const selected = backgroundInput.files?.[0];
			backgroundInput.value = '';
			if (!selected || readOnly || loading) return;
			loading = true;
			const candidate = URL.createObjectURL(selected);
			try {
				if (!['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(selected.type)) {
					throw new Error($i18n.t('Background image must be PNG, JPEG, WebP, or GIF.'));
				}
				if (selected.size > 5 * 1024 * 1024)
					throw new Error($i18n.t('Background image must be at most 5 MiB.'));
				const image = new Image();
				image.src = candidate;
				await image.decode();
				if (image.naturalWidth * image.naturalHeight > 25_000_000) {
					throw new Error($i18n.t('Background image must be at most 25 megapixels.'));
				}
				clearBackgroundPreview();
				backgroundPreview = candidate;
				backgroundFile = selected;
			} catch (error) {
				URL.revokeObjectURL(candidate);
				toast.error(error instanceof Error ? error.message : $i18n.t('Invalid background image.'));
			} finally {
				loading = false;
			}
		}}
	/>
	<ConfirmDialog
		bind:show={showDiscard}
		title={$i18n.t('Discard unsaved changes?')}
		message={$i18n.t('Your unsaved changes will be lost.')}
		onConfirm={() => {
			allowNavigation = true;
			afterDiscard?.();
		}}
	/>
	<AccessControlModal
		disabled={loading}
		bind:show={showAccessControlModal}
		bind:accessGrants
		accessRoles={preset ? ['read', 'write'] : ['read']}
		share={$user?.permissions?.sharing?.models || $user?.role === 'admin'}
		sharePublic={$user?.permissions?.sharing?.public_models || $user?.role === 'admin'}
		shareUsers={($user?.permissions?.access_grants?.allow_users ?? true) || $user?.role === 'admin'}
		allowGroups={($user?.permissions?.access_grants?.allow_groups ?? true) ||
			$user?.role === 'admin'}
		onChange={async (grants) => {
			if (edit && model?.id) {
				loading = true;
				try {
					const saved = await updateModelAccessGrants(
						localStorage.token,
						model.id,
						model.name,
						grants
					);
					model.access_grants = copyEditorDraft(saved.access_grants);
					accessGrants = copyEditorDraft(saved.access_grants);
					onAccessUpdate(saved);
					toast.success($i18n.t('Saved'));
				} catch (error) {
					accessGrants = copyEditorDraft(model.access_grants ?? []);
					toast.error(`${error?.detail ?? error}`);
				} finally {
					loading = false;
				}
			}
		}}
	/>
	<div class="flex h-full min-h-0 w-full flex-col">
		<ModelVersionBar
			bind:historyMenu
			bind:selectedVersion
			bind:selectingVersion
			bind:promotingVersion
			bind:allowNavigation
			{discardThen}
			bind:showAccessControlModal
			{languages}
			bind:editingLocale
			{readOnly}
			{onBack}
			{model}
			{edit}
			{admin}
			{productionHandler}
			{historical}
			{dirty}
			{translatedLocales}
		/>
		{#if selectingVersion}
			<div class="flex flex-1 justify-center py-8"><Spinner variant="brand" /></div>
		{:else if selectedVersion}
			<section aria-label={$i18n.t('Model version preview')} class="min-h-0 flex-1">
				{#key selectedVersion.id}
					<ModelEditor
						model={{ id: model.id, ...selectedVersion.snapshot }}
						edit
						readOnly
						{admin}
						preset={!!selectedVersion.snapshot.base_model_id}
					/>
				{/key}
			</section>
			<div class="flex shrink-0 justify-end py-2" class:px-1={admin} class:px-3={!admin}>
				<button
					type="button"
					class="flex h-7 items-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
					disabled={promotingVersion}
					onclick={() => historyMenu.requestPromotion()}
				>
					{$i18n.t('Set as Production')}
				</button>
			</div>
		{/if}
		<div
			class:hidden={historical}
			class="min-h-0 w-full flex-1 overflow-y-auto px-1 scrollbar-hover"
		>
			<input
				bind:this={filesInputElement}
				bind:files={inputFiles}
				type="file"
				hidden
				accept="image/*"
				onchange={() => {
					let reader = new FileReader();
					reader.onload = (event) => {
						let originalImageUrl = `${event.target?.result}`;
						// For animated formats (gif, webp), skip resizing to preserve animation
						const fileType = (inputFiles[0] as any)?.['type'];
						if (fileType === 'image/gif' || fileType === 'image/webp') {
							info.meta.profile_image_url = originalImageUrl;
							inputFiles = null;
							filesInputElement.value = '';
							return;
						}
						const img = new Image();
						img.src = originalImageUrl;
						img.onload = function () {
							const canvas = document.createElement('canvas');
							const ctx = canvas.getContext('2d');
							// Calculate the aspect ratio of the image
							const aspectRatio = img.width / img.height;
							// Calculate the new width and height to fit within 100x100
							let newWidth, newHeight;
							if (aspectRatio > 1) {
								newWidth = 250 * aspectRatio;
								newHeight = 250;
							} else {
								newWidth = 250;
								newHeight = 250 / aspectRatio;
							}
							// Set the canvas size
							canvas.width = 250;
							canvas.height = 250;
							// Calculate the position to center the image
							const offsetX = (250 - newWidth) / 2;
							const offsetY = (250 - newHeight) / 2;
							// Draw the image on the canvas
							ctx.drawImage(img, offsetX, offsetY, newWidth, newHeight);
							// Get the base64 representation of the compressed image
							const compressedSrc = canvas.toDataURL('image/webp', 0.8);
							// Display the compressed image
							info.meta.profile_image_url = compressedSrc;
							inputFiles = null;
							filesInputElement.value = '';
						};
					};
					if (
						inputFiles &&
						inputFiles.length > 0 &&
						['image/gif', 'image/webp', 'image/jpeg', 'image/png', 'image/svg+xml'].includes(
							(inputFiles[0] as any)?.['type']
						)
					) {
						reader.readAsDataURL(inputFiles[0]);
					} else {
						console.log(`Unsupported File Type '${(inputFiles[0] as any)?.['type']}'.`);
						inputFiles = null;
					}
				}}
			/>
			{#if !edit || (edit && model)}
				<!-- svelte-ignore a11y_no_noninteractive_element_interactions (Capture listeners block changes from custom controls in read_only fieldsets.) -->
				<form
					id={formId}
					class="flex w-full flex-col gap-2.5 md:flex-row"
					onclickcapture={preventReadOnlyEdit}
					onkeydowncapture={preventReadOnlyEdit}
					onpointerdowncapture={preventReadOnlyEdit}
					onsubmit={(event) => {
						event.preventDefault();
						submitHandler();
					}}
				>
					<div class="w-full px-1">
						<ModelIdentitySection
							{loading}
							bind:backgroundFile
							{backgroundInput}
							{backgroundPreview}
							{clearBackgroundPreview}
							{filesInputElement}
							bind:id
							bind:name
							{editingLocale}
							bind:enableDescription
							bind:info
							{readOnly}
							{edit}
							{preset}
							{suggestionTags}
							{setLocalizedField}
							{clearLocalizedField}
							{getBaseModelItems}
							{editingLocaleLabel}
							{localizedField}
							{includeHidden}
						/>
						<div class="px-2.5 md:px-4">
							{#if $user?.role === 'admin' && !readOnly}
								<div class="mt-2">
									<ProviderDetails model={reportedModel} />
								</div>
							{/if}
							<section class="mt-4">
								<ModelPromptVariablesSection
									{loading}
									{promotingVersion}
									bind:showSystemPrompt
									bind:system
									{compareRevision}
									{readOnly}
									{historical}
									{chatVariablesPreview}
								/>
								<!-- Previous labels retained for i18n extraction: {$i18n.t('Model Params')} -->
								<div class="mt-2 space-y-0.5">
									<button
										type="button"
										class="grid w-full grid-cols-[7rem_minmax(0,1fr)_auto] items-center gap-2 rounded-md px-1 py-1.5 text-start text-xs font-normal focus-visible:outline focus-visible:outline-2 sm:grid-cols-[8rem_minmax(0,1fr)_auto]"
										aria-expanded={showAdvanced}
										onclick={() => (showAdvanced = !showAdvanced)}
									>
										<span class="font-normal text-gray-600 dark:text-gray-400"
											><ModelSettingsLabel
												label={$i18n.t('Advanced Params')}
												description={$i18n.t(
													'Override generation settings such as temperature, token limits, and sampling. Unmodified settings use the provider defaults.'
												)}
											/></span
										>
										<span class="text-gray-900 dark:text-gray-100">
											<!-- Previous non-plural key retained for i18n extraction: {$i18n.t('{{count}} modified')} -->
											{modifiedParamCount
												? $i18n.t('{{count}} modified', { count: modifiedParamCount })
												: $i18n.t('Default')}
										</span>
										<ChevronRight
											className={`size-3 text-gray-400 transition-transform ${showAdvanced ? 'rotate-90' : ''}`}
										/>
									</button>
									{#if showAdvanced}
										<fieldset disabled={readOnly} class="min-w-0 my-2 pl-3">
											<AdvancedParams admin={true} custom={true} layout="grid" bind:params />
										</fieldset>
									{/if}
									<fieldset disabled={readOnly} class="min-w-0">
										{#if !editingLocale}
											<ModelControls bind:controls={params.model_controls} />
										{:else if Object.keys(params.model_controls ?? {}).length}
											{@const fields = modelControlTranslationSource(params.model_controls ?? {})}
											{@const customized = Object.keys(fields).some((key) =>
												info.meta.i18n?.[editingLocale]?.[key]?.trim()
											)}
											<ModelSettingsSection
												label={$i18n.t('Model controls')}
												description={$i18n.t(
													'Let people choose approved parameter presets in chat.'
												)}
												summary={customized ? $i18n.t('Custom') : $i18n.t('Default')}
											>
												{#each Object.entries(fields) as [key, original] (key)}
													<div
														class="rounded-xl px-2 py-1.5 focus-within:bg-gray-50 dark:focus-within:bg-gray-850 {info.meta.i18n?.[
															editingLocale
														]?.[key]?.trim()
															? ''
															: 'opacity-60 focus-within:opacity-100'}"
													>
														<Textarea
															className="min-h-5 w-full min-w-0 resize-none overflow-hidden bg-transparent text-[0.8125rem] font-normal leading-5 text-gray-900 outline-hidden placeholder:text-gray-500 dark:text-gray-100 dark:placeholder:text-gray-400"
															placeholder={original}
															value={info.meta.i18n?.[editingLocale]?.[key] ?? ''}
															onInput={(event) =>
																setLocalizedField(
																	key,
																	(event.currentTarget as HTMLTextAreaElement).value
																)}
														/>
													</div>
												{/each}
												{#if customized}
													<div
														class="flex justify-end px-2 py-1 text-xs text-gray-500 dark:text-gray-400"
													>
														<button
															type="button"
															class="hover:text-gray-900 disabled:opacity-40 dark:hover:text-gray-100"
															onclick={() => Object.keys(fields).forEach(clearLocalizedField)}
															>{$i18n.t('Use default')}</button
														>
													</div>
												{/if}
											</ModelSettingsSection>
										{/if}
									</fieldset>
								</div>
							</section>
							<fieldset disabled={readOnly} class="min-w-0">
								<section class="mt-0.5">
									<ModelSettingsSection
										label={$i18n.t('Prompts')}
										description={$i18n.t(
											'Set the starter suggestions people see when opening a new chat with this model.'
										)}
										summary={editingLocale
											? Array.isArray(info.meta.i18n?.[editingLocale]?.suggestion_prompts)
												? $i18n.t('Custom')
												: $i18n.t('Default')
											: info.meta.suggestion_prompts == null
												? $i18n.t('Default')
												: `${$i18n.t('Custom')} · ${info.meta.suggestion_prompts.length}`}
									>
										{#if editingLocale}
											<LocalizedPromptSuggestions
												promptSuggestions={info.meta.suggestion_prompts ??
													resolveLocalizedPromptSuggestions(
														$config?.default_prompt_suggestions,
														$config?.default_prompt_suggestions_i18n ?? {},
														editingLocale,
														(key) => $i18n.t(key)
													)}
												bind:localizedPromptSuggestions={info.meta.i18n}
												locale={editingLocale}
												localeLabel={editingLocaleLabel}
												disabled={readOnly}
											/>
										{:else if info.meta.suggestion_prompts != null}
											<PromptSuggestions
												bind:promptSuggestions={info.meta.suggestion_prompts}
												disabled={readOnly}
											>
												{#snippet label()}
													<button
														disabled={readOnly}
														type="button"
														class="hover:text-gray-900 disabled:opacity-40 dark:hover:text-gray-100"
														onclick={() => {
															customPromptDraft = copyEditorDraft(info.meta.suggestion_prompts);
															info.meta.suggestion_prompts = null;
														}}>{$i18n.t('Use default')}</button
													>
												{/snippet}
											</PromptSuggestions>
										{:else}
											<div
												class="flex items-center justify-between gap-3 px-1 py-1 text-xs text-gray-500 dark:text-gray-400"
											>
												<span>{$i18n.t('Using default prompt suggestions')}</span>
												<button
													type="button"
													class="shrink-0 hover:text-gray-900 dark:hover:text-gray-100"
													onclick={() => {
														info.meta.suggestion_prompts = customPromptDraft ?? [
															{ content: '', title: ['', ''] }
														];
													}}>{$i18n.t('Customize')}</button
												>
											</div>
										{/if}
									</ModelSettingsSection>
								</section>
								<hr class="my-3 border-gray-100/60 dark:border-gray-850/60" />
								<div class="my-3 space-y-0.5">
									<Knowledge bind:selectedItems={knowledge} disabled={readOnly} />
									<ToolsSelector
										bind:selectedToolIds={toolIds}
										tools={$tools ?? []}
										disabled={readOnly}
									/>
									<SkillsSelector
										bind:selectedSkillIds={skillIds}
										skills={skillsList}
										disabled={readOnly}
									/>
								</div>
								<div class="space-y-0.5">
									<Capabilities
										bind:capabilities
										bind:defaultFeatureIds
										bind:builtinTools
										disabled={readOnly}
									/>
									{#if $config?.features?.enable_subagents && capabilities.builtin_tools && builtinTools.subagents !== false && $visibleControls['model_editor.tools.subagents']}
										<ModelSettingsSection
											label={$i18n.t('settings.admin.models.builtinTools.subagents.label')}
											description={$i18n.t(
												'Models this model can delegate to. Users must have access to them. Leave empty to use the current model.'
											)}
											summary={subagents.model_ids
												.map((id) => $models.find((model) => model.id === id)?.name || id)
												.join(', ') || $i18n.t('Current Model')}
										>
											<TypeaheadSelector
												id="model-subagents"
												label={$i18n.t('Models')}
												items={($models ?? [])
													.filter((model) => !('direct' in model && model.direct))
													.map((model) => ({
														id: model.id,
														name: model.name,
														meta: model.info?.meta
													}))}
												selectedIds={subagents.model_ids}
												disabled={readOnly}
												placeholder={$i18n.t('Search Models')}
												emptyLabel={$i18n.t('No models found')}
												variant="dropdown"
												onSelect={(e) => {
													subagents.model_ids = subagents.model_ids.includes(e.detail.id)
														? subagents.model_ids.filter((id) => id !== e.detail.id)
														: [...subagents.model_ids, e.detail.id];
												}}
												onEnableAll={(e) => {
													subagents.model_ids = [
														...new Set([
															...subagents.model_ids,
															...e.detail.map((model) => model.id)
														])
													];
												}}
												onClear={() => (subagents.model_ids = [])}
											/>
										</ModelSettingsSection>
									{/if}
								</div>
							</fieldset>
							<div class="my-2 text-xs text-gray-400 dark:text-gray-500">
								<div
									class="flex w-full items-center gap-2 {($settings?.highContrastMode ?? false)
										? ''
										: 'opacity-30 transition-opacity hover:opacity-60 focus-within:opacity-60'}"
								>
									<button
										type="button"
										class="flex h-7 min-w-0 flex-1 items-center justify-between gap-3 rounded-sm text-start text-xs focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2"
										aria-expanded={showPreview}
										onclick={() => (showPreview = !showPreview)}
									>
										<span class="font-normal">{$i18n.t('JSON Preview')}</span>
										<span aria-hidden="true">{showPreview ? $i18n.t('Hide') : $i18n.t('Show')}</span
										>
									</button>
									<button
										class="px-1.5 py-0.5 text-xs flex rounded-sm"
										type="button"
										onclick={async () => {
											const copied = await copyToClipboard(
												JSON.stringify(readOnly ? model : modelInfo, null, 2)
											);
											if (copied) {
												toast.success($i18n.t('Copied to clipboard'));
											}
										}}
									>
										{$i18n.t('Copy')}
									</button>
								</div>
								{#if showPreview}
									<div class="pt-2">
										<textarea
											aria-label={$i18n.t('JSON Preview')}
											class="w-full bg-transparent text-xs leading-5 outline-hidden resize-none font-normal text-gray-900 dark:text-gray-100"
											rows="8"
											value={JSON.stringify(readOnly ? model : modelInfo, null, 2)}
											disabled
											readonly
										></textarea>
									</div>
								{/if}
							</div>
						</div>
					</div>
				</form>
			{/if}
		</div>
		{#if !readOnly && !historical && (!edit || model)}
			<div
				class="flex shrink-0 items-center justify-end gap-2 py-2"
				class:px-1={admin}
				class:px-3={!admin}
			>
				{#if edit}
					<input
						form={formId}
						type="text"
						aria-label={$i18n.t('Commit message')}
						placeholder={$i18n.t('Describe this change')}
						class="min-w-0 flex-1 border-0 bg-transparent px-1 text-xs outline-hidden focus:ring-0"
						bind:value={commitMessage}
					/>
				{/if}
				<button
					form={formId}
					class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
					type="submit"
					disabled={loading || (edit && !configurationChanged)}
				>
					{edit ? $i18n.t('Save & Update') : $i18n.t('Save & Create')}
					{#if loading}<Spinner className="size-3" />{/if}
				</button>
			</div>
		{/if}
	</div>
{:else}
	<div class="flex h-full w-full items-center justify-center" role="status">
		<Spinner variant="brand" />
		<span class="sr-only">{$i18n.t('Loading...')}</span>
	</div>
{/if}
