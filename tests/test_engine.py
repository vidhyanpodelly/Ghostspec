from contextlib import nullcontext
from unittest.mock import Mock

from groq import APIConnectionError
from hindsight_client_api.models import RecallResponse, RecallResult
import httpx

from ghostspec.demo import load_demo
from ghostspec.engine import Status, changed_fields, run_check
from ghostspec.memory import MemoryUnavailable, STAGE_BANKS
from ghostspec.reasoning import ReasoningMode


def test_changed_fields_keep_json_type_changes_and_distinguish_missing_from_null():
    assert changed_fields(
        {"same": {"x": 1, "y": 2}, "number": 1, "removed": None},
        {"same": {"y": 2, "x": 1}, "number": 1.0, "added": None},
    ) == {
        "added": {"after": None},
        "number": {"before": 1, "after": 1.0},
        "removed": {"before": None},
    }


def test_schema_failure_skips_provider_calls(monkeypatch, tmp_path):
    before, after, schema = load_demo()
    del after["created_at"]
    monkeypatch.setattr("ghostspec.engine.load_demo", lambda: (before, after, schema))
    connect = Mock()
    monkeypatch.setattr("ghostspec.engine.connect_memory", connect)
    report = run_check(STAGE_BANKS[20], artifact_root=tmp_path)
    assert report.schema_errors["before.json"] is None
    assert report.schema_errors["after.json"]
    assert report.verdict == Status.FAIL
    assert report.compatibility == Status.UNKNOWN
    connect.assert_not_called()


def test_verified_regression_stays_fail_during_groq_outage_on_any_bank(monkeypatch, tmp_path):
    memory = Mock()
    memory.recall.return_value = RecallResponse(results=[
        RecallResult(id="1", text="Recalled historical incident.", document_id="INC-1042"),
    ])
    monkeypatch.setattr("ghostspec.engine.connect_memory", lambda: nullcontext(memory))
    groq = Mock()
    groq.chat.completions.create.side_effect = APIConnectionError(
        request=httpx.Request("POST", "https://api.groq.com")
    )
    report = run_check(STAGE_BANKS[1], groq_client=groq, artifact_root=tmp_path)
    assert not any(report.schema_errors.values())
    assert report.reasoning.mode == ReasoningMode.DETERMINISTIC
    assert report.reasoning.error
    assert report.compatibility == report.verdict == Status.FAIL
    check, = report.checks
    assert check.proposal.evidence_ids == ["INC-1042"]
    assert check.before.process.returncode == 0
    assert check.after.process.returncode == 1
    assert "GhostSpec compatibility failure (UTC_Z_SUFFIX)" in check.after.process.stdout
    assert check.before.path.is_file() and check.after.path.is_file()


def test_hindsight_outage_is_degraded_with_unknown_compatibility(monkeypatch, tmp_path):
    def unavailable():
        raise MemoryUnavailable("Hindsight unavailable.")

    monkeypatch.setattr("ghostspec.engine.connect_memory", unavailable)
    groq = Mock()
    report = run_check(STAGE_BANKS[20], groq_client=groq, artifact_root=tmp_path)
    assert report.verdict == Status.DEGRADED
    assert report.compatibility == Status.UNKNOWN
    assert report.memory_error and not report.checks
    groq.chat.completions.create.assert_not_called()
