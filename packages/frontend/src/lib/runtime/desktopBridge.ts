export interface DesktopEvent {
	type: string;
	data?: any;
}

export interface DesktopBridgeDeps {
	getToken: () => string | null | undefined;
	getUserRole: () => string | null | undefined;
	reloadPage: () => void;
	navigateTo: (path: string) => Promise<void>;
	setTheme: (theme: string) => void;
	applyThemeClasses: (newTheme: string) => void;
	refreshModels: (token: string) => Promise<void>;
	addOpenAIConnection: (
		token: string,
		connection: { url: string; key?: string; config?: any }
	) => Promise<unknown>;
	removeOpenAIConnection: (token: string, url: string) => Promise<unknown>;
}

export const applyThemeClasses = (
	newTheme: string,
	win: Pick<Window, 'matchMedia'> = window,
	doc: Pick<Document, 'documentElement'> = document
): void => {
	const themes = ['dark', 'light', 'oled-dark'];
	let themeToApply =
		newTheme === 'oled-dark' ? 'dark' : newTheme === 'her' ? 'light' : newTheme;
	if (newTheme === 'system') {
		themeToApply = win.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
	}
	themes
		.filter((e) => e !== themeToApply)
		.forEach((e) => {
			e.split(' ').forEach((cls) => doc.documentElement.classList.remove(cls));
		});
	themeToApply.split(' ').forEach((cls) => doc.documentElement.classList.add(cls));
};

export const createDesktopEventHandler = (deps: DesktopBridgeDeps) => {
	return async (event: DesktopEvent): Promise<void> => {
		if (event.type === 'page:reload') {
			deps.reloadPage();
			return;
		}
		if (event.type === 'page:navigate' && event.data?.path) {
			await deps.navigateTo(event.data.path);
			return;
		}
		if (event.type === 'theme:update' && event.data?.theme) {
			const newTheme = event.data.theme;
			deps.setTheme(newTheme);
			deps.applyThemeClasses(newTheme);
			return;
		}
		if (event.type === 'models:refresh') {
			const token = deps.getToken();
			if (token) {
				await deps.refreshModels(token);
			}
			return;
		}

		const token = deps.getToken();
		if (!token) return;

		// Only admins can modify system-level connections
		if (deps.getUserRole() !== 'admin') return;

		try {
			if (event.type === 'connections:openai') {
				if (event.data?.action === 'add') {
					await deps.addOpenAIConnection(token, {
						url: event.data.url,
						key: event.data.key,
						config: event.data.config
					});
				} else if (event.data?.action === 'remove') {
					await deps.removeOpenAIConnection(token, event.data.url);
				}
			}
		} catch (e) {
			console.error('Desktop connection update failed:', e);
		}
	};
};

export const createWindowMessageHandler = (deps: {
	allowedOrigins: readonly string[];
	onExportStats: (data: any) => void;
}) => {
	return async (event: MessageEvent): Promise<void> => {
		if (!deps.allowedOrigins.includes(event.origin)) {
			return;
		}

		if (event.data === 'export:stats' || event.data?.type === 'export:stats') {
			deps.onExportStats(event.data);
		}
	};
};

export interface ElectronAPI {
	send: (payload: Record<string, any>) => Promise<any>;
	onEvent?: (handler: (event: DesktopEvent) => void) => void;
}

export const initDesktopBridge = async (deps: {
	electronAPI?: ElectronAPI;
	onAppInfo: (info: any) => void;
	onAppData: (data: any) => void;
	onDesktopEvent: (event: DesktopEvent) => void;
}): Promise<{ relayAuthToken: (token: string) => void }> => {
	const { electronAPI } = deps;
	if (electronAPI) {
		const info = await electronAPI.send({ type: 'app:info' });
		if (info) {
			deps.onAppInfo(info);
			const data = await electronAPI.send({ type: 'app:data' });
			if (data) {
				deps.onAppData(data);
			}
		}
		if (electronAPI.onEvent) {
			electronAPI.onEvent(deps.onDesktopEvent);
		}
	}

	return {
		relayAuthToken: (token: string) => {
			if (electronAPI?.send) {
				electronAPI
					.send({
						type: 'token:update',
						token
					})
					.catch(() => {});
			}
		}
	};
};
