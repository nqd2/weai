"""Behavioral checks for Office skill validators and their sandbox entrypoints."""

import base64
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from fastapi import HTTPException
from openpyxl import Workbook
from pptx import Presentation

from weai.agent_runtime.sandbox_server import executor
from weai.agent_runtime.sandbox_server.app import run_workspace
from weai.agent_runtime.sandbox_server.config import RunRequest
from weai.agent_runtime.sandbox_server.workspace import _skill_script
from weai.agent_runtime.skills._office_common.office.validators.base import BaseSchemaValidator


def test_xml_checks_and_idempotent_whitespace_repair(tmp_path):
    path = tmp_path / "document.xml"
    path.write_text("<root><t> hello </t><comment id='1'/><comment id='1'/></root>")
    validator = BaseSchemaValidator(tmp_path)

    assert validator.validate_xml()
    assert not validator.validate_unique_ids()
    assert validator.repair() == 1
    assert 'xml:space="preserve"' in path.read_text()
    assert validator.repair() == 0

    path.write_text("<root>")
    assert not validator.validate_xml()


def test_relationship_targets_and_ids(tmp_path):
    rels = tmp_path / "_rels"
    rels.mkdir()
    document = tmp_path / "document.xml"
    document.write_text(f'<doc xmlns:r="{BaseSchemaValidator.OFFICE_RELATIONSHIPS_NAMESPACE}" r:id="rId1"/>')
    relationship = '<Relationship Id="rId1" Type="urn:image" Target="image.png"/>'
    package_ns = BaseSchemaValidator.PACKAGE_RELATIONSHIPS_NAMESPACE
    (rels / ".rels").write_text(
        f'<Relationships xmlns="{package_ns}"><Relationship Id="doc" Type="urn:doc" Target="document.xml"/></Relationships>'
    )
    (rels / "document.xml.rels").write_text(f'<Relationships xmlns="{package_ns}">{relationship}</Relationships>')
    validator = BaseSchemaValidator(tmp_path)

    assert validator.validate_all_relationship_ids()
    assert not validator.validate_file_references()
    (tmp_path / "image.png").write_bytes(b"image")
    assert validator.validate_file_references()
    document.write_text(f'<doc xmlns:r="{BaseSchemaValidator.OFFICE_RELATIONSHIPS_NAMESPACE}" r:id="missing"/>')
    assert not validator.validate_all_relationship_ids()


def test_content_types_and_schema_resource(tmp_path):
    path = tmp_path / "[Content_Types].xml"
    (tmp_path / "document.xml").write_text("<document/>")
    namespace = BaseSchemaValidator.CONTENT_TYPES_NAMESPACE
    path.write_text(f'<Types xmlns="{namespace}"/>')
    validator = BaseSchemaValidator(tmp_path)
    assert not validator.validate_content_types()
    path.write_text(
        f'<Types xmlns="{namespace}"><Override PartName="/document.xml" ContentType="application/xml"/></Types>'
    )
    assert validator.validate_content_types()
    assert validator.validate_file_against_xsd(path) == (True, set())


def test_xsd_reports_only_defects_added_since_original(tmp_path):
    package = tmp_path / "base.docx"
    path = tmp_path / "[Content_Types].xml"
    types = f'<Types xmlns="{BaseSchemaValidator.CONTENT_TYPES_NAMESPACE}">'
    path.write_text(types + "<Unknown/></Types>")
    with ZipFile(package, "w") as archive:
        archive.write(path, path.name)
    valid, errors = BaseSchemaValidator(tmp_path).validate_file_against_xsd(path)
    assert not valid and errors

    validator = BaseSchemaValidator(tmp_path, original_file=package)
    assert validator.validate_file_against_xsd(path) == (True, set())
    path.write_text(types + "<Different/></Types>")
    valid, errors = validator.validate_file_against_xsd(path)
    assert not valid and any("Different" in error for error in errors)


@pytest.mark.parametrize(
    ("skill", "make_document", "expected"),
    [
        ("docx", Document, "All validations PASSED!"),
        ("pptx", Presentation, "All validations PASSED!"),
        ("xlsx", Workbook, "No XSD schema validation is performed for xlsx"),
    ],
)
@pytest.mark.asyncio
async def test_validate_entrypoint_in_each_sandbox_skill(tmp_path, monkeypatch, skill, make_document, expected):
    monkeypatch.setenv("AGENT_RUNTIME_SANDBOX_WORK_ROOT", str(tmp_path))
    package = BytesIO()
    make_document().save(package)
    filename = f"inputs/file/sample.{skill}"
    request = RunRequest(
        workspace_id="f" * 64,
        skill=skill,
        script="scripts/office/validate.py",
        args=[filename, "--original", filename],
        inputs={filename: base64.b64encode(package.getvalue()).decode("ascii")},
        input_revisions={filename: 1},
    )
    result = await run_workspace(request)
    assert result["exit_code"] == 0, result["stderr"]
    assert expected in result["stdout"]


def test_shared_code_is_not_a_runnable_skill():
    with pytest.raises(HTTPException) as exc:
        _skill_script("_office_common", "scripts/office/validate.py")
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        _skill_script("docx", "scripts/../../_office_common/office/validate.py")
    assert exc.value.status_code == 400


def test_only_office_skills_receive_the_bundled_pythonpath(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "ambient"))
    bundled = Path(executor.__file__).resolve().parents[1] / "skills" / "_office_common"
    for skill in ("docx", "xlsx", "pptx"):
        assert executor._subprocess_environment(tmp_path, skill)["PYTHONPATH"] == str(bundled)
    for skill in ("pdf", None):
        assert "PYTHONPATH" not in executor._subprocess_environment(tmp_path, skill)
