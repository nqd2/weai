"""Common configuration and validation interfaces for Office documents."""

from pathlib import Path

from .content_types import ContentTypeChecks
from .relationships import RelationshipChecks
from .xml_checks import XmlChecks
from .xsd_validator import XsdChecks


class BaseSchemaValidator(XmlChecks, RelationshipChecks, ContentTypeChecks, XsdChecks):
    MC_NAMESPACE = "http://schemas.openxmlformats.org/markup-compatibility/2006"

    XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"

    def __init__(self, unpacked_dir, original_file=None, verbose=False):
        self.unpacked_dir = Path(unpacked_dir).resolve()
        self.original_file = Path(original_file) if original_file else None
        self.verbose = verbose

        self.schemas_dir = Path(__file__).parent.parent / "schemas"

        patterns = ["*.xml", "*.rels"]
        self.xml_files = [
            f for pattern in patterns for f in self.unpacked_dir.rglob(pattern)
        ]

        if not self.xml_files:
            print(f"Warning: No XML files found in {self.unpacked_dir}")

    def validate(self):
        raise NotImplementedError("Subclasses must implement the validate method")

    def repair(self) -> int:
        return self.repair_whitespace_preservation()
