import equal from 'fast-deep-equal';
import { isRasterImageContentType } from '$lib/utils/image';

export const collectTrackedChatFiles = (
	existingChatFiles: any[],
	submittedFiles: any[]
): any[] => {
	const tracked = [
		...existingChatFiles,
		...submittedFiles.filter(
			(item) =>
				['doc', 'text', 'note', 'chat', 'folder', 'collection'].includes(item.type) ||
				(item.type === 'file' && !isRasterImageContentType(item?.content_type))
		)
	];
	return tracked.filter(
		(item, index, array) => array.findIndex((candidate) => equal(candidate, item)) === index
	);
};

export interface AssistantResponseEntry {
	id: string;
	parentId: string;
	childrenIds: string[];
	role: 'assistant';
	user_id?: string;
	content: string;
	done: boolean;
	model: string;
	modelName: string;
	modelIdx: number;
	timestamp: number;
}

export const buildAssistantResponseEntries = (args: {
	selectedModelIds: string[];
	availableModels: any[];
	parentId: string;
	userId?: string;
	modelIdxOverride?: number | null;
	createId: () => string;
	timestampSeconds: number;
}): {
	responseMessages: AssistantResponseEntry[];
	responseMessageIds: Record<string, string>;
	messageIdsList: Array<{ model_id: string; message_id: string; modelIdx: number }>;
} => {
	const {
		selectedModelIds,
		availableModels,
		parentId,
		userId,
		modelIdxOverride,
		createId,
		timestampSeconds
	} = args;

	const responseMessages: AssistantResponseEntry[] = [];
	const responseMessageIds: Record<string, string> = {};
	const messageIdsList: Array<{ model_id: string; message_id: string; modelIdx: number }> = [];

	for (const [_modelIdx, modelId] of selectedModelIds.entries()) {
		const model = availableModels.find((m) => m.id === modelId);
		if (!model) continue;

		const resolvedModelIdx = modelIdxOverride ? modelIdxOverride : _modelIdx;
		const responseMessageId = createId();
		const entry: AssistantResponseEntry = {
			parentId,
			id: responseMessageId,
			childrenIds: [],
			role: 'assistant',
			user_id: userId,
			content: '',
			done: false,
			model: model.id,
			modelName: model.name ?? model.id,
			modelIdx: resolvedModelIdx,
			timestamp: timestampSeconds
		};
		responseMessages.push(entry);
		responseMessageIds[`${modelId}-${resolvedModelIdx}`] = responseMessageId;
		messageIdsList.push({
			model_id: modelId,
			message_id: responseMessageId,
			modelIdx: resolvedModelIdx
		});
	}

	return { responseMessages, responseMessageIds, messageIdsList };
};
