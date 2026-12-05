export interface PresenceLifecycleOptions {
	collaboration: boolean;
	editable: boolean;
	documentId: string;
	socket: any;
	user: any;
}

/**
 * Joins the collaborative document presence room for read-only viewers without
 * mounting the full Yjs editing provider, and leaves cleanly on unmount.
 */
export const attachReadOnlyPresence = ({
	collaboration,
	editable,
	documentId,
	socket,
	user
}: PresenceLifecycleOptions): (() => void) => {
	if (!collaboration || editable || !documentId || !socket || !user) {
		return () => {};
	}

	const join = () => socket.emit('ydoc:document:join', { document_id: documentId });
	socket.on('connect', join);
	if (socket.connected) {
		join();
	}

	return () => {
		socket.off('connect', join);
		if (socket.connected) {
			socket.emit('ydoc:document:leave', { document_id: documentId });
		}
	};
};
