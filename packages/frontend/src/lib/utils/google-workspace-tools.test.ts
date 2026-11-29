import { describe, expect, it } from 'vitest';
import { workspaceToolIds, restoredOAuthToolIds } from './google-workspace-tools';

const tools = ['drive', 'docs', 'sheets', 'slides'].map((service) => ({ id: `server:mcp:google-${service}`, authenticated: true }));
describe('Workspace tool selection', () => {
	it('selects Drive and the native service for attached files, excluding lookalikes and disconnected tools', () => {
		expect(workspaceToolIds([...tools, { id: 'server:mcp:fake-drive', authenticated: true }], [
			{ mime_type: 'application/vnd.google-apps.spreadsheet' },
			{ mime_type: 'application/vnd.google-apps.document' }
		])).toEqual(['server:mcp:google-drive', 'server:mcp:google-docs', 'server:mcp:google-sheets']);
		expect(workspaceToolIds([{ id: 'server:mcp:google-drive', authenticated: false }], [])).toEqual([]);
	});
	it('restores only an authenticated initiating tool after redirect', () => {
		expect(restoredOAuthToolIds(['builtin:search'], 'server:mcp:google-docs', tools)).toEqual(['builtin:search', 'server:mcp:google-docs']);
		expect(restoredOAuthToolIds([], 'server:mcp:untrusted', tools)).toEqual([]);
		expect(restoredOAuthToolIds([], 'server:mcp:google-drive', [{ id: 'server:mcp:google-drive', authenticated: false }])).toEqual([]);
	});
});
