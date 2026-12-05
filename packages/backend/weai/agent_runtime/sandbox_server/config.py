"""Configuration constants, auth dependency, and request schemas for the sandbox server."""

from __future__ import annotations

import os
import secrets

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field

SKILLS = {'docx', 'xlsx', 'pptx', 'pdf'}
MAX_INPUT_BYTES = 40 * 1024 * 1024
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
MAX_IMAGE_READ_BYTES = 4 * 1024 * 1024
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_FILES = 30
TIMEOUT_SECONDS = 30
DEFAULT_WORKSPACE_TTL_SECONDS = 86_400
DEFAULT_MAX_OPEN_FILES = 512
WORKSPACE_TTL_SECONDS = int(
    os.getenv('AGENT_RUNTIME_SANDBOX_WORKSPACE_TTL_SECONDS', str(DEFAULT_WORKSPACE_TTL_SECONDS))
)
IMAGE_MIME_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
}


def _workspace_ttl_seconds() -> int:
    raw = os.getenv('AGENT_RUNTIME_SANDBOX_WORKSPACE_TTL_SECONDS')
    if raw is not None:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return WORKSPACE_TTL_SECONDS


def _max_open_files() -> int:
    raw = os.getenv('AGENT_RUNTIME_SANDBOX_MAX_OPEN_FILES')
    if raw is not None:
        try:
            value = int(raw)
            if value >= 64:
                return value
        except ValueError:
            pass
    return DEFAULT_MAX_OPEN_FILES


def _authorize(x_agent_runtime_sandbox_token: str | None = Header(default=None)) -> None:
    expected = os.getenv('AGENT_RUNTIME_SANDBOX_TOKEN')
    if not expected:
        raise HTTPException(503, 'Sandbox token is not configured')
    if not x_agent_runtime_sandbox_token or not secrets.compare_digest(x_agent_runtime_sandbox_token, expected):
        raise HTTPException(401, 'Invalid sandbox token')


class RunRequest(BaseModel):
    workspace_id: str
    timeout_seconds: int = Field(default=TIMEOUT_SECONDS, ge=1, le=300)
    language: str | None = None
    code: str | None = None
    skill: str | None = None
    script: str | None = None
    args: list[str] = Field(default_factory=list)
    inputs: dict[str, str] = Field(default_factory=dict)
    input_revisions: dict[str, int | str] = Field(default_factory=dict)


class SyncRequest(BaseModel):
    workspace_id: str
    input_revisions: dict[str, int | str] = Field(default_factory=dict)
    inputs: dict[str, str] = Field(default_factory=dict)


class ReadRequest(BaseModel):
    workspace_id: str
    path: str


class FsListRequest(BaseModel):
    workspace_id: str
    path: str = '.'
    max_depth: int = Field(default=3, ge=1, le=10)
    limit: int = Field(default=200, ge=1, le=500)


class FsReadRequest(BaseModel):
    workspace_id: str
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=200, ge=1)
    max_chars: int = Field(default=20_000, ge=1, le=50_000)
    as_image: bool = False
    raw_text: bool = False


class FsWriteRequest(BaseModel):
    workspace_id: str
    path: str
    content: str
    encoding: str = Field(default='utf-8', pattern='^(utf-8|base64)$')


class FsEditRequest(BaseModel):
    workspace_id: str
    path: str
    target: str
    replacement: str
    replace_all: bool = False


class FsSearchRequest(BaseModel):
    workspace_id: str
    pattern: str
    path: str = 'work'
    glob: str | None = None
    case_insensitive: bool = False
    max_matches: int = Field(default=50, ge=1, le=200)
