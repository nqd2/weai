import equal from 'fast-deep-equal';
import { createMessagesList } from '$lib/utils/history';
import { formatA2UIActionMessage, isForbiddenA2UIAction, parseA2UIPayload } from './A2UI/parser';
import type { A2UISurfaceRegistry, A2UIUserActionEvent } from './A2UI/types';

export interface A2UIPayloadBatch {
	surfaceId?: string;
	messages: unknown[];
}

export const extractChronologicalA2UIPayloads = (
	chatHistory: { currentId: string | null; messages: Record<string, any> } | null | undefined
): A2UIPayloadBatch[] => {
	if (!chatHistory?.messages || !chatHistory.currentId) return [];
	const branchMessages = createMessagesList(chatHistory, chatHistory.currentId);
	const payloads: A2UIPayloadBatch[] = [];
	for (const msg of branchMessages) {
		const output = Array.isArray(msg?.output) ? msg.output : [];
		for (const item of output) {
			const rawEmbeds = item?.embeds;
			if (!rawEmbeds) continue;
			const embedList = Array.isArray(rawEmbeds) ? rawEmbeds : [rawEmbeds];
			for (const embed of embedList) {
				if (embed && typeof embed === 'object' && embed.type === 'a2ui') {
					const embedMessages = Array.isArray(embed.messages)
						? embed.messages
						: embed.messages
							? [embed.messages]
							: [];
					if (embedMessages.length > 0) {
						payloads.push({
							surfaceId:
								typeof embed.surfaceId === 'string'
									? embed.surfaceId
									: typeof embed.surface_id === 'string'
										? embed.surface_id
										: undefined,
							messages: embedMessages
						});
					}
				}
			}
		}
	}
	return payloads;
};

export const ingestA2UISurfaceEvent = (registry: A2UISurfaceRegistry, payload: any): void => {
	if (!payload) return;
	const parsed = parseA2UIPayload(
		payload.surfaceId || payload.surface_id
			? {
					surfaceId: payload.surfaceId ?? payload.surface_id,
					messages: Array.isArray(payload.messages) ? payload.messages : [payload]
				}
			: (payload.messages ?? payload)
	);
	if (parsed.messages.length > 0) {
		registry.ingestMessages(parsed.messages);
	}
};

export interface A2UIActionHandlerDeps {
	isReadOnly: () => boolean;
	getSelectedModels: () => string[];
	setSelectedModels: (models: string[]) => void;
	getAvailableModelIds: () => string[];
	getHistory: () => { currentId: string | null; messages: Record<string, any> };
	isMessageQueueEnabled: () => boolean;
	getChatId: () => string;
	enqueueMessage: (chatId: string, prompt: string) => void;
	stopResponse: () => Promise<unknown>;
	waitForRender: () => Promise<void>;
	submitPrompt: (text: string, files: any[]) => Promise<unknown>;
	showError: (message: string) => void;
	translate: (key: string) => string;
}

export const createA2UIActionHandler = (deps: A2UIActionHandlerDeps) => {
	return async (event: A2UIUserActionEvent): Promise<void> => {
		if (deps.isReadOnly()) return;
		if (isForbiddenA2UIAction(event.name)) {
			deps.showError(deps.translate('This action cannot be triggered from an interactive card.'));
			return;
		}
		const formattedText = formatA2UIActionMessage(event).trim();
		if (!formattedText) return;

		const availableIds = deps.getAvailableModelIds();
		const selectedModels = deps.getSelectedModels();
		const sanitizedModels = selectedModels.map((modelId) =>
			availableIds.includes(modelId) ? modelId : ''
		);
		if (!equal(selectedModels, sanitizedModels)) {
			deps.setSelectedModels(sanitizedModels);
		}
		if (sanitizedModels.length === 0 || sanitizedModels.includes('')) {
			deps.showError(deps.translate('Model not selected'));
			return;
		}

		const history = deps.getHistory();
		const lastMessage = history.currentId ? history.messages[history.currentId] : null;
		const assistantGenerating = Boolean(
			lastMessage && lastMessage.role === 'assistant' && !lastMessage.done
		);
		const activeChatId = deps.getChatId();

		if (assistantGenerating && deps.isMessageQueueEnabled() && activeChatId) {
			deps.enqueueMessage(activeChatId, formattedText);
			return;
		}

		if (assistantGenerating) {
			await deps.stopResponse();
			await deps.waitForRender();
		}

		await deps.submitPrompt(formattedText, []);
	};
};
