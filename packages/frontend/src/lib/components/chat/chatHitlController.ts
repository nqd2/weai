import { v4 as uuidv4 } from 'uuid';
import type { ChatInteraction } from './chatInteractionQueue';
import {
	formatHitlToolName,
	isMandatoryConfirmToolCall,
	summarizeToolArguments,
	type HITLConfirmationItem
} from './hitlDock';

export interface GenericConfirmEntry {
	id: string;
	interactionId: string | null;
	kind: 'confirmation' | 'input';
	title: string;
	message: string;
	placeholder?: string;
	value?: string;
	inputType?: string;
	options?: Array<{ label: string; value: string }>;
	callback: (value: any) => void;
}

export const normalizeGenericInputOptions = (
	rawOptions: unknown
): Array<{ label: string; value: string }> | undefined => {
	if (!Array.isArray(rawOptions) || rawOptions.length === 0) return undefined;
	const normalized = rawOptions
		.map((opt) => {
			if (typeof opt === 'string') return { label: opt, value: opt };
			if (opt && typeof opt === 'object' && 'value' in opt) {
				const val = String((opt as any).value ?? '');
				return { label: String((opt as any).label ?? val), value: val };
			}
			return null;
		})
		.filter((opt): opt is { label: string; value: string } => opt !== null);
	return normalized.length > 0 ? normalized : undefined;
};

export const createGenericConfirmController = (
	onChange: (queue: GenericConfirmEntry[]) => void,
	createId: () => string = uuidv4
) => {
	let queue: GenericConfirmEntry[] = [];

	const setQueue = (next: GenericConfirmEntry[]) => {
		queue = next;
		onChange(queue);
	};

	const enqueue = (entry: Omit<GenericConfirmEntry, 'id'>) => {
		if (
			entry.interactionId &&
			queue.some((item) => item.interactionId === entry.interactionId)
		) {
			return;
		}
		setQueue([...queue, { ...entry, id: entry.interactionId ?? createId() }]);
	};

	const resolve = (entry: GenericConfirmEntry, value: any) => {
		if (!queue.includes(entry)) return;
		setQueue(queue.filter((item) => item !== entry));
		entry.callback?.(value);
	};

	const removeByInteractionId = (interactionId: unknown) => {
		if (typeof interactionId !== 'string' || !interactionId) return;
		setQueue(queue.filter((item) => item.interactionId !== interactionId));
	};

	const cancelAll = () => {
		const pending = queue;
		setQueue([]);
		for (const entry of pending) {
			entry.callback?.(false);
		}
	};

	return {
		getQueue: () => queue,
		enqueue,
		resolve,
		removeByInteractionId,
		cancelAll
	};
};

export const buildSavedAskUserPrompt = (
	pendingAskUser: { message: { id?: string }; call: { id?: string; call_id?: string }; args: any } | null,
	onAnswer: (messageId: string, callId: string, answers: Record<string, any>) => void,
	onReject: (messageId: string, callId: string) => void
) => {
	if (!pendingAskUser) return null;
	const messageId = pendingAskUser.message.id ?? '';
	const callId = pendingAskUser.call.call_id || pendingAskUser.call.id || '';
	return {
		show: true,
		questions: Array.isArray(pendingAskUser.args?.questions)
			? pendingAskUser.args.questions
			: [],
		allowOther: pendingAskUser.args?.allow_other !== false,
		timeoutMs: null,
		onConfirm: (value: any) => onAnswer(messageId, callId, value?.answers ?? {}),
		onCancel: () => onReject(messageId, callId)
	};
};

export const buildSocketAskUserPrompt = (
	interaction: ChatInteraction | undefined,
	resolveInteraction: (interaction: ChatInteraction, value: any) => void
) => ({
	id: interaction?.id,
	show: interaction?.type === 'request:user_input',
	questions: interaction?.data?.questions ?? [],
	allowOther: interaction?.data?.allow_other ?? true,
	timeoutMs: interaction?.data?.timeout_ms ?? null,
	onConfirm: (value: any) => interaction && resolveInteraction(interaction, value),
	onCancel: () =>
		interaction &&
		resolveInteraction(interaction, {
			status: 'cancelled',
			answers: {}
		})
});

export interface SelectHitlConfirmationArgs {
	pendingSavedToolApprovalDetails: {
		message: { id?: string };
		callId: string;
		item: any;
		mandatoryConfirm: boolean;
		queueTotal: number;
	} | null;
	resolvingSavedToolCallId: string | null;
	browserInteraction: ChatInteraction | undefined;
	browserInteractions: ChatInteraction[];
	genericConfirmQueue: GenericConfirmEntry[];
	enableToolPermissions: boolean;
	translate: (key: string) => string;
	resolveSavedToolApproval: (
		messageId: string,
		callId: string,
		action: 'approve' | 'reject',
		reason?: string
	) => Promise<void> | void;
	approveAlwaysInThisChat: (
		target:
			| { source: 'saved'; messageId: string; callId: string }
			| { source: 'socket'; interaction: ChatInteraction }
	) => Promise<void> | void;
	resolveBrowserInteraction: (interaction: ChatInteraction, value: any) => void;
	resolveGenericConfirm: (entry: GenericConfirmEntry, value: any) => void;
}

export const selectActiveHitlConfirmation = (
	args: SelectHitlConfirmationArgs
): HITLConfirmationItem | null => {
	const { pendingSavedToolApprovalDetails, browserInteraction, browserInteractions, genericConfirmQueue } =
		args;

	if (pendingSavedToolApprovalDetails) {
		const details = pendingSavedToolApprovalDetails;
		const messageId = details.message.id ?? '';
		const toolName = String(details.item?.name ?? 'tool');
		const rawArgs = details.item?.arguments;
		return {
			id: `saved:${messageId}:${details.callId}`,
			kind: 'tool_approval',
			source: 'saved',
			callId: details.callId,
			messageId,
			toolName,
			displayName: formatHitlToolName(toolName),
			rawArguments: rawArgs,
			argSummaryRows: summarizeToolArguments(toolName, rawArgs),
			workspaceBatchPreview: details.item?.workspace_batch_preview ?? null,
			allowChatWideApproval: !details.mandatoryConfirm && args.enableToolPermissions,
			queueIndex: 0,
			queueTotal: details.queueTotal,
			resolving: args.resolvingSavedToolCallId === details.callId,
			onAllowOnce: () => args.resolveSavedToolApproval(messageId, details.callId, 'approve'),
			onAllowAlwaysInChat: () =>
				args.approveAlwaysInThisChat({
					source: 'saved',
					messageId,
					callId: details.callId
				}),
			onDeny: (reason?: string) =>
				args.resolveSavedToolApproval(messageId, details.callId, 'reject', reason)
		};
	}

	if (browserInteraction?.data?.tool_call) {
		const interaction = browserInteraction;
		const tc = interaction.data.tool_call;
		const toolName = String(tc?.name ?? 'tool');
		const isMandatory = isMandatoryConfirmToolCall(tc);
		const socketQueueTotal = Math.max(
			1,
			browserInteractions.filter((item) => Boolean(item?.data?.tool_call)).length
		);
		return {
			id: `socket:${interaction.id}`,
			kind: 'tool_approval',
			source: 'socket',
			callId: String(tc?.call_id ?? tc?.id ?? interaction.id),
			messageId: interaction.messageId,
			toolName,
			displayName: formatHitlToolName(toolName),
			rawArguments: tc?.arguments,
			argSummaryRows: summarizeToolArguments(toolName, tc?.arguments),
			workspaceBatchPreview: tc?.workspace_batch_preview ?? null,
			allowChatWideApproval: !isMandatory && args.enableToolPermissions,
			queueIndex: 0,
			queueTotal: socketQueueTotal,
			onAllowOnce: () => args.resolveBrowserInteraction(interaction, true),
			onAllowAlwaysInChat: () =>
				args.approveAlwaysInThisChat({
					source: 'socket',
					interaction
				}),
			onDeny: (reason?: string) =>
				args.resolveBrowserInteraction(
					interaction,
					reason ? { approved: false, reason } : false
				)
		};
	}

	const head = genericConfirmQueue[0];
	if (head) {
		if (head.kind === 'confirmation') {
			return {
				id: `confirm:${head.id}`,
				kind: 'confirmation',
				title: head.title || args.translate('Confirm'),
				message: head.message ?? '',
				queueIndex: 0,
				queueTotal: genericConfirmQueue.length,
				onConfirm: () => args.resolveGenericConfirm(head, true),
				onCancel: () => args.resolveGenericConfirm(head, false)
			};
		}
		return {
			id: `input:${head.id}`,
			kind: 'input',
			title: head.title || args.translate('Input'),
			message: head.message ?? '',
			placeholder: head.placeholder ?? '',
			value: head.value ?? '',
			inputType: head.inputType ?? '',
			options: head.options,
			queueIndex: 0,
			queueTotal: genericConfirmQueue.length,
			onConfirm: (value: string) => args.resolveGenericConfirm(head, value),
			onCancel: () => args.resolveGenericConfirm(head, false)
		};
	}

	return null;
};
