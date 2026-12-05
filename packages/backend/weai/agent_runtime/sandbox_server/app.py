"""FastAPI application and execution/sync/output endpoints for the sandbox server."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Header

from ..google_cli_broker import GoogleCliRunRequest, run_google_cli_in_workspace
from .config import MAX_OUTPUT_BYTES, MAX_OUTPUT_FILES, ReadRequest, RunRequest, SyncRequest, _authorize
from .executor import _child_setup, _decode_output, _read_excerpt, _run_workspace
from .fs import fs_router
from .workspace import _metadata, _read_output, _save_metadata, _sync_workspace_inputs, _workspace, _workspace_lock

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(fs_router)


@app.post('/sync', dependencies=[Depends(_authorize)])
async def sync_workspace(request: SyncRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        synced, missing, _ = _sync_workspace_inputs(
            root,
            request.input_revisions,
            request.inputs,
            allow_missing=True,
        )
        return {
            'synced': synced,
            'missing_paths': missing,
            'input_paths': sorted(request.input_revisions) if synced else [],
        }


@app.post('/run', dependencies=[Depends(_authorize)])
async def run_workspace(request: RunRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        return await _run_workspace(root, request)


@app.post('/run-google-cli', dependencies=[Depends(_authorize)])
async def run_google_cli(
    request: GoogleCliRunRequest,
    x_google_workspace_access_token: str | None = Header(default=None),
) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _, _, uid = _sync_workspace_inputs(
            root,
            request.input_revisions,
            request.inputs,
            allow_missing=False,
        )
        return await run_google_cli_in_workspace(
            root,
            request,
            x_google_workspace_access_token or '',
            uid=uid,
            child_setup=_child_setup,
            read_excerpt=_read_excerpt,
            decode_output=_decode_output,
            max_output_bytes=MAX_OUTPUT_BYTES,
            max_output_files=MAX_OUTPUT_FILES,
            load_metadata=_metadata,
            save_metadata=_save_metadata,
        )


@app.post('/read', dependencies=[Depends(_authorize)])
async def read_output(request: ReadRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        return _read_output(root, request.path)
