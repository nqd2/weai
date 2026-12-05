import { describe, expect, it, vi } from 'vitest';
import {
	applyThemeClasses,
	createDesktopEventHandler,
	createWindowMessageHandler,
	initDesktopBridge
} from './desktopBridge';

describe('desktopBridge', () => {
	it('applies light/dark/system theme classes cleanly to documentElement', () => {
		const classes = new Set<string>(['dark']);
		const doc = {
			documentElement: {
				classList: {
					add: (c: string) => classes.add(c),
					remove: (c: string) => classes.delete(c)
				}
			}
		} as unknown as Document;

		const win = {
			matchMedia: vi.fn().mockReturnValue({ matches: false })
		} as unknown as Window;

		applyThemeClasses('system', win, doc);
		expect(classes.has('light')).toBe(true);
		expect(classes.has('dark')).toBe(false);

		applyThemeClasses('oled-dark', win, doc);
		expect(classes.has('dark')).toBe(true);
		expect(classes.has('light')).toBe(false);
	});

	it('handles navigation, theme, model refresh, and admin-only openai connection updates', async () => {
		const deps = {
			getToken: vi.fn(() => 'tok-1'),
			getUserRole: vi.fn(() => 'user'),
			reloadPage: vi.fn(),
			navigateTo: vi.fn().mockResolvedValue(undefined),
			setTheme: vi.fn(),
			applyThemeClasses: vi.fn(),
			refreshModels: vi.fn().mockResolvedValue(undefined),
			addOpenAIConnection: vi.fn().mockResolvedValue(undefined),
			removeOpenAIConnection: vi.fn().mockResolvedValue(undefined)
		};

		const handler = createDesktopEventHandler(deps);

		await handler({ type: 'page:navigate', data: { path: '/workspace' } });
		expect(deps.navigateTo).toHaveBeenCalledWith('/workspace');

		await handler({ type: 'theme:update', data: { theme: 'dark' } });
		expect(deps.setTheme).toHaveBeenCalledWith('dark');
		expect(deps.applyThemeClasses).toHaveBeenCalledWith('dark');

		await handler({ type: 'models:refresh' });
		expect(deps.refreshModels).toHaveBeenCalledWith('tok-1');

		// Non-admin must not mutate OpenAI connections
		await handler({
			type: 'connections:openai',
			data: { action: 'add', url: 'https://api.example.com', key: 'sk-1' }
		});
		expect(deps.addOpenAIConnection).not.toHaveBeenCalled();

		// Admin can add/remove OpenAI connections
		deps.getUserRole.mockReturnValue('admin');
		await handler({
			type: 'connections:openai',
			data: { action: 'add', url: 'https://api.example.com', key: 'sk-1', config: { a: 1 } }
		});
		expect(deps.addOpenAIConnection).toHaveBeenCalledWith('tok-1', {
			url: 'https://api.example.com',
			key: 'sk-1',
			config: { a: 1 }
		});

		await handler({
			type: 'connections:openai',
			data: { action: 'remove', url: 'https://api.example.com' }
		});
		expect(deps.removeOpenAIConnection).toHaveBeenCalledWith('tok-1', 'https://api.example.com');
	});

	it('filters window messages by allowed origin and dispatches export:stats', async () => {
		const onExportStats = vi.fn();
		const handler = createWindowMessageHandler({
			allowedOrigins: ['https://openwebui.com'],
			onExportStats
		});

		await handler({ origin: 'https://evil.example.com', data: 'export:stats' } as MessageEvent);
		expect(onExportStats).not.toHaveBeenCalled();

		await handler({
			origin: 'https://openwebui.com',
			data: { type: 'export:stats', requestId: 'r1' }
		} as MessageEvent);
		expect(onExportStats).toHaveBeenCalledWith({ type: 'export:stats', requestId: 'r1' });
	});

	it('initializes desktop app info/data and relays auth tokens safely', async () => {
		const send = vi.fn(async (payload: Record<string, any>) => {
			if (payload.type === 'app:info') return { version: '1.0.0' };
			if (payload.type === 'app:data') return { workspace: 'default' };
			return undefined;
		});
		const onEvent = vi.fn();
		const onAppInfo = vi.fn();
		const onAppData = vi.fn();
		const onDesktopEvent = vi.fn();

		const bridge = await initDesktopBridge({
			electronAPI: { send, onEvent },
			onAppInfo,
			onAppData,
			onDesktopEvent
		});

		expect(onAppInfo).toHaveBeenCalledWith({ version: '1.0.0' });
		expect(onAppData).toHaveBeenCalledWith({ workspace: 'default' });
		expect(onEvent).toHaveBeenCalledWith(onDesktopEvent);

		bridge.relayAuthToken('jwt-token');
		expect(send).toHaveBeenCalledWith({ type: 'token:update', token: 'jwt-token' });
	});
});
