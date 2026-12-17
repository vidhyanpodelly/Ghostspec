import json
from types import SimpleNamespace
from unittest.mock import Mock

from groq import APITimeoutError, AuthenticationError, BadRequestError, InternalServerError, RateLimitError
import httpx
import pytest

from ghostspec.contracts import Rule
from ghostspec.memory import PAYMENTS_ENDPOINT, load_history
from ghostspec.reasoning import ReasoningMode, propose_checks


CHANGES = {"created_at": {"before": "2026-12-17T10:30:00Z", "after": "2026-12-17T10:30:00+00:00"}}
CHECK = {
    "field": "created_at", "consumer": "AtlasPay Android", "version": "2.4",
    "constraint": "UTC_Z_SUFFIX", "evidence_ids": ["INC-1042"], "reason": "AtlasPay 2.4 requires literal Z.",
}
ARGUMENTS = json.dumps({"checks": [CHECK]})


def tool_response(arguments=ARGUMENTS, name="propose_compatibility_checks"):
    call = SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))])


def json_response(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


@pytest.fixture
def incident():
    return (load_history()["INC-1042"],)


def test_successful_tool_call_uses_recalls_and_validates_proposal(incident):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = tool_response()
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.TOOL
    assert result.error is None
    assert result.checks[0].model_dump(mode="json") == CHECK
    args = create.call_args.kwargs
    assert args["model"] == "openai/gpt-oss-120b"
    assert len(args["tools"]) == 1
    assert args["tools"][0]["function"]["name"] == "propose_compatibility_checks"
    assert args["tools"][0]["function"]["parameters"]["$defs"]["Rule"]["enum"] == list(Rule)
    assert args["timeout"] > 0 and not args["stream"]
    data = json.loads(args["messages"][1]["content"])
    assert data["changed_fields"] == CHANGES
    assert [event["event_id"] for event in data["recalled_evidence"]] == ["INC-1042"]


def test_malformed_arguments_retry_once_then_succeed(incident):
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [tool_response("{"), tool_response()]
    assert propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client).mode == ReasoningMode.TOOL
    assert create.call_count == 2
    assert all("tools" in args.kwargs for args in create.call_args_list)


def _http_error(error_type, status, *, code=None):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(status, request=request)
    return error_type("raw provider error", response=response, body={"error": {"code": code}})


@pytest.mark.parametrize("use_http_error", [False, True])
def test_repeated_tool_failure_uses_separate_strict_schema_request(incident, use_http_error):
    client = Mock()
    create = client.chat.completions.create
    failure = _http_error(BadRequestError, 400, code="tool_use_failed") if use_http_error else tool_response("{")
    create.side_effect = [failure, failure, json_response(ARGUMENTS)]
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.JSON_SCHEMA
    assert result.checks[0].model_dump(mode="json") == CHECK
    assert create.call_count == 3
    strict_args = create.call_args.kwargs
    assert "tools" not in strict_args and "tool_choice" not in strict_args
    assert strict_args["stream"] is False
    assert strict_args["response_format"]["json_schema"]["strict"] is True


def test_invalid_strict_schema_output_has_deterministic_fallback(incident):
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [tool_response("{"), tool_response("{"), json_response("[]")]
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert result.error == "Groq returned an invalid structured proposal."
    assert result.checks[0].evidence_ids == ["INC-1042"]
    assert create.call_count == 3


def test_unknown_tool_is_rejected(incident):
    client = Mock()
    client.chat.completions.create.return_value = tool_response(name="unknown_tool")
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert result.error == "Groq returned an unknown function."


@pytest.mark.parametrize(("key", "value"), [
    ("evidence_ids", ["INC-9999"]), ("evidence_ids", ["RP-107"]),
    ("constraint", "NON_NULL"), ("field", "missing"), ("consumer", "Other Android"), ("version", "4.2"),
])
def test_unverified_or_unrelated_proposal_is_rejected(incident, key, value):
    client = Mock()
    client.chat.completions.create.return_value = tool_response(json.dumps({"checks": [{**CHECK, key: value}]}))
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert result.checks[0].evidence_ids == ["INC-1042"]
    assert result.checks[0].constraint == Rule.UTC_Z_SUFFIX
    assert result.error == "Groq proposed a check without matching verified evidence."


def test_proposal_cannot_invent_constraint_for_unconfirmed_complaint():
    client = Mock()
    client.chat.completions.create.return_value = tool_response(
        json.dumps({"checks": [{**CHECK, "evidence_ids": ["RP-102"]}]})
    )
    result = propose_checks(CHANGES, (load_history()["RP-102"],), PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert not result.checks


def test_omitted_verified_check_cannot_hide_regression(incident):
    client = Mock()
    client.chat.completions.create.return_value = tool_response('{"checks":[]}')
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert result.checks[0].evidence_ids == ["INC-1042"]


@pytest.mark.parametrize("error", [
    APITimeoutError(httpx.Request("POST", "https://api.groq.com")),
    _http_error(RateLimitError, 429),
    _http_error(InternalServerError, 503),
    _http_error(AuthenticationError, 401),
    _http_error(BadRequestError, 400),
])
def test_provider_errors_use_verified_fallback_without_retry(incident, error):
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = error
    result = propose_checks(CHANGES, incident, PAYMENTS_ENDPOINT, client=client)
    assert result.mode == ReasoningMode.DETERMINISTIC
    assert result.checks[0].evidence_ids == ["INC-1042"]
    assert result.error and "raw provider error" not in result.error
    create.assert_called_once()
