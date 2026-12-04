import { it, expect } from 'vitest';
import {
	buildDirectoryManifest,
	createMissingDirectories,
	hasHiddenFolder
} from './directorySyncController';
it('preserves file identity, path, size and the checksum used in diff requests', async () => {
	const file = new File(['abc'], 'data.txt');
	expect(await buildDirectoryManifest([{ path: 'docs', filename: file.name, file }])).toEqual([
		{
			path: 'docs',
			filename: 'data.txt',
			file,
			size: 3,
			checksum: 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
		}
	]);
	expect(hasHiddenFolder('docs/.private/a')).toBe(true);
	expect(hasHiddenFolder('docs/visible.txt')).toBe(false);
});
it('resolves new nested folders against parents returned by the server', async () => {
	const calls: unknown[] = [];
	const directories = await createMissingDirectories(
		{ directory_map: { existing: 'root' }, mkdir: ['existing/new', 'existing/new/child'] },
		async (name, parent) => {
			calls.push([name, parent]);
			return { id: name };
		}
	);
	expect(calls).toEqual([
		['new', 'root'],
		['child', 'new']
	]);
	expect(directories['existing/new/child']).toBe('child');
});
