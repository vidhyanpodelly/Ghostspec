from datetime import datetime
from enum import StrEnum
from typing import Any

from jsonschema import FormatChecker, ValidationError, validate
from referencing import Registry
from referencing.exceptions import Unresolvable


class Rule(StrEnum):
    UTC_Z_SUFFIX = "UTC_Z_SUFFIX"
    NON_NULL = "NON_NULL"
    INTEGER_ONLY = "INTEGER_ONLY"


class MigrationRule(StrEnum):
    OFFSET_COMPATIBLE = "OFFSET_COMPATIBLE"


def validate_response(response: Any, schema: dict[str, Any], *, local_only: bool = False) -> None:
    options = {"registry": Registry()} if local_only else {}
    try:
        validate(instance=response, schema=schema, format_checker=FormatChecker(), **options)
    except Unresolvable:
        if not local_only:
            raise
        raise ValidationError("Could not resolve a schema reference. Use a self-contained JSON Schema.") from None


def parse_legacy_timestamp(timestamp: str) -> datetime:
    parsed = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    # strptime matches literal characters case-insensitively.
    if not timestamp.endswith("Z"):
        raise ValueError("Expected a literal uppercase Z suffix.")
    return parsed


def check_compatibility(rule: str, value: Any) -> str | None:
    """Return the reason a value violates the rule, or None when it passes."""
    match rule:
        case Rule.UTC_Z_SUFFIX:
            if not isinstance(value, str):
                return "Expected a timestamp string."
            try:
                parse_legacy_timestamp(value)
            except ValueError as error:
                return str(error)
        case Rule.NON_NULL:
            if value is None:
                return "Expected a non-null value."
        case Rule.INTEGER_ONLY:
            if type(value) is not int:
                return "Expected an integer."
        case MigrationRule.OFFSET_COMPATIBLE:
            if not isinstance(value, str):
                return "Expected a timestamp string."
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError as error:
                return str(error)
            if parsed.utcoffset() is None:
                return "Expected a timestamp with a UTC offset."
        case _:
            raise ValueError(f"Unknown compatibility rule: {rule}")
    return None
