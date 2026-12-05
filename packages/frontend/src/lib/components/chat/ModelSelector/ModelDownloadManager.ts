import { get } from 'svelte/store';
import { toast } from 'svelte-sonner';
import { MODEL_DOWNLOAD_POOL, config, settings, models } from '$lib/stores';
import { getModels } from '$lib/apis/models';
import {
	downloadProviderModel,
	getProviderModelDownloadStatus,
	getErrorMessage
} from '$lib/apis/openai';

export const getProviderPoolKey = (connection, model: string) =>
	`${connection.provider}:${connection.idx}:${model}`;

export const downloadProviderModelHandler = async (
	connection,
	model: string,
	getProviderLabel: (provider: string) => string,
	t: (key: string, options?: any) => string
) => {
	const poolKey = getProviderPoolKey(connection, model);

	if (get(MODEL_DOWNLOAD_POOL)[poolKey]) {
		toast.error(
			t(`Model '{{modelTag}}' is already in queue for downloading.`, {
				modelTag: model
			})
		);
		return;
	}
	if (Object.keys(get(MODEL_DOWNLOAD_POOL)).length === 3) {
		toast.error(t('Maximum of 3 models can be downloaded simultaneously. Please try again later.'));
		return;
	}

	const controller = new AbortController();
	MODEL_DOWNLOAD_POOL.set({
		...get(MODEL_DOWNLOAD_POOL),
		[poolKey]: {
			abortController: controller,
			model,
			providerLabel: getProviderLabel(connection.provider),
			done: false
		}
	});

	try {
		const res = await downloadProviderModel(
			localStorage.token,
			connection.idx,
			model,
			controller.signal
		);
		const jobId = res?.job_id;

		if (res?.status) {
			MODEL_DOWNLOAD_POOL.set({
				...get(MODEL_DOWNLOAD_POOL),
				[poolKey]: {
					...get(MODEL_DOWNLOAD_POOL)[poolKey],
					digest: res.status,
					done: ['completed', 'already_downloaded'].includes(res.status)
				}
			});
		}

		if (jobId) {
			while (!controller.signal.aborted) {
				await new Promise((resolve) => setTimeout(resolve, 1500));
				if (controller.signal.aborted) break;

				const status = await getProviderModelDownloadStatus(
					localStorage.token,
					connection.idx,
					jobId,
					controller.signal
				);
				const total = status?.total_size_bytes ?? 0;
				const downloaded = status?.downloaded_bytes ?? 0;
				const pullProgress = total ? Math.round((downloaded / total) * 1000) / 10 : undefined;

				MODEL_DOWNLOAD_POOL.set({
					...get(MODEL_DOWNLOAD_POOL),
					[poolKey]: {
						...get(MODEL_DOWNLOAD_POOL)[poolKey],
						...(pullProgress !== undefined ? { pullProgress } : {}),
						digest: status?.status ?? ''
					}
				});

				if (status?.status === 'completed') {
					MODEL_DOWNLOAD_POOL.set({
						...get(MODEL_DOWNLOAD_POOL),
						[poolKey]: {
							...get(MODEL_DOWNLOAD_POOL)[poolKey],
							pullProgress: 100,
							done: true
						}
					});
					break;
				}
				if (status?.status === 'failed') {
					throw status?.error ?? 'Download failed';
				}
			}
		} else if (!get(MODEL_DOWNLOAD_POOL)[poolKey]?.done) {
			MODEL_DOWNLOAD_POOL.set({
				...get(MODEL_DOWNLOAD_POOL),
				[poolKey]: {
					...get(MODEL_DOWNLOAD_POOL)[poolKey],
					pullProgress: 100,
					done: true
				}
			});
		}

		if (get(MODEL_DOWNLOAD_POOL)[poolKey]?.done) {
			toast.success(
				t(`Model '{{modelName}}' has been successfully downloaded.`, {
					modelName: model
				})
			);
			models.set(
				await getModels(
					localStorage.token,
					get(config)?.features?.enable_direct_connections &&
						(get(settings)?.directConnections ?? null)
				)
			);
		}
	} catch (error) {
		if (!controller.signal.aborted) {
			toast.error(getErrorMessage(error));
		}
	}

	delete get(MODEL_DOWNLOAD_POOL)[poolKey];
	MODEL_DOWNLOAD_POOL.set({
		...get(MODEL_DOWNLOAD_POOL)
	});
};

export const cancelDownload = async (model: string, t: (key: string, options?: any) => string) => {
	const { reader, abortController, providerLabel } = get(MODEL_DOWNLOAD_POOL)[model];
	if (abortController) {
		abortController.abort();
	}
	if (reader) {
		await reader.cancel();
		delete get(MODEL_DOWNLOAD_POOL)[model];
		MODEL_DOWNLOAD_POOL.set({
			...get(MODEL_DOWNLOAD_POOL)
		});
		toast.success(t('{{model}} download has been canceled', { model: model }));
	} else {
		const displayModel = get(MODEL_DOWNLOAD_POOL)[model]?.model ?? model;
		delete get(MODEL_DOWNLOAD_POOL)[model];
		MODEL_DOWNLOAD_POOL.set({
			...get(MODEL_DOWNLOAD_POOL)
		});
		toast.success(
			t('{{model}} download has been canceled', {
				model: providerLabel ? `${displayModel} (${providerLabel})` : displayModel
			})
		);
	}
};
