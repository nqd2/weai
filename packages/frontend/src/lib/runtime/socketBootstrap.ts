import { tick } from 'svelte';
import { get } from 'svelte/store';
import { io } from 'socket.io-client';
import { toast } from 'svelte-sonner';
import { goto } from '$app/navigation';

import { getVersion } from '$lib/apis/system';
import { getAllTags } from '$lib/apis/chats/tags';
import { chatCompletion } from '$lib/apis/openai';
import { WEAI_BASE_URL } from '$lib/constants';
import {
	WEAI_DEPLOYMENT_ID,
	WEAI_VERSION,
	chatId,
	config,
	isLastActiveTab,
	openTemporaryChatIds,
	playingNotificationSound,
	settings,
	socket,
	socketConnected,
	tags,
	temporaryChatEnabled
} from '$lib/stores';
import { refreshChatList } from '$lib/stores/chatList';
import { cleanText } from '$lib/utils/string';
import { removeAllDetails } from '$lib/utils/markdown';
import { isTemporaryChatId } from '$lib/utils/chatId';
import { getOutputText } from '$lib/components/chat/Messages/structuredOutput';
import NotificationToast from '$lib/components/NotificationToast.svelte';
import { executePythonAsWorker, executeTool } from './pyodideWorker';

const DISCONNECT_TOAST_DELAY_MS = 2000;
const RECENT_RESUME_GRACE_MS = 8000;
const RESUME_DISCONNECT_REASONS = new Set(['ping timeout', 'transport close', 'transport error']);

export const unregisterServiceWorkers = async (): Promise<boolean> => {
	if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
		try {
			const registrations = await navigator.serviceWorker.getRegistrations();
			await Promise.all(registrations.map((r) => r.unregister()));
			return true;
		} catch (error) {
			console.error('Error unregistering service workers:', error);
			return false;
		}
	}
	return false;
};

export interface SocketManagerDeps {
	isMfaActive: () => boolean;
	translate: (key: string) => string;
}

export const createSocketManager = (deps: SocketManagerDeps) => {
	let heartbeatInterval: ReturnType<typeof setInterval> | null = null;
	let disconnectToastTimer: ReturnType<typeof setTimeout> | null = null;
	let disconnectWarningShown = false;
	let pageIsVisible = true;
	let pageWasHidden = false;
	let lastVisibleAt = Date.now();
	let disconnectReason: string | null = null;

	const clearDisconnectToastTimer = () => {
		if (disconnectToastTimer) {
			clearTimeout(disconnectToastTimer);
			disconnectToastTimer = null;
		}
	};

	const recentlyResumed = () =>
		pageWasHidden && Date.now() - lastVisibleAt < RECENT_RESUME_GRACE_MS;

	const isLikelyResumeDisconnect = (reason: string | null) =>
		Boolean(reason && (!pageIsVisible || recentlyResumed()) && RESUME_DISCONNECT_REASONS.has(reason));

	const scheduleDisconnectToast = () => {
		clearDisconnectToastTimer();

		const resumeDelay = isLikelyResumeDisconnect(disconnectReason)
			? Math.max(RECENT_RESUME_GRACE_MS - (Date.now() - lastVisibleAt), 0)
			: 0;

		disconnectToastTimer = setTimeout(() => {
			disconnectToastTimer = null;

			if (
				get(socket)?.connected ||
				!pageIsVisible ||
				isLikelyResumeDisconnect(disconnectReason)
			) {
				return;
			}

			disconnectWarningShown = true;
			toast.warning(deps.translate('Connection lost. Reconnecting...'));
		}, resumeDelay + DISCONNECT_TOAST_DELAY_MS);
	};

	const markPageHidden = () => {
		pageIsVisible = false;
		pageWasHidden = true;
		clearDisconnectToastTimer();
	};

	const markPageVisible = () => {
		pageIsVisible = true;
		lastVisibleAt = Date.now();
		const activeSocket = get(socket);
		if (activeSocket && !activeSocket.connected) {
			scheduleDisconnectToast();
		}
	};

	const setupSocket = async (enableWebsocket: boolean) => {
		const _socket = io(`${WEAI_BASE_URL}` || undefined, {
			reconnection: true,
			reconnectionDelay: 1000,
			reconnectionDelayMax: 5000,
			randomizationFactor: 0.5,
			path: '/ws/socket.io',
			transports: enableWebsocket ? ['websocket'] : ['polling', 'websocket'],
			auth: (cb) => cb({ token: localStorage.token })
		});
		socket.set(_socket);

		_socket.on('connect_error', (err) => {
			console.log('connect_error', err);
		});

		let hasConnectedOnce = false;

		_socket.on('connect', async () => {
			console.log('connected', _socket.id);

			clearDisconnectToastTimer();

			if (hasConnectedOnce) {
				socketConnected.set(true);
				if (disconnectWarningShown) {
					toast.success(deps.translate('Reconnected'));
				}
			}
			disconnectWarningShown = false;
			disconnectReason = null;
			hasConnectedOnce = true;

			const res = await getVersion(localStorage.token);
			const deploymentId = res?.deployment_id ?? null;
			const version = res?.version ?? null;

			if (version !== null || deploymentId !== null) {
				const currentVersion = get(WEAI_VERSION);
				const currentDeploymentId = get(WEAI_DEPLOYMENT_ID);
				if (
					!deps.isMfaActive() &&
					((currentVersion !== null && version !== currentVersion) ||
						(currentDeploymentId !== null && deploymentId !== currentDeploymentId))
				) {
					await unregisterServiceWorkers();
					location.href = location.href;
					return;
				}
			}

			if (heartbeatInterval) {
				clearInterval(heartbeatInterval);
			}
			heartbeatInterval = setInterval(
				() => {
					if (_socket.connected) {
						console.log('Sending heartbeat');
						_socket.emit('heartbeat', {});
					}
				},
				(get(config)?.features?.websocket_heartbeat_interval ?? 30) * 1000
			);

			if (deploymentId !== null) {
				WEAI_DEPLOYMENT_ID.set(deploymentId);
			}

			if (version !== null) {
				WEAI_VERSION.set(version);
				(window as any).WEAI_VERSION = version;
			}

			console.log('version', version);

			if (localStorage.getItem('token')) {
				_socket.emit('user-join', { auth: { token: localStorage.token } });
			} else {
				console.warn('No token found in localStorage, user-join event not emitted');
			}
		});

		_socket.on('reconnect_attempt', (attempt) => {
			console.log('reconnect_attempt', attempt);
		});

		_socket.on('reconnect_failed', () => {
			console.log('reconnect_failed');
		});

		_socket.on('disconnect', (reason, details) => {
			console.log(`Socket ${_socket.id} disconnected due to ${reason}`);
			socketConnected.set(false);
			disconnectReason = reason;
			disconnectWarningShown = false;

			if (isLikelyResumeDisconnect(reason)) {
				clearDisconnectToastTimer();
			} else {
				scheduleDisconnectToast();
			}

			if (heartbeatInterval) {
				clearInterval(heartbeatInterval);
				heartbeatInterval = null;
			}

			if (reason === 'io server disconnect') {
				_socket.connect();
			}

			if (details) {
				console.log('Additional details:', details);
			}
		});
	};

	const destroy = () => {
		clearDisconnectToastTimer();
		if (heartbeatInterval) {
			clearInterval(heartbeatInterval);
			heartbeatInterval = null;
		}
	};

	return {
		setupSocket,
		markPageHidden,
		markPageVisible,
		destroy
	};
};

export const createChatEventHandler = (translate: (key: string) => string) => {
	return async (event: any, cb?: (payload: any) => void) => {
		if (event?.shared) return;

		const activeChatId = get(chatId);
		const tempChatIds = get(openTemporaryChatIds);
		const isTemporaryChat = isTemporaryChatId(event.chat_id);
		if (isTemporaryChat && event.chat_id !== activeChatId && !tempChatIds.has(event.chat_id)) {
			return;
		}

		let isInBackground = document.visibilityState !== 'visible';
		if ((window as any).electronAPI) {
			const res = await (window as any).electronAPI.send({
				type: 'window:isFocused'
			});
			if (res) {
				isInBackground = !res.isFocused;
			}
		}

		await tick();
		const type = event?.data?.type ?? null;
		const data = event?.data?.data ?? null;
		const activeSocket = get(socket);

		// Session-targeted RPC calls must ALWAYS be processed regardless of active chat or tab visibility.
		if (activeSocket && data?.session_id === activeSocket.id) {
			if (type === 'execute:python') {
				console.log('execute:python', data);
				executePythonAsWorker(data.id, data.code, cb, data.files || []);
				return;
			}
			if (type === 'execute:tool') {
				console.log('execute:tool', data);
				executeTool(data, cb, event.chat_id);
				return;
			}
			if (type === 'request:chat:completion') {
				console.log(data, activeSocket.id);
				const { channel, form_data, model } = data;

				try {
					const directConnections = (get(settings)?.directConnections ?? {}) as Record<string, any>;
					if (directConnections) {
						const urlIdx = model?.urlIdx;
						const OPENAI_API_URL = directConnections.OPENAI_API_BASE_URLS?.[urlIdx];
						const OPENAI_API_KEY = directConnections.OPENAI_API_KEYS?.[urlIdx];
						const API_CONFIG = directConnections.OPENAI_API_CONFIGS?.[urlIdx];

						try {
							if (API_CONFIG?.prefix_id) {
								const prefixId = API_CONFIG.prefix_id;
								form_data['model'] = form_data['model'].replace(`${prefixId}.`, '');
							}

							const [res] = await chatCompletion(OPENAI_API_KEY, form_data, OPENAI_API_URL);

							if (res) {
								if (!res.ok) {
									throw await res.json();
								}

								if (form_data?.stream ?? false) {
									cb?.({ status: true });
									console.log({ status: true });

									const reader = res.body!.getReader();
									const decoder = new TextDecoder();

									while (true) {
										const { done, value } = await reader.read();
										if (done) break;

										const chunk = decoder.decode(value, { stream: true });
										const lines = chunk.split('\n').filter((line) => line.trim() !== '');

										for (const line of lines) {
											console.log(line);
											get(socket)?.emit(channel, line);
										}
									}
								} else {
									const payload = await res.json();
									cb?.(payload);
								}
							} else {
								throw new Error('An error occurred while fetching the completion');
							}
						} catch (error) {
							console.error('chatCompletion', error);
							cb?.(error);
						}
					}
				} catch (error) {
					console.error('chatCompletion', error);
					cb?.(error);
				} finally {
					get(socket)?.emit(channel, { done: true });
				}
				return;
			}
		}

		const currentSettings = get(settings);
		const isTempEnabled = get(temporaryChatEnabled);
		if (
			!event?.internal &&
			!tempChatIds.has(event.chat_id) &&
			((event.chat_id !== activeChatId && !isTempEnabled) || isInBackground)
		) {
			if (type === 'chat:completion') {
				const { done, content, output, title } = data ?? {};
				const displayTitle = title || translate('New Chat');
				const contentPreview = cleanText(
					removeAllDetails(getOutputText(output) || content || '')
				);

				if (done) {
					if (
						(currentSettings?.notificationSound ?? true) &&
						(currentSettings?.notificationSoundAlways ?? false)
					) {
						playingNotificationSound.set(true);

						const audio = new Audio('/audio/notification.mp3');
						audio.play().finally(() => {
							playingNotificationSound.set(false);
						});
					}

					if (get(isLastActiveTab)) {
						if (currentSettings?.notificationEnabled ?? false) {
							new Notification(`${displayTitle} / WeAI`, {
								body: contentPreview,
								icon: `${WEAI_BASE_URL}/static/favicon.png`
							});
						}
					}

					toast.custom(NotificationToast, {
						componentProps: {
							onClick: () => {
								goto(`/c/${event.chat_id}`);
							},
							content: contentPreview,
							title: displayTitle
						},
						duration: 15000,
						unstyled: true
					});
				}
			} else if (type === 'chat:title') {
				await refreshChatList(localStorage.token);
			} else if (type === 'chat:tags') {
				tags.set(await getAllTags(localStorage.token));
			}
		}
	};
};
