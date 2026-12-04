import { get } from 'svelte/store';
import { createPyodideWorker } from '$lib/pyodide/createPyodideWorker';
import { getFileContentById } from '$lib/apis/files';
import { executeToolServer } from '$lib/apis/toolServers';
import { config, pyodideWorker, settings, toolServers } from '$lib/stores';

const PACKAGE_PATTERNS: Array<[RegExp, string]> = [
	[/\bimport\s+requests\b|\bfrom\s+requests\b/, 'requests'],
	[/\bimport\s+bs4\b|\bfrom\s+bs4\b/, 'beautifulsoup4'],
	[/\bimport\s+numpy\b|\bfrom\s+numpy\b/, 'numpy'],
	[/\bimport\s+pandas\b|\bfrom\s+pandas\b/, 'pandas'],
	[/\bimport\s+matplotlib\b|\bfrom\s+matplotlib\b/, 'matplotlib'],
	[/\bimport\s+seaborn\b|\bfrom\s+seaborn\b/, 'seaborn'],
	[/\bimport\s+sklearn\b|\bfrom\s+sklearn\b/, 'scikit-learn'],
	[/\bimport\s+scipy\b|\bfrom\s+scipy\b/, 'scipy'],
	[/\bimport\s+re\b|\bfrom\s+re\b/, 'regex'],
	[/\bimport\s+sympy\b|\bfrom\s+sympy\b/, 'sympy'],
	[/\bimport\s+tiktoken\b|\bfrom\s+tiktoken\b/, 'tiktoken'],
	[/\bimport\s+pytz\b|\bfrom\s+pytz\b/, 'pytz'],
	[/\bimport\s+openpyxl\b|\bfrom\s+openpyxl\b/, 'openpyxl'],
	[/\.(read|to)_excel\(|\.Excel(Writer|File)\(/, 'openpyxl'],
	[/\bimport\s+pptx\b|\bfrom\s+pptx\b/, 'python-pptx'],
	[/\bimport\s+docx\b|\bfrom\s+docx\b/, 'python-docx']
];

export const detectPyodidePackages = (code: string): string[] => {
	const found = new Set<string>();
	for (const [pattern, pkg] of PACKAGE_PATTERNS) {
		if (pattern.test(code)) {
			found.add(pkg);
		}
	}
	return [...found];
};

const serializeExecutionOutput = (stdout: any, stderr: any, result: any) =>
	JSON.parse(
		JSON.stringify(
			{ stdout, stderr, result },
			(_key, value) => (typeof value === 'bigint' ? value.toString() : value)
		)
	);

/**
 * Get or create the persistent Pyodide worker.
 * The worker persists across executions so the virtual FS (IDBFS) is preserved.
 */
export const getOrCreatePyodideWorker = (): Worker => {
	let worker = get(pyodideWorker);
	if (!worker) {
		worker = createPyodideWorker();
		pyodideWorker.set(worker);
	}
	return worker;
};

export const executePythonAsWorker = async (
	id: string,
	code: string,
	cb?: (payload: any) => void,
	files: Array<{ id?: string; filename?: string; name?: string }> = []
): Promise<void> => {
	let result: any = null;
	let stdout: any = null;
	let stderr: any = null;
	let executing = true;

	const packages = detectPyodidePackages(code);
	const worker = getOrCreatePyodideWorker();

	const filePayloads: Array<{ name: string; data: any }> = [];
	if (files && files.length > 0) {
		for (const file of files) {
			try {
				const fileId = file?.id;
				const fileName = file?.filename || file?.name || 'file';
				if (fileId) {
					const content = await getFileContentById(fileId);
					if (content) {
						filePayloads.push({ name: fileName, data: content });
					}
				}
			} catch (e) {
				console.error('Failed to fetch file for Pyodide:', e);
			}
		}
	}

	worker.postMessage({
		type: 'execute',
		id,
		code,
		packages,
		files: filePayloads.length > 0 ? filePayloads : undefined
	});

	const timeoutId = setTimeout(() => {
		if (executing) {
			executing = false;
			stderr = 'Execution Time Limit Exceeded';

			worker.terminate();
			pyodideWorker.set(null);

			cb?.(serializeExecutionOutput(stdout, stderr, result));
		}
	}, 60000);

	const onMessage = (event: MessageEvent) => {
		const { id: eventId, ...data } = event.data ?? {};
		if (eventId !== id) return;
		if (data.type && String(data.type).startsWith('fs:')) return;

		console.log('pyodideWorker.onmessage', event);
		clearTimeout(timeoutId);
		worker.removeEventListener('message', onMessage);
		worker.removeEventListener('error', onError);

		if (data['stdout']) stdout = data['stdout'];
		if (data['stderr']) stderr = data['stderr'];
		if (data['result']) result = data['result'];

		cb?.(serializeExecutionOutput(stdout, stderr, result));
		executing = false;
	};

	const onError = (event: ErrorEvent) => {
		console.log('pyodideWorker.onerror', event);
		clearTimeout(timeoutId);
		worker.removeEventListener('message', onMessage);
		worker.removeEventListener('error', onError);

		cb?.(serializeExecutionOutput(stdout, stderr, result));
		executing = false;
	};

	worker.addEventListener('message', onMessage);
	worker.addEventListener('error', onError);
};

export const resolveToolServer = (serverUrl?: string) => {
	const currentSettings = get(settings) as Record<string, any> | undefined;
	const currentToolServers = get(toolServers) as Array<Record<string, any>> | undefined;

	const toolServer = currentSettings?.toolServers?.find(
		(server: any) => server.url === serverUrl
	) as Record<string, any> | undefined;
	const toolServerData = currentToolServers?.find((server: any) => server.url === serverUrl) as
		| any
		| undefined;

	let token: string | null = null;
	if (toolServer) {
		const authType = toolServer?.auth_type ?? 'bearer';
		if (authType === 'bearer') token = toolServer?.key;
		else if (authType === 'session') token = localStorage.token;
	}

	return { toolServer, toolServerData, token };
};

export const executeTool = async (
	data: any,
	cb?: (payload: any) => void,
	chatId?: string
): Promise<void> => {
	if (!get(config)?.features?.enable_tool_servers) {
		cb?.({ error: 'Tool servers are disabled' });
		return;
	}
	const { toolServer, toolServerData, token } = resolveToolServer(data?.server?.url);
	const params = data?.params;

	console.log('executeTool', data, toolServer);

	if (toolServer) {
		const res = await executeToolServer(
			token ?? '',
			toolServer.url,
			data?.name,
			params,
			toolServerData,
			chatId
		);

		console.log('executeToolServer', res);
		cb?.(structuredClone(res));
	} else {
		cb?.({ error: 'Tool Server Not Found' });
	}
};
