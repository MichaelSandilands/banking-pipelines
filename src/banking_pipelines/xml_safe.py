"""Parse XML from outside the bank safely, and check it against an XML Schema (XSD)."""

from pathlib import Path

from lxml import etree


class UnsafeXmlError(ValueError):
    """Raised for XML this project refuses to read, such as a document with a DOCTYPE."""


def safe_parser() -> etree.XMLParser:
    """Return a parser that never loads anything the XML points to."""
    return etree.XMLParser(
        resolve_entities=False,  # never replace &name; with what a DOCTYPE defines
        no_network=True,  # never fetch anything over the network
        load_dtd=False,  # never load a DTD the document names
        huge_tree=False,  # keep libxml2's limits on depth and size
    )


def parse_xml(data: bytes) -> etree._Element:
    """Parse XML bytes from outside the bank and return the root element.

    Raises:
        UnsafeXmlError: if the document has a DOCTYPE. Statements and payment
            messages never need one, and it is where XML attacks live.
        lxml.etree.XMLSyntaxError: if the bytes are not well-formed XML.
    """
    root = etree.fromstring(data, safe_parser())
    if root.getroottree().docinfo.doctype:
        raise UnsafeXmlError("XML with a DOCTYPE is not accepted")
    return root


def xsd_errors(root: etree._Element, xsd: Path) -> list[str]:
    """Check a document against an XSD file; return every error, in line order."""
    schema = etree.XMLSchema(etree.parse(xsd, safe_parser()))
    if schema.validate(root):
        return []
    errors = sorted(
        schema.error_log, key=lambda error: (error.line, error.column, error.message)
    )
    return [f"line {error.line}: {error.message}" for error in errors]
