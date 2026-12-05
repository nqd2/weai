import { importChats } from '$lib/apis/chats/crud';

export async function importSidebarChats(
	items: any[],
	pinned = false,
	folderId: string | null = null
) {
	for (const item of items) {
		if (item.chat) {
			await importChats(localStorage.token, [
				{
					chat: item.chat,
					meta: item?.meta ?? {},
					pinned: pinned,
					folder_id: folderId,
					created_at: item?.created_at ?? null,
					updated_at: item?.updated_at ?? null
				}
			]);
		}
	}
}
