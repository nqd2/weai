type Tool = { id?: string; authenticated?: boolean };
type FileReference = { mime_type?: string; mimeType?: string; content_type?: string };
const nativeServices: Record<string, string> = {
	'application/vnd.google-apps.document': 'docs',
	'application/vnd.google-apps.spreadsheet': 'sheets',
	'application/vnd.google-apps.presentation': 'slides'
};

export const workspaceToolIds = (tools: Tool[] = [], files: FileReference[] = []): string[] => {
	const wanted = new Set(['server:mcp:google-drive']);
	for (const file of files) {
		const service = nativeServices[file.mime_type ?? file.mimeType ?? file.content_type ?? ''];
		if (service) wanted.add(`server:mcp:google-${service}`);
	}
	return tools.filter((tool) => wanted.has(tool.id ?? '') && tool.authenticated === true).map((tool) => tool.id!);
};

export const restoredOAuthToolIds = (selected: string[], pending: string | null, tools: Tool[]): string[] =>
	pending && tools.some((tool) => tool.id === pending && tool.authenticated === true)
		? [...new Set([...selected, pending])] : selected;
