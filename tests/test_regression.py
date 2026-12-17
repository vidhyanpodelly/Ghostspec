from jsonschema import ValidationError
import pytest

from ghostspec.contracts import Rule
from ghostspec.demo import expected_reproduction, load_demo, reproduce_demo
from ghostspec.regression import run_regression


def test_regression_runs_real_pytest_for_both_fixtures():
    before, after = reproduce_demo()
    assert before.returncode == 0, before.stdout + before.stderr
    assert after.returncode == 1, after.stdout + after.stderr
    assert "1 passed" in before.stdout
    assert "1 failed" in after.stdout
    assert expected_reproduction(before, after)


def test_source_like_field_and_value_remain_json_data():
    field = "field'; raise AssertionError"
    value = "value\nraise AssertionError('unexpected execution')"
    result = run_regression({field: value}, {"type": "object"}, Rule.NON_NULL, field)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_invalid_fixture_cannot_be_used_to_generate_a_test():
    before, _, schema = load_demo()
    with pytest.raises(ValidationError):
        run_regression({**before, "created_at": "invalid"}, schema, Rule.UTC_Z_SUFFIX, "created_at")
