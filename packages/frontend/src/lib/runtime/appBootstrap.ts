import { tick } from 'svelte';
import { spring } from 'svelte/motion';
import { get } from 'svelte/store';
import { toast } from 'svelte-sonner';
import { goto } from '$app/navigation';
import { page } from '$app/stores';

import { getBackendConfig } from '$lib/apis/system';
import { getModels } from '$lib/apis/models';
import { getSessionUser, updateUserTimezone, userSignOut } from '$lib/apis/auths';
import { COMMUNITY_ORIGINS, WEAI_API_BASE_URL, WEAI_BASE_URL } from '$lib/constants';
import { changeLanguage, getLanguages, initI18n } from '$lib/i18n';
import {
	WEAI_NAME,
	appData,
	appInfo,
	config,
	isApp,
	isLastActiveTab,
	mobile,
	models,
	settings,
	socket,
	theme,
	user
} from '$lib/stores';
import { bestMatchingLanguage } from '$lib/utils/locale';
import { getUserTimezone } from '$lib/utils/dateTime';
import { addOpenAIConnection, removeOpenAIConnection } from '$lib/utils/connections';
import {
	applyThemeClasses,
	createDesktopEventHandler,
	createWindowMessageHandler,
	initDesktopBridge
} from './desktopBridge';
import { createFetchSessionGuard } from './fetchInterceptor';
import { createChatEventHandler, createSocketManager } from './socketBootstrap';

const BREAKPOINT = 768;

export interface AppBootstrapCallbacks {
	isMfaActive: () => boolean;
	translate: (key: string) => string;
	setLoaded: (value: boolean) => void;
	getShowRefresh: () => boolean;
	setShowRefresh: (value: boolean) => void;
	onShowSyncStats: (eventData: any) => void;
}

const isNavOrDescendant = (el: EventTarget | null): boolean => {
	const nav = document.querySelector('nav');
	return Boolean(nav && el instanceof Node && (el === nav || nav.contains(el)));
};

export const bootstrapApp = async (callbacks: AppBootstrapCallbacks): Promise<() => void> => {
	let tokenTimer: ReturnType<typeof setInterval> | null = null;
	const bc = new BroadcastChannel('active-tab-channel');

	const fetchGuard = createFetchSessionGuard({
		baseUrl: WEAI_BASE_URL,
		apiBaseUrl: WEAI_API_BASE_URL,
		getOrigin: () => window.location.origin,
		getToken: () => localStorage.token,
		getTokenExpiry: () => (get(user) as any)?.expires_at,
		onClearTokenTimer: () => {
			if (tokenTimer) {
				clearInterval(tokenTimer);
				tokenTimer = null;
			}
		},
		onClearSession: () => {
			user.set(undefined);
			localStorage.removeItem('token');
			document.cookie = 'token=; Max-Age=0; path=/';
		},
		onSignOut: () => userSignOut(),
		onSessionExpiredToast: () => {
			toast.error(callbacks.translate('Session expired. Please sign in again.'));
		}
	});

	const uninstallFetchGuard = fetchGuard.install(window);

	const windowMessageEventHandler = createWindowMessageHandler({
		allowedOrigins: COMMUNITY_ORIGINS,
		onExportStats: callbacks.onShowSyncStats
	});
	window.addEventListener('message', windowMessageEventHandler);

	let touchstartY = 0;
	const touchstartHandler = (e: TouchEvent) => {
		if (!isNavOrDescendant(e.target)) return;
		touchstartY = e.touches[0].clientY;
	};

	const touchmoveHandler = (e: TouchEvent) => {
		if (!isNavOrDescendant(e.target)) return;
		const touchY = e.touches[0].clientY;
		const touchDiff = touchY - touchstartY;
		if (touchDiff > 50 && window.scrollY === 0) {
			callbacks.setShowRefresh(true);
			e.preventDefault();
		}
	};

	const touchendHandler = (e: TouchEvent) => {
		if (!isNavOrDescendant(e.target)) return;
		if (callbacks.getShowRefresh()) {
			callbacks.setShowRefresh(false);
			location.reload();
		}
	};

	document.addEventListener('touchstart', touchstartHandler);
	document.addEventListener('touchmove', touchmoveHandler, { passive: false });
	document.addEventListener('touchend', touchendHandler);

	if (typeof window !== 'undefined' && (window as any).applyTheme) {
		(window as any).applyTheme();
	}

	const desktopEventHandler = createDesktopEventHandler({
		getToken: () => localStorage.token,
		getUserRole: () => get(user)?.role,
		reloadPage: () => location.reload(),
		navigateTo: async (path: string) => {
			await goto(path);
		},
		setTheme: (newTheme: string) => {
			localStorage.setItem('theme', newTheme);
			theme.set(newTheme);
		},
		applyThemeClasses: (newTheme: string) => applyThemeClasses(newTheme),
		refreshModels: async (token: string) => {
			const currentConfig = get(config);
			const currentSettings = get(settings);
			models.set(
				await getModels(
					token,
					currentConfig?.features?.enable_direct_connections
						? (currentSettings?.directConnections ?? null)
						: null
				)
			);
		},
		addOpenAIConnection,
		removeOpenAIConnection
	});

	const desktopBridge = await initDesktopBridge({
		electronAPI: (window as any)?.electronAPI,
		onAppInfo: (info) => {
			isApp.set(true);
			appInfo.set(info);
		},
		onAppData: (data) => {
			appData.set(data);
		},
		onDesktopEvent: desktopEventHandler
	});

	bc.onmessage = (event) => {
		if (event.data === 'active') {
			isLastActiveTab.set(false);
		}
	};

	const socketManager = createSocketManager({
		isMfaActive: callbacks.isMfaActive,
		translate: callbacks.translate
	});

	const handlePageHidden = () => {
		socketManager.markPageHidden();
	};

	const handlePageVisible = () => {
		isLastActiveTab.set(true);
		bc.postMessage('active');
		fetchGuard.checkTokenExpiry();
		socketManager.markPageVisible();
	};

	const handleVisibilityChange = () => {
		if (document.visibilityState === 'visible') {
			handlePageVisible();
		} else {
			handlePageHidden();
		}
	};

	document.addEventListener('visibilitychange', handleVisibilityChange);
	window.addEventListener('pagehide', handlePageHidden);
	window.addEventListener('pageshow', handlePageVisible);
	handleVisibilityChange();

	theme.set(localStorage.theme);
	mobile.set(window.innerWidth < BREAKPOINT);

	const onResize = () => {
		mobile.set(window.innerWidth < BREAKPOINT);
	};
	window.addEventListener('resize', onResize);

	const chatEventHandler = createChatEventHandler(callbacks.translate);
	const unsubscribeUser = user.subscribe((value) => {
		const activeSocket = get(socket);
		if (value) {
			activeSocket?.off('events', chatEventHandler);
			activeSocket?.on('events', chatEventHandler);

			if (tokenTimer) {
				clearInterval(tokenTimer);
			}
			tokenTimer = setInterval(fetchGuard.checkTokenExpiry, 15000);
		} else {
			activeSocket?.off('events', chatEventHandler);
		}
	});

	let backendConfig: any = null;
	try {
		backendConfig = await getBackendConfig();
		console.log('Backend config:', backendConfig);
	} catch (error: any) {
		if (error?.authRedirect) {
			window.location.href = '/';
			return () => {
				uninstallFetchGuard();
				bc.close();
			};
		}
		console.error('Error loading backend config:', error);
	}

	await initI18n(backendConfig?.default_locale, backendConfig?.i18n ?? {});
	if (!localStorage.locale) {
		const languages = await getLanguages();
		const browserLanguages = navigator.languages
			? navigator.languages
			: [navigator.language || (navigator as any).userLanguage];
		const lang = backendConfig?.default_locale
			? backendConfig.default_locale
			: bestMatchingLanguage(languages, [...browserLanguages], 'en-US');
		await changeLanguage(lang);
	}

	if (backendConfig) {
		config.set(backendConfig);
		WEAI_NAME.set(backendConfig.name);

		if (get(config)) {
			await socketManager.setupSocket(get(config)?.features?.enable_websocket ?? true);

			if (localStorage.token) {
				const sessionUser = await getSessionUser(localStorage.token).catch((error) => {
					toast.error(`${error}`);
					return null;
				});

				if (sessionUser) {
					user.set(sessionUser);
					try {
						config.set(await getBackendConfig());
					} catch (error) {
						console.error('Error refreshing backend config:', error);
					}

					const timezone = getUserTimezone();
					if (timezone) {
						updateUserTimezone(localStorage.token, timezone);
					}

					desktopBridge.relayAuthToken(localStorage.token);
				} else {
					localStorage.removeItem('token');
					user.set(undefined);
				}
			}
		}
	} else {
		await goto('/error');
	}

	await tick();

	if (
		document.documentElement.classList.contains('her') &&
		document.getElementById('progress-bar')
	) {
		const loadingProgress = spring(0, { stiffness: 0.05 });
		const unsubProgress = loadingProgress.subscribe((value) => {
			const progressBar = document.getElementById('progress-bar');
			if (progressBar) {
				progressBar.style.width = `${value}%`;
			}
		});

		await loadingProgress.set(100);
		unsubProgress();
		document.getElementById('splash-screen')?.remove();

		const audio = new Audio('/audio/greeting.mp3');
		const playAudio = () => {
			audio.play();
			document.removeEventListener('click', playAudio);
		};
		document.addEventListener('click', playAudio);

		callbacks.setLoaded(true);
	} else {
		document.getElementById('splash-screen')?.remove();
		callbacks.setLoaded(true);
	}

	if (
		(window.opener ?? false) &&
		get(page).url.searchParams.get('sync') === 'true' &&
		(get(config)?.features?.enable_community_sharing ?? false)
	) {
		callbacks.onShowSyncStats(null);
	}

	return () => {
		uninstallFetchGuard();
		socketManager.destroy();
		if (tokenTimer) {
			clearInterval(tokenTimer);
			tokenTimer = null;
		}
		window.removeEventListener('resize', onResize);
		window.removeEventListener('message', windowMessageEventHandler);
		document.removeEventListener('touchstart', touchstartHandler);
		document.removeEventListener('touchmove', touchmoveHandler);
		document.removeEventListener('touchend', touchendHandler);
		document.removeEventListener('visibilitychange', handleVisibilityChange);
		window.removeEventListener('pagehide', handlePageHidden);
		window.removeEventListener('pageshow', handlePageVisible);
		unsubscribeUser();
		bc.close();
	};
};
