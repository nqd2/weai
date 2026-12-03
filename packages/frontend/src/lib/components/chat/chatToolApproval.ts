import { isMandatoryConfirmToolCall } from './hitlDock';

type ChatMessage = Record<string, any>;

export type PendingToolApprovalDetails = {
	message: ChatMessage;
	callId: string;
	item: Record<string, any>;
	queueTotal: number;
	mandatoryConfirm: boolean;
};

const PENDING_STATUSES = new Set(['pending', 'requires_approval']);
const QUEUE_STATUSES = new Set(['pending', 'requires_approval', 'queued']);

const isUnresolvedApprovalCall = (
	item: Record<string, any> | null | undefined,
	resultCallIds: Set<string>,
	statuses: Set<string>
): boolean => {
	const callId = item?.call_id ?? item?.id;
	return Boolean(
		item?.type === 'function_call' &&
			item?.name !== 'ask_user' &&
			typeof item?.status === 'string' &&
			statuses.has(item.status) &&
			callId &&
			!resultCallIds.has(callId)
	);
};

/** Find the newest saved tool call that still needs an approval decision, including queue & risk metadata. */
export const findPendingToolApprovalDetails = (
	messagesNewestFirst: ChatMessage[],
	currentUserId: string | undefined,
	chatOwnerId?: string
): PendingToolApprovalDetails | null => {
	if (!Array.isArray(messagesNewestFirst)) return null;
	for (const message of messagesNewestFirst) {
		if ((message.user_id ?? chatOwnerId ?? currentUserId) !== currentUserId) continue;
		const output = Array.isArray(message.output) ? message.output : [];
		const resultCallIds = new Set<string>(
			output
				.filter((item) => item?.type === 'function_call_output' && item?.call_id)
				.map((item) => item.call_id)
		);
		const pendingCall = output.find((item) =>
			isUnresolvedApprovalCall(item, resultCallIds, PENDING_STATUSES)
		);
		const callId = pendingCall?.call_id ?? pendingCall?.id;
		if (message?.id && callId && pendingCall) {
			const queueTotal = output.filter((item) =>
				isUnresolvedApprovalCall(item, resultCallIds, QUEUE_STATUSES)
			).length;
			return {
				message,
				callId,
				item: pendingCall,
				queueTotal: Math.max(1, queueTotal),
				mandatoryConfirm: isMandatoryConfirmToolCall(pendingCall)
			};
		}
	}
	return null;
};

/** Find the newest saved tool call that still needs an approval decision. */
export const findPendingToolApproval = (
	messagesNewestFirst: ChatMessage[],
	currentUserId: string | undefined,
	chatOwnerId?: string
) => {
	const details = findPendingToolApprovalDetails(messagesNewestFirst, currentUserId, chatOwnerId);
	if (!details) return null;
	return { message: details.message, callId: details.callId };
};
