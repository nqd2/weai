"""Tests for XLSX Vertical Slice: WeAI -> Doc API V2 -> XLSX Engine -> Tool Result (M2.6)."""

import asyncio
import io
import json
import os
import socket
import sys
import tempfile
import uuid
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.testclient import TestClient

from weai.persistence.v2.bootstrap import BootstrapConfig, bootstrap_v2_database
from weai.persistence.v2.indexing import IndexLifecycleManager
from weai.persistence.v2.ingestion import IngestionPipeline
from weai.persistence.v2.models import (
    WeAIDocument,
    WeAIDocumentRevision,
    WeAIWorkbookCell,
    WeAIWorkbookSheet,
)
from weai.persistence.v2.routers import router
from weai.persistence.v2.routers.documents import (
    ReadSpreadsheetRangeRequest,
    inspect_document_endpoint,
    read_spreadsheet_range_endpoint,
)
from weai.persistence.v2.storage import V2ObjectStore
from weai.persistence.v2.tools.cursor import (
    CursorBuildRetiredError,
    CursorExpiredError,
    CursorInvalidError,
    CursorScopeMismatchError,
    sign_cursor,
    verify_cursor,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "v2"

if sys.platform == "win32":
    try:
        from weai.utils.windows_asyncio import install_windows_selector_policy

        install_windows_selector_policy()
    except ImportError:
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(scope="module")
def event_loop_policy():
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.get_event_loop_policy()


@pytest_asyncio.fixture
async def disposable_pg_schema():
    """Fixture providing an isolated temporary PostgreSQL schema for integration tests."""
    db_url = os.getenv("AGENT_RUNTIME_TEST_POSTGRES_URL")
    if not db_url:
        pytest.skip("Set AGENT_RUNTIME_TEST_POSTGRES_URL to run PostgreSQL integration tests")

    url = make_url(db_url)
    if url.get_backend_name() not in {"postgresql", "postgres"}:
        pytest.fail("AGENT_RUNTIME_TEST_POSTGRES_URL must use PostgreSQL")
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")

    host = url.host or "127.0.0.1"
    port = url.port or 5432
    try:
        sock = socket.create_connection((host, port), timeout=0.5)
        sock.close()
    except (OSError, socket.timeout):
        pytest.skip(f"PostgreSQL server at {host}:{port} is offline")

    schema_name = f"ar_test_vslice_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(url, pool_pre_ping=True)
    schema_url = url.set(query={**dict(url.query), "options": f"-csearch_path={schema_name}"})

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))

        yield schema_url.render_as_string(hide_password=False), schema_name
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        await admin_engine.dispose()


# --- Unit Tests: Wire Budget Pagination & Cursor Security (Offline) ---


def test_cursor_signing_and_verification_cycle():
    """Cursor is signed with HMAC-SHA256 and successfully verified."""
    doc_id = str(uuid.uuid4())
    build_id = str(uuid.uuid4())
    scope = "a" * 64
    source_sha = "b" * 64
    now_ts = int(time.time())

    token = sign_cursor(
        principal_id="user-1",
        tenant_id="default",
        operation="read_spreadsheet_range",
        document_id=doc_id,
        revision=1,
        source_sha256=source_sha,
        build_id=build_id,
        scope_sha256=scope,
        item_ordinal=42,
        now=now_ts,
    )

    payload = verify_cursor(
        token,
        expected_principal_id="user-1",
        expected_tenant_id="default",
        expected_operation="read_spreadsheet_range",
        expected_document_id=doc_id,
        expected_revision=1,
        expected_source_sha256=source_sha,
        expected_build_id=build_id,
        expected_scope_sha256=scope,
        now=now_ts + 1,
    )
    assert payload["position"]["item_ordinal"] == 42
    assert payload["document_id"] == doc_id


def test_cursor_tampering_rejected():
    """Tampered token tag fails HMAC-SHA256 verification with CURSOR_INVALID."""
    now_ts = int(time.time())
    scope = "a" * 64
    source_sha = "b" * 64
    token = sign_cursor(
        principal_id="user-1",
        tenant_id="default",
        operation="read_spreadsheet_range",
        document_id="d1",
        revision=1,
        source_sha256=source_sha,
        build_id="b1",
        scope_sha256=scope,
        item_ordinal=10,
        now=now_ts,
    )
    tampered = token[:-4] + "ffff"

    with pytest.raises(CursorInvalidError) as exc_info:
        verify_cursor(
            tampered,
            expected_principal_id="user-1",
            expected_tenant_id="default",
            expected_operation="read_spreadsheet_range",
            expected_document_id="d1",
            expected_revision=1,
            expected_source_sha256=source_sha,
            expected_build_id="b1",
            expected_scope_sha256=scope,
            now=now_ts + 1,
        )
    assert exc_info.value.code == "CURSOR_INVALID"


def test_cursor_expiration_rejected():
    """Expired cursor token fails verification with CURSOR_EXPIRED."""
    now_ts = int(time.time())
    scope = "a" * 64
    source_sha = "b" * 64
    token = sign_cursor(
        principal_id="user-1",
        tenant_id="default",
        operation="read_spreadsheet_range",
        document_id="d1",
        revision=1,
        source_sha256=source_sha,
        build_id="b1",
        scope_sha256=scope,
        item_ordinal=10,
        now=now_ts,
    )

    with pytest.raises(CursorExpiredError) as exc_info:
        verify_cursor(
            token,
            expected_principal_id="user-1",
            expected_tenant_id="default",
            expected_operation="read_spreadsheet_range",
            expected_document_id="d1",
            expected_revision=1,
            expected_source_sha256=source_sha,
            expected_build_id="b1",
            expected_scope_sha256=scope,
            now=now_ts + 901,
        )
    assert exc_info.value.code == "CURSOR_EXPIRED"


def test_cursor_scope_mismatch_rejected():
    """Cursor used on different sheet or range raises CURSOR_SCOPE_MISMATCH."""
    now_ts = int(time.time())
    source_sha = "b" * 64
    token = sign_cursor(
        principal_id="user-1",
        tenant_id="default",
        operation="read_spreadsheet_range",
        document_id="d1",
        revision=1,
        source_sha256=source_sha,
        build_id="b1",
        scope_sha256="a" * 64,
        item_ordinal=10,
        now=now_ts,
    )

    with pytest.raises(CursorScopeMismatchError) as exc_info:
        verify_cursor(
            token,
            expected_principal_id="user-1",
            expected_tenant_id="default",
            expected_operation="read_spreadsheet_range",
            expected_document_id="d1",
            expected_revision=1,
            expected_source_sha256=source_sha,
            expected_build_id="b1",
            expected_scope_sha256="c" * 64,
            now=now_ts + 1,
        )
    assert exc_info.value.code == "CURSOR_SCOPE_MISMATCH"


def test_cursor_retired_build_rejected():
    """Cursor pinned to a retired build ID raises CURSOR_BUILD_RETIRED."""
    now_ts = int(time.time())
    scope = "a" * 64
    source_sha = "b" * 64
    token = sign_cursor(
        principal_id="user-1",
        tenant_id="default",
        operation="read_spreadsheet_range",
        document_id="d1",
        revision=1,
        source_sha256=source_sha,
        build_id="old_build_id",
        scope_sha256=scope,
        item_ordinal=10,
        now=now_ts,
    )

    with pytest.raises(CursorBuildRetiredError) as exc_info:
        verify_cursor(
            token,
            expected_principal_id="user-1",
            expected_tenant_id="default",
            expected_operation="read_spreadsheet_range",
            expected_document_id="d1",
            expected_revision=1,
            expected_source_sha256=source_sha,
            expected_build_id="active_build_id",
            expected_scope_sha256=scope,
            now=now_ts + 1,
        )
    assert exc_info.value.code == "CURSOR_BUILD_RETIRED"


# --- Integration Tests: Vertical Slice Execution ---


@pytest.mark.asyncio
async def test_xlsx_vertical_slice_e2e_path(disposable_pg_schema, monkeypatch):
    """End-to-End Vertical Slice: Ingest -> Parse/Index -> Inspect -> Read Range with 5952 budget."""
    schema_url, _ = disposable_pg_schema
    await bootstrap_v2_database(BootstrapConfig(database_url=schema_url, environment_id="development"))

    engine = create_async_engine(schema_url)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    import weai.persistence.v2.routers.deps as v2_deps

    monkeypatch.setattr(v2_deps, "get_v2_session_factory", lambda: session_factory)

    with tempfile.TemporaryDirectory() as td:
        store = V2ObjectStore(base_dir=td, prefix="v2/")
        pipeline = IngestionPipeline(session_factory=session_factory, object_store=store)
        idx_mgr = IndexLifecycleManager(session_factory=session_factory)

        # 1. Ingest synthetic multi-sheet workbook
        xlsx_bytes = (FIXTURES_DIR / "xlsx-f05-synthetic.xlsx").read_bytes()
        ingest_res = await pipeline.start_ingestion(
            principal_id="test_principal",
            filename="xlsx-f05-synthetic.xlsx",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            idempotency_key="slice_key_1",
            data=xlsx_bytes,
        )

        doc_id = uuid.UUID(ingest_res["document_id"])
        rev_id = uuid.UUID(ingest_res["revision_id"])

        # 2. Build and activate canonical index
        active = await idx_mgr.build_and_activate_canonical_index(
            document_id=doc_id,
            revision_id=rev_id,
            content_bytes=xlsx_bytes,
            format_type="xlsx",
        )
        assert active is not None

        # 3. Call Inspect endpoint
        async with session_factory() as session:
            inspect_res = await inspect_document_endpoint(
                document_id=str(doc_id),
                revision=None,
                db=session,
                principal="test_principal",
            )
            assert inspect_res["status"] == "complete"
            assert inspect_res["data"]["format_type"] == "xlsx"
            sheets = inspect_res["data"]["sheets"]
            assert len(sheets) >= 1

            target_sheet_name = sheets[0]["sheet_name"]

            # 4. Call Read Spreadsheet Range endpoint with default 5952 budget
            req_body = ReadSpreadsheetRangeRequest(
                sheet_name=target_sheet_name,
                range="A1:Z500",
                max_output_chars=5952,
            )
            page1 = await read_spreadsheet_range_endpoint(
                document_id=str(doc_id),
                body=req_body,
                db=session,
                principal="test_principal",
            )

            # Assert wire JSON pagination budget: len <= 5952
            wire_json = json.dumps(page1, ensure_ascii=False)
            assert len(wire_json) <= 5952
            assert len(page1["data"]["cells"]) > 0
            assert page1["status"] in ("partial", "complete")

            # 5. Cursor continuation loop (lossless verification)
            all_collected_cells = list(page1["data"]["cells"])
            curr_cursor = page1["next_cursor"]
            seen_cursors = set()

            while curr_cursor is not None:
                assert curr_cursor not in seen_cursors, "Cursor pagination repeated a page"
                seen_cursors.add(curr_cursor)
                next_req = ReadSpreadsheetRangeRequest(
                    sheet_name=target_sheet_name,
                    range="A1:Z500",
                    cursor=curr_cursor,
                    max_output_chars=5952,
                )
                next_page = await read_spreadsheet_range_endpoint(
                    document_id=str(doc_id),
                    body=next_req,
                    db=session,
                    principal="test_principal",
                )
                assert len(json.dumps(next_page, ensure_ascii=False)) <= 5952
                assert len(next_page["data"]["cells"]) > 0
                all_collected_cells.extend(next_page["data"]["cells"])
                curr_cursor = next_page["next_cursor"]

            # Verify no duplicate cell coordinates across pages
            coords = [c["coordinate"] for c in all_collected_cells]
            assert len(coords) == len(set(coords)), "Duplicate coordinates across cursor pagination pages!"

            # 6. Verify Budget Too Small Error
            tiny_req = ReadSpreadsheetRangeRequest(
                sheet_name=target_sheet_name,
                range="A1:B10",
                max_output_chars=50,  # Far too small to fit minimal JSON envelope
            )
            with pytest.raises(HTTPException) as exc_info:
                await read_spreadsheet_range_endpoint(
                    document_id=str(doc_id),
                    body=tiny_req,
                    db=session,
                    principal="test_principal",
                )
            assert exc_info.value.status_code == 422
            assert exc_info.value.detail["code"] == "OUTPUT_BUDGET_TOO_SMALL"

    await engine.dispose()
