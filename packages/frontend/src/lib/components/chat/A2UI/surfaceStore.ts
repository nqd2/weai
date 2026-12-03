import { get, writable } from 'svelte/store';
import {
	type A2UIMessage,
	type A2UISurfaceRegistry,
	type A2UISurfaceState,
	type ExpandedA2UISurfaceTarget
} from './types';
import { parseA2UIPayload, reduceA2UISurfaces } from './parser';
import { getAtPointer, resolveScopedPath, setAtPointer } from './pointer';

export const expandedA2UISurface = writable<ExpandedA2UISurfaceTarget>(null);

function applyLocalOverrides(
	baseSurfaces: Record<string, A2UISurfaceState>,
	localOverrides: Record<string, Record<string, unknown>>
): Record<string, A2UISurfaceState> {
	let changed = false;
	const merged: Record<string, A2UISurfaceState> = { ...baseSurfaces };

	for (const [surfaceId, overrides] of Object.entries(localOverrides)) {
		const surface = merged[surfaceId];
		if (!surface) continue;
		const entries = Object.entries(overrides);
		if (entries.length === 0) continue;

		let nextDataModel = surface.dataModel;
		for (const [absPath, val] of entries) {
			nextDataModel = setAtPointer(nextDataModel, absPath, val);
		}
		merged[surfaceId] = {
			...surface,
			dataModel: nextDataModel
		};
		changed = true;
	}

	return changed ? merged : baseSurfaces;
}

function stableStringify(value: unknown): string {
	try {
		return JSON.stringify(value) ?? '';
	} catch {
		return '';
	}
}

export function createA2UISurfaceRegistry(): A2UISurfaceRegistry {
	const store = writable<Record<string, A2UISurfaceState>>({});
	let serverSurfaces: Record<string, A2UISurfaceState> = {};
	let localOverrides: Record<string, Record<string, unknown>> = {};

	const emit = () => {
		store.set(applyLocalOverrides(serverSurfaces, localOverrides));
	};

	const ingestMessages = (messages: A2UIMessage[]) => {
		if (!Array.isArray(messages) || messages.length === 0) {
			return;
		}
		const prevServer = serverSurfaces;
		const nextServer = reduceA2UISurfaces(prevServer, messages);

		// Clean up overrides for deleted surfaces or paths explicitly updated by server
		for (const msg of messages) {
			if (msg.deleteSurface?.surfaceId) {
				delete localOverrides[msg.deleteSurface.surfaceId];
			}
			if (msg.updateDataModel?.surfaceId) {
				const sid = msg.updateDataModel.surfaceId;
				const overrides = localOverrides[sid];
				if (overrides) {
					const path = msg.updateDataModel.path?.trim() || '';
					if (!path || path === '/') {
						// Clear overrides for keys whose server value changed
						for (const absPath of Object.keys(overrides)) {
							const before = getAtPointer(prevServer[sid]?.dataModel ?? {}, absPath);
							const after = getAtPointer(nextServer[sid]?.dataModel ?? {}, absPath);
							if (stableStringify(before) !== stableStringify(after)) {
								delete overrides[absPath];
							}
						}
					} else {
						const absUpdated = resolveScopedPath(path);
						for (const absPath of Object.keys(overrides)) {
							if (absPath === absUpdated || absPath.startsWith(`${absUpdated}/`)) {
								delete overrides[absPath];
							}
						}
					}
				}
			}
		}

		serverSurfaces = nextServer;
		emit();
	};

	const reconcileFromMessagePayloads = (
		payloads: Array<{ surfaceId?: string; messages: unknown[] }>
	) => {
		const prevServer = serverSurfaces;
		let nextServer: Record<string, A2UISurfaceState> = {};

		for (const payload of payloads) {
			if (!payload) continue;
			const parsed = parseA2UIPayload(
				payload.surfaceId
					? { surfaceId: payload.surfaceId, messages: payload.messages }
					: payload.messages
			);
			if (parsed.messages.length > 0) {
				nextServer = reduceA2UISurfaces(nextServer, parsed.messages);
			}
		}

		// Preserve local user edits per surfaceId unless the server's value at that path changed
		const nextOverrides: Record<string, Record<string, unknown>> = {};
		for (const [sid, overrides] of Object.entries(localOverrides)) {
			if (!nextServer[sid]) {
				continue;
			}
			const kept: Record<string, unknown> = {};
			for (const [absPath, localVal] of Object.entries(overrides)) {
				const prevServerVal = getAtPointer(prevServer[sid]?.dataModel ?? {}, absPath);
				const nextServerVal = getAtPointer(nextServer[sid]?.dataModel ?? {}, absPath);
				if (stableStringify(prevServerVal) === stableStringify(nextServerVal)) {
					kept[absPath] = localVal;
				}
			}
			if (Object.keys(kept).length > 0) {
				nextOverrides[sid] = kept;
			}
		}

		localOverrides = nextOverrides;
		serverSurfaces = nextServer;
		emit();
	};

	const updateLocalData = (
		surfaceId: string,
		path: string,
		value: unknown,
		scope?: string
	) => {
		const absPath = resolveScopedPath(path, scope);
		if (!absPath) {
			return;
		}
		if (!localOverrides[surfaceId]) {
			localOverrides[surfaceId] = {};
		}
		localOverrides[surfaceId][absPath] = value;

		if (!serverSurfaces[surfaceId]) {
			return;
		}
		emit();
	};

	const getSurface = (surfaceId: string): A2UISurfaceState | undefined => {
		return get(store)[surfaceId];
	};

	const reset = () => {
		serverSurfaces = {};
		localOverrides = {};
		store.set({});
	};

	return {
		subscribe: store.subscribe,
		ingestMessages,
		reconcileFromMessagePayloads,
		updateLocalData,
		getSurface,
		reset
	};
}
