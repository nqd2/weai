<script lang="ts">
	import { useSortableList } from './Models/useSortableList';
	import {
		isPublicModel,
		isSharedModel,
		isPresetModel,
		modelTags,
		listenForShift
	} from '$lib/components/workspace/Models/modelListActions';
	import ModelAdminToolbar from './Models/ModelAdminToolbar.svelte';
	import ModelAdminRow from './Models/ModelAdminRow.svelte';

	import fileSaver from 'file-saver';
	const { saveAs } = fileSaver;
	import { onMount, getContext, tick } from 'svelte';
	const i18n: any = getContext('i18n');
	import {
		config,
		models as _models,
		pinnedModels,
		settings,
		showSettings,
		user
	} from '$lib/stores';
	import {
		createNewModel,
		deleteAllModels,
		deleteModelById,
		getAllModels,
		getModelById,
		exportModels,
		toggleModelById,
		updateModelById,
		updateModelAccessGrants,
		importModels
	} from '$lib/apis/models';
	import { copyToClipboard } from '$lib/utils/clipboard';
	import { updateUserSettings } from '$lib/apis/users';
	import { getModels } from '$lib/apis/models';
	import { getModelsConfig, setModelsConfig } from '$lib/apis/configs';
	import { isTextGenerationModel } from '$lib/utils/textModels';

	import Spinner from '$lib/components/common/Spinner.svelte';

	import ModelEditor from '$lib/components/workspace/Models/ModelEditor.svelte';
	import { toast } from 'svelte-sonner';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import ManageModelsModal from './Models/ManageModelsModal.svelte';
	import ModelDefaultsPanel from './Models/ModelDefaultsPanel.svelte';
	import ModelRoutingPanel from './Models/ModelRoutingPanel.svelte';

	import { goto } from '$app/navigation';

	type ModelListItem = { id: string; name?: string };
	let shiftKey = $state(false);
	interface Props {
		tabState?: Record<string, unknown> | null;
	}
	let { tabState = $bindable() }: Props = $props();
	let modelsImportInProgress = $state(false);
	let importFiles = $state.raw<FileList>();
	let modelsImportInputElement: HTMLInputElement = $state();
	let tagsContainerElement: HTMLDivElement = $state();
	let models = $state(null);
	let modelsConfig = null;
	let modelOrderList: string[] = $state([]);
	let defaultModelIds: string[] = $state([]);
	let defaultPinnedModelIds: string[] = $state([]);
	let savedModels: ModelListItem[] = $state([]);
	let allModels: ModelListItem[] = $state([]);
	let availableModelIds = $state(new Set<string>());
	let selectedModelId: string | null = $state(null);
	let showManageModal = $state(false);
	let showResetModal = $state(false);
	let showDeleteModal = $state(false);
	let modelToDelete: ModelListItem | null = $state(null);
	let savingModelOrder = $state(false);
	let savingModelsSettings = $state(false);
	let modelOrderDirty = $state(false);
	let modelDefaultsPanel = $state(null);
	let modelDefaultsDirty = $state(false);
	let viewOption = $state('available');
	let tags: string[] = $state([]);
	let selectedTag = $state('');
	const canResetModel = (model: ModelListItem | null) =>
		!!model && !isPresetModel(model) && availableModelIds.has(model.id);
	const modelAccessLabel = (model) => {
		if (isPublicModel(model)) {
			return $i18n.t('Public');
		}
		if (isSharedModel(model)) {
			return $i18n.t('Shared');
		}
		return $i18n.t('Private');
	};
	const modelAccessClass = (model) => {
		if (isPublicModel(model)) {
			return 'text-[#4f7a5a] dark:text-[#8db395]';
		}
		if (isSharedModel(model)) {
			return 'text-[#4f6f93] dark:text-[#8ba6c6]';
		}
		return 'text-gray-500 dark:text-gray-400';
	};
	let searchValue = $state('');
	const INITIAL_VISIBLE_MODELS = 60;
	const VISIBLE_MODELS_STEP = 60;
	let visibleModelCount = $state(INITIAL_VISIBLE_MODELS);
	const enableAllHandler = async () => {
		const modelsToEnable = filteredModels.filter((m) => !(m.is_active ?? true));
		// Optimistic UI update
		modelsToEnable.forEach((m) => (m.is_active = true));
		models = models;
		// Sync with server
		await Promise.all(
			modelsToEnable.map((model) => upsertModelHandler(model, { is_active: true }, false))
		);
		await tick();
		await init();
	};
	const disableAllHandler = async () => {
		const modelsToDisable = filteredModels.filter((m) => m.is_active ?? true);
		// Optimistic UI update
		modelsToDisable.forEach((m) => (m.is_active = false));
		models = models;
		// Sync with server
		await Promise.all(
			modelsToDisable.map((model) => upsertModelHandler(model, { is_active: false }, false))
		);
		await tick();
		await init();
	};
	const showAllHandler = async () => {
		const modelsToShow = filteredModels.filter((m) => m?.meta?.hidden === true);
		// Optimistic UI update
		modelsToShow.forEach((m) => {
			m.meta = { ...m.meta, hidden: false };
		});
		models = models;
		// Sync with server
		await Promise.all(
			modelsToShow.map((model) =>
				upsertModelHandler(model, { meta: { ...model.meta, hidden: false } }, false)
			)
		);
		toast.success($i18n.t('All models are now visible'));
		await tick();
		await init();
	};
	const hideAllHandler = async () => {
		const modelsToHide = filteredModels.filter((m) => !(m?.meta?.hidden ?? false));
		// Optimistic UI update
		modelsToHide.forEach((m) => {
			m.meta = { ...m.meta, hidden: true };
		});
		models = models;
		// Sync with server
		await Promise.all(
			modelsToHide.map((model) =>
				upsertModelHandler(model, { meta: { ...model.meta, hidden: true } }, false)
			)
		);
		toast.success($i18n.t('All models are now hidden'));
		await tick();
		await init();
	};
	const downloadModels = async (models) => {
		try {
			const exported = [];
			for (const model of models) exported.push(await getPortableModel(model));
			models = exported;
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
			return;
		}
		let blob = new Blob([JSON.stringify(models)], {
			type: 'application/json'
		});
		saveAs(blob, `models-export-${Date.now()}.json`);
	};
	const init = async () => {
		models = null;
		modelsConfig = await getModelsConfig(localStorage.token);
		modelOrderList = modelsConfig?.MODEL_ORDER_LIST ?? [];
		defaultModelIds = (modelsConfig?.DEFAULT_MODELS ?? '').split(',').filter((id) => id);
		defaultPinnedModelIds = (modelsConfig?.DEFAULT_PINNED_MODELS ?? '')
			.split(',')
			.filter((id) => id);
		savedModels = await getAllModels(localStorage.token);
		tags = [...new Set(savedModels.flatMap(modelTags))].sort();
		if (selectedTag && !tags.includes(selectedTag)) {
			selectedTag = '';
		}
		allModels = await getModels(localStorage.token);
		const providerModels = await getModels(localStorage.token, null, true);
		const allModelIds = new Set<string>(allModels.map((model: ModelListItem) => model.id));
		allModels = [
			...allModels,
			...providerModels.filter((model: ModelListItem) => !allModelIds.has(model.id))
		];
		availableModelIds = new Set(allModels.map((model) => model.id));
		allModels.push(
			...savedModels.filter(
				(model) =>
					!availableModelIds.has(model.id) && (isPresetModel(model) || isTextGenerationModel(model))
			)
		);
		models = allModels.map((m: ModelListItem) => {
			const savedModel = savedModels.find((model: ModelListItem) => model.id === m.id);
			if (savedModel) {
				return {
					...m,
					...savedModel
				};
			} else {
				return {
					...m,
					id: m.id,
					name: m.name,
					is_active: true
				};
			}
		});
		modelOrderList = [
			...modelOrderList.filter((id) => models.some((model) => model.id === id)),
			...models
				.map((model) => model.id)
				.filter((id) => !modelOrderList.includes(id))
				.sort((a, b) => a.localeCompare(b))
		];
		modelOrderDirty = false;
		_models.set(
			await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
			)
		);
	};
	const saveModelOrder = async (orderedModelIds: string[]) => {
		savingModelOrder = true;
		const res = await setModelsConfig(localStorage.token, {
			DEFAULT_MODELS: defaultModelIds.join(','),
			DEFAULT_PINNED_MODELS: defaultPinnedModelIds.join(','),
			MODEL_ORDER_LIST: orderedModelIds,
			DEFAULT_MODEL_METADATA: modelsConfig?.DEFAULT_MODEL_METADATA ?? null,
			DEFAULT_MODEL_PARAMS: modelsConfig?.DEFAULT_MODEL_PARAMS ?? null
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			modelsConfig = res;
			modelOrderDirty = false;
			toast.success($i18n.t('Model order saved successfully'));
			_models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
				)
			);
		}
		savingModelOrder = false;
	};
	const saveModelsSettings = async () => {
		savingModelsSettings = true;
		if (modelOrderDirty) {
			await saveModelOrder(modelOrderList);
		}
		if (modelDefaultsDirty) {
			await modelDefaultsPanel?.save();
		}
		savingModelsSettings = false;
	};
	const saveModelDefaults = async (
		nextDefaultModelIds: string[],
		nextDefaultPinnedModelIds: string[],
		successMessage: string
	) => {
		const previousDefaultModelIds = defaultModelIds;
		const previousDefaultPinnedModelIds = defaultPinnedModelIds;
		defaultModelIds = nextDefaultModelIds;
		defaultPinnedModelIds = nextDefaultPinnedModelIds;
		const res = await setModelsConfig(localStorage.token, {
			DEFAULT_MODELS: nextDefaultModelIds.join(','),
			DEFAULT_PINNED_MODELS: nextDefaultPinnedModelIds.join(','),
			MODEL_ORDER_LIST: modelsConfig?.MODEL_ORDER_LIST ?? [],
			DEFAULT_MODEL_METADATA: modelsConfig?.DEFAULT_MODEL_METADATA ?? null,
			DEFAULT_MODEL_PARAMS: modelsConfig?.DEFAULT_MODEL_PARAMS ?? null
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			modelsConfig = res;
			toast.success(successMessage);
		} else {
			defaultModelIds = previousDefaultModelIds;
			defaultPinnedModelIds = previousDefaultPinnedModelIds;
		}
	};
	const toggleDefaultModelHandler = async (model) => {
		const isSelected = defaultModelIdSet.has(model.id);
		const nextDefaultModelIds = isSelected
			? defaultModelIds.filter((id) => id !== model.id)
			: [...new Set([...defaultModelIds, model.id])];
		await saveModelDefaults(
			nextDefaultModelIds,
			defaultPinnedModelIds,
			isSelected
				? $i18n.t('Model removed from selected models')
				: $i18n.t('Model added to selected models')
		);
	};
	const toggleDefaultPinnedModelHandler = async (model) => {
		const isPinned = defaultPinnedModelIdSet.has(model.id);
		const nextDefaultPinnedModelIds = isPinned
			? defaultPinnedModelIds.filter((id) => id !== model.id)
			: [...new Set([...defaultPinnedModelIds, model.id])];
		await saveModelDefaults(
			defaultModelIds,
			nextDefaultPinnedModelIds,
			isPinned
				? $i18n.t('Model removed from pinned models')
				: $i18n.t('Model added to pinned models')
		);
	};
	const positionChangeHandler = async (event) => {
		const { oldIndex, newIndex, item } = event;
		if (oldIndex === undefined || newIndex === undefined || oldIndex === newIndex) {
			return;
		}
		const parent = item.parentNode;
		const target = parent.children[oldIndex < newIndex ? oldIndex : oldIndex + 1];
		parent.insertBefore(item, target);
		// Anchor on the visible neighbor so filtered-out models keep their place
		const movedModelId = filteredModels[oldIndex].id;
		const anchorModelId = filteredModels[newIndex].id;
		const reorderedIds = modelOrderList.filter((id) => id !== movedModelId);
		const anchorIndex = reorderedIds.indexOf(anchorModelId);
		reorderedIds.splice(oldIndex < newIndex ? anchorIndex + 1 : anchorIndex, 0, movedModelId);
		modelOrderList = reorderedIds;
		modelOrderDirty = true;
	};
	const upsertModelHandler = async (model, overrides = {}, showToast = true) => {
		model = { ...model, ...(isPresetModel(model) ? {} : { base_model_id: null }), ...overrides };
		if (savedModels.find((m: ModelListItem) => m.id === model.id) || isPresetModel(model)) {
			const res = await updateModelById(localStorage.token, model.id, {
				...savedModels.find((m: ModelListItem) => m.id === model.id),
				...model
			}).catch((error) => {
				return null;
			});
			if (res && showToast) {
				toast.success($i18n.t('Model updated successfully'));
			}
			return !!res;
		} else {
			const res = await createNewModel(localStorage.token, {
				meta: {},
				id: model.id,
				name: model.name,
				base_model_id: null,
				params: {},
				access_grants: [],
				...model
			}).catch((error) => {
				return null;
			});
			if (res) {
				savedModels = [...savedModels, res];
			}
			if (res && showToast) {
				toast.success($i18n.t('Model updated successfully'));
				await init().catch((error) => toast.error(`${error}`));
			}
			return !!res;
		}
	};
	const toggleModelHandler = async (model) => {
		if (!savedModels.find((m: ModelListItem) => m.id === model.id) && !isPresetModel(model)) {
			const res = await createNewModel(localStorage.token, {
				id: model.id,
				name: model.name,
				base_model_id: null,
				meta: {},
				params: {},
				access_grants: [],
				is_active: model.is_active
			}).catch((error) => {
				return null;
			});
			if (res) {
				savedModels = [...savedModels, res];
			}
		} else {
			await toggleModelById(localStorage.token, model.id);
		}
		// await init();
		_models.set(
			await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
			)
		);
	};
	const deleteModelHandler = async (model: ModelListItem) => {
		try {
			// Read fresh records: visibility and access changes can create saved settings.
			const savedModels = await getAllModels(localStorage.token);
			if (savedModels.some((savedModel: ModelListItem) => savedModel.id === model.id)) {
				const res = await deleteModelById(localStorage.token, model.id);
				if (!res) {
					toast.error($i18n.t('Failed to delete model'));
					return;
				}
			}
			toast.success(
				canResetModel(model)
					? $i18n.t('Model reset successfully')
					: $i18n.t('Deleted {{name}}', { name: model.name })
			);
			await init();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		}
	};
	const hideModelHandler = async (model) => {
		const updatedModel = {
			...model,
			meta: {
				...model.meta,
				hidden: !(model?.meta?.hidden ?? false)
			}
		};
		await upsertModelHandler(updatedModel, { meta: updatedModel.meta }, false);
		models = models.map((model) => (model.id === updatedModel.id ? updatedModel : model));
		_models.set(
			await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
			)
		);
		toast.success(
			updatedModel.meta.hidden
				? $i18n.t(`Model {{name}} is now hidden`, {
						name: updatedModel.id
					})
				: $i18n.t(`Model {{name}} is now visible`, {
						name: updatedModel.id
					})
		);
	};
	const toggleModelPrivacyHandler = async (model) => {
		const nextAccessGrants = isPublicModel(model)
			? []
			: [
					...(model?.access_grants ?? []),
					{
						principal_type: 'user',
						principal_id: '*',
						permission: 'read'
					}
				];
		const res = await updateModelAccessGrants(
			localStorage.token,
			model.id,
			model.name,
			nextAccessGrants
		).catch(() => null);
		if (res) {
			if (!savedModels.find((m: ModelListItem) => m.id === model.id)) {
				savedModels = [...savedModels, res];
			}
			models = models.map((m) =>
				m.id === model.id ? { ...m, access_grants: res.access_grants ?? nextAccessGrants } : m
			);
			_models.set(
				await getModels(
					localStorage.token,
					$config?.features?.enable_direct_connections && ($settings?.directConnections ?? null)
				)
			);
			toast.success(
				isPublicModel({ access_grants: nextAccessGrants })
					? $i18n.t('Model is now public')
					: $i18n.t('Model is now private')
			);
		}
	};
	const copyLinkHandler = async (model) => {
		const baseUrl = window.location.origin;
		const res = await copyToClipboard(`${baseUrl}/?model=${encodeURIComponent(model.id)}`);
		if (res) {
			toast.success($i18n.t('Copied link to clipboard'));
		} else {
			toast.error($i18n.t('Failed to copy link'));
		}
	};
	const getFullModel = async (model: any) =>
		savedModels.some((savedModel) => savedModel.id === model.id) || isPresetModel(model)
			? ((await getModelById(localStorage.token, model.id).catch(() => null)) ?? model)
			: model;
	const getPortableModel = async (model: any) =>
		isPresetModel(model)
			? (await exportModels(localStorage.token, [model.id]))[0]
			: getFullModel(model);
	const openModelHandler = async (model: any) => {
		if (isPresetModel(model)) {
			showSettings.set(false);
			await goto(`/workspace/models/edit?id=${encodeURIComponent(model.id)}`);
			return;
		}
		selectedModelId = model.id;
	};
	const cloneHandler = async (model) => {
		model = await getFullModel(model);
		sessionStorage.model = JSON.stringify({
			...model,
			...(isPresetModel(model) ? {} : { base_model_id: model.id }),
			id: `${model.id}-clone`,
			name: `${model.name} (Clone)`
		});
		showSettings.set(false);
		await goto('/workspace/models/create');
	};
	const exportModelHandler = async (model) => {
		try {
			model = await getPortableModel(model);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
			return;
		}
		let blob = new Blob([JSON.stringify([model])], {
			type: 'application/json'
		});
		saveAs(blob, `${model.id}-${Date.now()}.json`);
	};
	const pinModelHandler = async (modelId) => {
		settings.set({
			...$settings,
			pinnedModels: $pinnedModels.includes(modelId)
				? $pinnedModels.filter((id) => id !== modelId)
				: [...$pinnedModels, modelId]
		});
		await updateUserSettings(localStorage.token, { ui: { pinnedModels: $settings.pinnedModels } });
	};
	onMount(() => {
		void init();
		return listenForShift((pressed) => (shiftKey = pressed));
	});
	$effect(() => {
		if (typeof tabState?.id === 'string' && tabState.id) {
			selectedModelId = tabState.id;
			tabState = null;
		}
	});
	const defaultModelIdSet = $derived(new Set(defaultModelIds));
	const defaultPinnedModelIdSet = $derived(new Set(defaultPinnedModelIds));
	const filteredModels = $derived.by(() => {
		if (models) {
			const modelOrder = new Map(modelOrderList.map((id, idx) => [id, idx]));
			return models
				.filter((m) => !selectedTag || modelTags(m).includes(selectedTag))
				.filter(
					(m) => searchValue === '' || m.name.toLowerCase().includes(searchValue.toLowerCase())
				)
				.filter((m) => {
					if (viewOption === 'available') return availableModelIds.has(m.id) || isPresetModel(m);
					if (viewOption === 'unavailable')
						return !availableModelIds.has(m.id) && !isPresetModel(m);
					if (viewOption === 'base') return !isPresetModel(m);
					if (viewOption === 'workspace') return isPresetModel(m);
					if (viewOption === 'enabled') return m?.is_active ?? true;
					if (viewOption === 'disabled') return !(m?.is_active ?? true);
					if (viewOption === 'visible') return !(m?.meta?.hidden ?? false);
					if (viewOption === 'hidden') return m?.meta?.hidden === true;
					if (viewOption === 'public') return isPublicModel(m);
					if (viewOption === 'private') return !isPublicModel(m);
					if (viewOption === 'selected') return defaultModelIdSet.has(m.id);
					if (viewOption === 'pinned') return defaultPinnedModelIdSet.has(m.id);
					return true; // All
				})
				.sort((a, b) => {
					const orderA = modelOrder.get(a.id) ?? Number.MAX_SAFE_INTEGER;
					const orderB = modelOrder.get(b.id) ?? Number.MAX_SAFE_INTEGER;
					if (orderA !== orderB) {
						return orderA - orderB;
					}
					return (a?.name ?? a?.id ?? '').localeCompare(b?.name ?? b?.id ?? '');
				});
		}
		return [];
	});
	$effect(() => {
		void [searchValue, selectedTag, viewOption];
		visibleModelCount = INITIAL_VISIBLE_MODELS;
	});
	let visibleModels = $derived(filteredModels.slice(0, visibleModelCount));
</script>

<ConfirmDialog
	title={canResetModel(modelToDelete) ? $i18n.t('Reset') : $i18n.t('Delete')}
	message={canResetModel(modelToDelete)
		? $i18n.t(
				'This will reset the saved settings for this base model to their defaults. The model will remain available.'
			)
		: $i18n.t('Are you sure you want to delete **{{modelName}}**?', {
				modelName: modelToDelete?.name
			})}
	confirmLabel={canResetModel(modelToDelete) ? $i18n.t('Reset') : $i18n.t('Delete')}
	bind:show={showDeleteModal}
	onConfirm={async () => {
		if (modelToDelete) await deleteModelHandler(modelToDelete);
	}}
/>
<ConfirmDialog
	title={$i18n.t('Reset All Models')}
	message={$i18n.t('This will delete all models including custom models and cannot be undone.')}
	bind:show={showResetModal}
	onConfirm={async () => {
		const res = await deleteAllModels(localStorage.token);
		if (res) {
			toast.success($i18n.t('All models deleted successfully'));
			await init();
		}
	}}
/>
<ManageModelsModal bind:show={showManageModal} />
{#if models !== null}
	{#if selectedModelId === null}
		<div
			class="flex h-full min-h-0 flex-col overflow-y-auto scrollbar-hover pr-1.5 text-sm"
			onscroll={(e) => {
				const el = e.currentTarget;
				if (
					visibleModelCount < filteredModels.length &&
					el.scrollTop + el.clientHeight >= el.scrollHeight - 240
				) {
					visibleModelCount = Math.min(
						filteredModels.length,
						visibleModelCount + VISIBLE_MODELS_STEP
					);
				}
			}}
		>
			<div class="mb-1 flex shrink-0 items-center justify-between">
				<h2 class="text-sm font-medium text-gray-900 dark:text-white">
					{$i18n.t('settings.admin.models.title')}
					<span class="ml-2 font-normal text-gray-500 dark:text-gray-500">
						{filteredModels.length}
					</span>
				</h2>
			</div>
			{#if $user?.role === 'admin'}
				<input
					id="models-import-input"
					bind:this={modelsImportInputElement}
					bind:files={importFiles}
					type="file"
					accept=".json"
					hidden
					onchange={() => {
						if (importFiles.length > 0) {
							const reader = new FileReader();
							reader.onload = async (event) => {
								modelsImportInProgress = true;
								try {
									const models = JSON.parse(String(event.target.result));
									const res = await importModels(localStorage.token, models);
									if (res) {
										toast.success($i18n.t('Models imported successfully'));
										await init();
									} else {
										toast.error($i18n.t('Failed to import models'));
									}
								} catch (e) {
									toast.error(e?.detail ?? $i18n.t('Invalid JSON file'));
									console.error(e);
								}
								modelsImportInProgress = false;
							};
							reader.readAsText(importFiles[0]);
						}
					}}
				/>
			{/if}
			<div class="flex flex-1 flex-col space-y-2">
				{#if $user?.role === 'admin'}
					<ModelRoutingPanel />
				{/if}
				<ModelDefaultsPanel
					bind:this={modelDefaultsPanel}
					bind:dirty={modelDefaultsDirty}
					initHandler={init}
				/>
				<ModelAdminToolbar
					{modelsImportInProgress}
					{modelsImportInputElement}
					bind:tagsContainerElement
					{models}
					bind:showManageModal
					bind:showResetModal
					bind:viewOption
					{tags}
					bind:selectedTag
					{modelTags}
					bind:searchValue
					{enableAllHandler}
					{disableAllHandler}
					{showAllHandler}
					{hideAllHandler}
					{downloadModels}
				/>
				<div
					class="my-0.5 flex-1 space-y-px"
					id="model-list"
					use:useSortableList={positionChangeHandler}
				>
					{#if filteredModels.length > 0}
						{#each visibleModels as model, modelIdx (`${model.id}-${modelIdx}`)}
							<ModelAdminRow
								{shiftKey}
								{defaultModelIdSet}
								{defaultPinnedModelIdSet}
								bind:showDeleteModal
								bind:modelToDelete
								{isPublicModel}
								{canResetModel}
								{modelAccessLabel}
								{modelAccessClass}
								{toggleDefaultModelHandler}
								{toggleDefaultPinnedModelHandler}
								{toggleModelHandler}
								{hideModelHandler}
								{toggleModelPrivacyHandler}
								{copyLinkHandler}
								{openModelHandler}
								{cloneHandler}
								{exportModelHandler}
								{pinModelHandler}
								bind:model={visibleModels[modelIdx]}
							/>
						{/each}
					{:else}
						<div class="flex h-full w-full items-center justify-center py-10">
							<div class="max-w-md text-center">
								<div class="mb-2 text-xl">😕</div>
								<div class="mb-1 text-sm text-gray-700 dark:text-gray-300">
									{$i18n.t('No models found')}
								</div>
								<div class=" text-gray-500 text-center text-xs">
									{$i18n.t('Try adjusting your search or filter to find what you are looking for.')}
								</div>
							</div>
						</div>
					{/if}
				</div>
				{#if visibleModelCount < filteredModels.length}
					<div class="flex items-center justify-center py-2 text-xs text-gray-500">
						<button
							type="button"
							class="rounded-xl border border-gray-200 bg-gray-50 px-3 py-1.5 font-medium text-gray-700 transition hover:bg-gray-100 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-200 dark:hover:bg-gray-800"
							onclick={() => {
								visibleModelCount = Math.min(
									filteredModels.length,
									visibleModelCount + VISIBLE_MODELS_STEP
								);
							}}
						>
							{$i18n.t('Show more')} ({filteredModels.length - visibleModelCount})
						</button>
					</div>
				{/if}
				<div class="flex justify-end pt-4 pb-1 text-sm font-normal">
					<button
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white disabled:cursor-not-allowed"
						type="button"
						disabled={(!modelOrderDirty && !modelDefaultsDirty) ||
							savingModelOrder ||
							savingModelsSettings}
						onclick={async () => {
							await saveModelsSettings();
						}}
					>
						{$i18n.t('Save')}
						{#if savingModelOrder || savingModelsSettings}
							<span class="shrink-0">
								<Spinner className="size-3" />
							</span>
						{/if}
					</button>
				</div>
			</div>
		</div>
	{:else}
		<ModelEditor
			admin
			edit
			model={models.find((m) => m.id === selectedModelId)}
			providerModel={allModels.find((m) => m.id === selectedModelId)}
			preset={false}
			onAccessUpdate={(model) => {
				savedModels = [...savedModels.filter((m) => m.id !== model.id), model];
			}}
			onSubmit={async (model) => {
				console.log(model);
				if (!(await upsertModelHandler(model))) {
					toast.error($i18n.t('Failed to save model'));
					return false;
				}
				selectedModelId = null;
				await init().catch((error) => toast.error(`${error}`));
				return true;
			}}
			onBack={async () => {
				selectedModelId = null;
				await init();
			}}
		/>
	{/if}
{:else}
	<div class=" h-full w-full flex justify-center items-center">
		<Spinner variant="brand" />
	</div>
{/if}
