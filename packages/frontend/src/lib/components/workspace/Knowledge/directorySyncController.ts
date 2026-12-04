import { computeFileHash } from '$lib/utils/hash';

export type DirectoryFileEntry = { path: string; filename: string; file: File };
export type DirectoryManifestEntry = DirectoryFileEntry & { checksum: string; size: number };

// Helper function to check if a path contains hidden folders
export const hasHiddenFolder = (path) => {
	return path.split('/').some((part) => part.startsWith('.'));
};

export const buildDirectoryManifest = async (
	entries: DirectoryFileEntry[]
): Promise<DirectoryManifestEntry[]> => {
	return Promise.all(
		entries.map(async (entry) => ({
			...entry,
			checksum: await computeFileHash(entry.file),
			size: entry.file.size
		}))
	);
};

export const createMissingDirectories = async (
	diff: any,
	createDirectory: (name: string, parentId: string | null) => Promise<{ id: string }>
) => {
	const directoryIdByPath: Record<string, string> = { ...(diff.directory_map || {}) };

	for (const dirPath of diff.mkdir) {
		const segments = dirPath.split('/');
		const name = segments.at(-1)!;
		const parentPath = segments.slice(0, -1).join('/');
		const parentId = parentPath ? directoryIdByPath[parentPath] : null;

		const directory = await createDirectory(name, parentId);
		if (directory) {
			directoryIdByPath[dirPath] = directory.id;
		}
	}

	return directoryIdByPath;
};
