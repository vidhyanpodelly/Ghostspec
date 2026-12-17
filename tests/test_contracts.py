from datetime import datetime

from jsonschema import ValidationError
import pytest

from ghostspec.contracts import Rule, check_compatibility, parse_legacy_timestamp, validate_response
from ghostspec.demo import load_demo


def test_both_fixtures_pass_schema_validation():
    before, after, schema = load_demo()
    validate_response(before, schema)
    validate_response(after, schema)


def test_schema_rejects_invalid_date_time():
    before, _, schema = load_demo()
    with pytest.raises(ValidationError) as error:
        validate_response({**before, "created_at": "2026-02-30T10:30:00Z"}, schema)
    assert error.value.validator == "format"


@pytest.mark.parametrize("field", ["payment_id", "created_at", "amount"])
def test_schema_requires_each_field(field):
    before, _, schema = load_demo()
    del before[field]
    with pytest.raises(ValidationError) as error:
        validate_response(before, schema)
    assert error.value.validator == "required"


def test_legacy_parser_requires_literal_z():
    before, after, _ = load_demo()
    assert parse_legacy_timestamp(before["created_at"]) == datetime(2026, 12, 17, 10, 30)
    with pytest.raises(ValueError):
        parse_legacy_timestamp(after["created_at"])


@pytest.mark.parametrize(
    ("rule", "value", "passes"),
    [
        (Rule.UTC_Z_SUFFIX, "2026-12-17T10:30:00Z", True),
        (Rule.UTC_Z_SUFFIX, "2026-12-17T10:30:00+00:00", False),
        (Rule.UTC_Z_SUFFIX, "2026-12-17T10:30:00z", False),
        (Rule.UTC_Z_SUFFIX, "invalidZ", False),
        (Rule.UTC_Z_SUFFIX, None, False),
        (Rule.NON_NULL, 0, True),
        (Rule.NON_NULL, "", True),
        (Rule.NON_NULL, None, False),
        (Rule.INTEGER_ONLY, 12500, True),
        (Rule.INTEGER_ONLY, 12500.0, False),
        (Rule.INTEGER_ONLY, "12500", False),
        (Rule.INTEGER_ONLY, True, False),
    ],
)
def test_compatibility_rules(rule, value, passes):
    assert (check_compatibility(rule, value) is None) is passes
