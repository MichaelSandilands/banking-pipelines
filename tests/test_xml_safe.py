"""Tests for banking_pipelines.xml_safe."""

from pathlib import Path

import pytest
from lxml import etree

from banking_pipelines.xml_safe import UnsafeXmlError, parse_xml, xsd_errors

XXE = b"""<?xml version="1.0"?>
<!DOCTYPE note [<!ENTITY secret SYSTEM "file:///tmp/lab07_secret.txt">]>
<note>&secret;</note>"""

LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;">]>
<lolz>&lol2;</lolz>"""

SMALL_XSD = """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:element name="amount" type="xs:decimal"/>
</xs:schema>
"""


@pytest.fixture
def small_xsd(tmp_path: Path) -> Path:
    path = tmp_path / "small.xsd"
    path.write_text(SMALL_XSD, encoding="utf-8")
    return path


def test_parse_xml_reads_a_plain_document() -> None:
    root = parse_xml(b"<note><to>Treasury</to></note>")
    assert root.findtext("to") == "Treasury"


@pytest.mark.parametrize("data", [XXE, LAUGHS])
def test_parse_xml_refuses_a_doctype(data: bytes) -> None:
    with pytest.raises(UnsafeXmlError, match="DOCTYPE"):
        parse_xml(data)


def test_parse_xml_refuses_broken_xml() -> None:
    with pytest.raises(etree.XMLSyntaxError):
        parse_xml(b"<note><to>Treasury</note>")


def test_xsd_errors_is_empty_for_a_valid_document(small_xsd: Path) -> None:
    assert xsd_errors(parse_xml(b"<amount>12.50</amount>"), small_xsd) == []


def test_xsd_errors_lists_what_is_wrong(small_xsd: Path) -> None:
    errors = xsd_errors(parse_xml(b"<amount>twelve</amount>"), small_xsd)
    assert errors == [
        "line 1: Element 'amount': 'twelve' is not a valid value of the atomic type 'xs:decimal'."
    ]
