"""Flatten GLEIF LEI records, and check LEI codes."""

from typing import Any

from jsonschema import Draft202012Validator

type FlatRecord = dict[str, str | None]


def is_valid_lei(lei: str) -> bool:
    """Return True if lei has the ISO 17442 shape and its check digits are right."""
    if len(lei) != 20 or not lei.isascii() or not lei.isalnum() or not lei.isupper():
        return False
    digits = "".join(str(int(char, 36)) for char in lei)
    return int(digits) % 97 == 1


def flatten_lei_record(record: dict[str, Any]) -> FlatRecord:
    """Turn one nested GLEIF record into a flat dict of text fields."""
    attributes = record["attributes"]
    entity = attributes["entity"]
    address = entity["legalAddress"]
    bics = attributes["bic"] or []
    return {
        "lei": attributes["lei"],
        "legal_name": entity["legalName"]["name"],
        "legal_form": entity["legalForm"]["id"],
        "entity_status": entity["status"],
        "registration_status": attributes["registration"]["status"],
        "last_update": attributes["registration"]["lastUpdateDate"],
        "address": ", ".join(address["addressLines"]),
        "city": address["city"],
        "postal_code": address["postalCode"],
        "country": address["country"],
        "bic": " ".join(bics) or None,
    }


def schema_errors(record: FlatRecord, schema: dict[str, Any]) -> list[str]:
    """Return every way record breaks the JSON Schema, sorted; an empty list if none."""
    validator = Draft202012Validator(schema)
    return sorted(error.message for error in validator.iter_errors(record))
