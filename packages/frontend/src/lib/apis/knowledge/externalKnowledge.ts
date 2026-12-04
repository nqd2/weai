import { apiFetch } from '$lib/apis/httpClient';

export const getExternalKnowledgeConnections = async (token: string) =>
	apiFetch('/knowledge/external/connections', { method: 'GET', token });

export const createExternalKnowledgeConnection = async (token: string, connection: object) =>
	apiFetch('/knowledge/external/connections', {
		method: 'POST',
		token,
		body: connection
	});

export const updateExternalKnowledgeConnection = async (
	token: string,
	id: string,
	connection: object
) =>
	apiFetch(`/knowledge/external/connections/${id}`, {
		method: 'PATCH',
		token,
		body: connection
	});

export const deleteExternalKnowledgeConnection = async (token: string, id: string) =>
	apiFetch(`/knowledge/external/connections/${id}`, { method: 'DELETE', token });

export const testExternalKnowledgeConnection = async (token: string, id: string) =>
	apiFetch(`/knowledge/external/connections/${id}/test`, { method: 'POST', token });

export const testExternalKnowledgeRetrieval = async (
	token: string,
	id: string,
	payload: object
) =>
	apiFetch(`/knowledge/external/connections/${id}/retrieve-test`, {
		method: 'POST',
		token,
		body: payload
	});

export const testExternalKnowledgeSource = async (token: string, payload: object) =>
	apiFetch('/knowledge/external/source/test', {
		method: 'POST',
		token,
		body: payload
	});

export const createExternalKnowledgeSource = async (token: string, payload: object) =>
	apiFetch('/knowledge/external/source/create', {
		method: 'POST',
		token,
		body: payload
	});

export const updateExternalKnowledgeSource = async (
	token: string,
	id: string,
	payload: object
) =>
	apiFetch(`/knowledge/external/source/${id}`, {
		method: 'PATCH',
		token,
		body: { ...payload, access_grants: undefined }
	});

export const createExternalKnowledge = async (token: string, payload: object) =>
	apiFetch('/knowledge/external/knowledge/create', {
		method: 'POST',
		token,
		body: payload
	});
