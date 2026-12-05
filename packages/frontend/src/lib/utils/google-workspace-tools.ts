type Tool = { id?: string; authenticated?: boolean };
type FileReference = { mime_type?: string; mimeType?: string; content_type?: string };
const nativeServices: Record<string, { mcp: string; cli: string }> = {
	'application/vnd.google-apps.document': { mcp: 'docs', cli: 'gdocs' },
	'application/vnd.google-apps.spreadsheet': { mcp: 'sheets', cli: 'gsheets' },
	'application/vnd.google-apps.presentation': { mcp: 'slides', cli: 'gslides' }
};

export const workspaceToolIds = (tools: Tool[] = [], files: FileReference[] = []): string[] => {
	const hasCliTools = tools.some((tool) => (tool.id ?? '').startsWith('server:gworkspace:'));
	if (hasCliTools) {
		const wanted = new Set(['server:gworkspace:gdrive']);
		for (const file of files) {
			const entry = nativeServices[file.mime_type ?? file.mimeType ?? file.content_type ?? ''];
			if (entry) wanted.add(`server:gworkspace:${entry.cli}`);
		}
		return tools.filter((tool) => wanted.has(tool.id ?? '') && tool.authenticated === true).map((tool) => tool.id!);
	}

	const wanted = new Set(['server:mcp:google-drive']);
	for (const file of files) {
		const entry = nativeServices[file.mime_type ?? file.mimeType ?? file.content_type ?? ''];
		if (entry) wanted.add(`server:mcp:google-${entry.mcp}`);
	}
	return tools.filter((tool) => wanted.has(tool.id ?? '') && tool.authenticated === true).map((tool) => tool.id!);
};

export const restoredOAuthToolIds = (selected: string[], pending: string | null, tools: Tool[]): string[] =>
	pending && tools.some((tool) => tool.id === pending && tool.authenticated === true)
		? [...new Set([...selected, pending])] : selected;
