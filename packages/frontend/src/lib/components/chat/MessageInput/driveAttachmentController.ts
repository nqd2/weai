import type { PickedDriveFile } from '$lib/utils/google-drive-picker';
import { workspaceToolIds } from '$lib/utils/google-workspace-tools';

export interface DriveConnectToolTarget {
	id: string;
	serverId: string;
	authType: string;
}

export const resolveDriveConnectTool = (config: any, tools: any[] = []): DriveConnectToolTarget => {
	const useWorkspaceCli =
		Boolean(config?.features?.google_workspace_cli_enabled) ||
		tools.some((t) => String(t?.id ?? '').startsWith('server:gworkspace:'));
	return useWorkspaceCli
		? {
				id: 'server:gworkspace:gdrive',
				serverId: 'gworkspace:gdrive',
				authType: 'google-workspace-picker'
			}
		: {
				id: 'server:mcp:google-drive',
				serverId: 'google-drive',
				authType: 'google-workspace-picker'
			};
};

export interface DriveFileAttachmentItem {
	type: 'drive_file';
	id: string;
	drive_file_id: string;
	name: string;
	mime_type: string;
	url: string;
	status: 'uploaded';
}

export const buildPickedDriveAttachments = (args: {
	pickedFiles: PickedDriveFile[];
	existingFiles: any[];
	availableTools: any[];
	selectedToolIds: string[];
}): {
	newDriveItems: DriveFileAttachmentItem[];
	nextFiles: any[];
	nextSelectedToolIds: string[];
	driveMcpTool: any | undefined;
} => {
	const { pickedFiles, existingFiles, availableTools, selectedToolIds } = args;
	if (!pickedFiles || pickedFiles.length === 0) {
		return {
			newDriveItems: [],
			nextFiles: existingFiles,
			nextSelectedToolIds: selectedToolIds,
			driveMcpTool: undefined
		};
	}

	const existingDriveIds = new Set(
		existingFiles
			.filter((item) => item?.type === 'drive_file')
			.map((item) => item.drive_file_id || item.id)
	);

	const newDriveItems: DriveFileAttachmentItem[] = pickedFiles
		.filter((picked) => picked.id && !existingDriveIds.has(picked.id))
		.map((picked) => ({
			type: 'drive_file',
			id: picked.id,
			drive_file_id: picked.id,
			name: picked.name || picked.id,
			mime_type: picked.mimeType || '',
			url: picked.url || `https://drive.google.com/file/d/${picked.id}/view`,
			status: 'uploaded'
		}));

	const nextFiles = newDriveItems.length > 0 ? [...existingFiles, ...newDriveItems] : existingFiles;
	let nextSelectedToolIds = [
		...new Set([...selectedToolIds, ...workspaceToolIds(availableTools, newDriveItems)])
	];

	const driveMcpTool = (availableTools ?? []).find(
		(tool: any) => tool?.id === 'server:mcp:google-drive'
	);
	if (driveMcpTool && driveMcpTool.authenticated !== false) {
		if (!nextSelectedToolIds.includes(driveMcpTool.id)) {
			nextSelectedToolIds = [...nextSelectedToolIds, driveMcpTool.id];
		}
	}

	return {
		newDriveItems,
		nextFiles,
		nextSelectedToolIds,
		driveMcpTool
	};
};
