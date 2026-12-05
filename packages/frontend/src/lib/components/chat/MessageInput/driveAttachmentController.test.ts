import { describe, expect, it } from 'vitest';
import {
	buildPickedDriveAttachments,
	resolveDriveConnectTool
} from './driveAttachmentController';

describe('MessageInput driveAttachmentController', () => {
	it('selects gworkspace picker target when workspace CLI or gworkspace tools are active', () => {
		expect(resolveDriveConnectTool({ features: { google_workspace_cli_enabled: true } }, []).id).toBe(
			'server:gworkspace:gdrive'
		);
		expect(resolveDriveConnectTool({}, [{ id: 'server:gworkspace:gmail' }]).id).toBe(
			'server:gworkspace:gdrive'
		);
		expect(resolveDriveConnectTool({}, [{ id: 'server:mcp:google-drive' }]).id).toBe(
			'server:mcp:google-drive'
		);
	});

	it('deduplicates picked Drive files and auto-enables authenticated Drive MCP tool', () => {
		const res = buildPickedDriveAttachments({
			pickedFiles: [
				{
					id: 'd1',
					name: 'Existing.pdf',
					mimeType: 'application/pdf',
					url: 'https://drive.google.com/file/d/d1/view'
				},
				{
					id: 'd2',
					name: 'New.docx',
					mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
					url: 'https://drive.google.com/file/d/d2/view'
				}
			],
			existingFiles: [{ type: 'drive_file', id: 'd1', drive_file_id: 'd1' }],
			availableTools: [{ id: 'server:mcp:google-drive', authenticated: true }],
			selectedToolIds: []
		});

		expect(res.newDriveItems).toHaveLength(1);
		expect(res.newDriveItems[0].id).toBe('d2');
		expect(res.nextFiles).toHaveLength(2);
		expect(res.nextSelectedToolIds).toContain('server:mcp:google-drive');
	});
});
