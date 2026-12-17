from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from groq import APIConnectionError
from hindsight_client import Hindsight
from hindsight_client_api.models import ChunkData, RecallResponse, RecallResult, RetainResponse
from typer.testing import CliRunner

from ghostspec.cli import app
from ghostspec.engine import Status, run_check
from ghostspec.inputs import load_custom_inputs
from ghostspec.memory import (
    EvidenceLevel, MemoryUnavailable, STAGE_BANKS, ingest_history, load_incident_history, recall_custom_evidence,
)
from ghostspec.reasoning import ReasoningMode


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "orders-api"
ENDPOINT = "GET /v1/orders/{order_id}"
BANK = "orders-test"


def check_args(*, bank=BANK):
    return [
        "check", "--before", str(EXAMPLE / "before.json"), "--after", str(EXAMPLE / "after.json"),
        "--schema", str(EXAMPLE / "schema.json"), "--history", str(EXAMPLE / "history.jsonl"),
        "--endpoint", ENDPOINT, "--bank", bank,
    ]


@pytest.fixture
def inputs():
    return load_custom_inputs(
        EXAMPLE / "before.json", EXAMPLE / "after.json", EXAMPLE / "schema.json", EXAMPLE / "history.jsonl", ENDPOINT,
    )


@pytest.fixture
def memory(monkeypatch):
    documents = {}
    client = Mock(spec=Hindsight)

    def create_bank(bank_id, *, retain_extraction_mode):
        assert retain_extraction_mode == "verbatim"
        documents.setdefault(bank_id, {})

    def retain_batch(bank_id, items):
        for item in items:
            assert item["update_mode"] == "replace"
            documents[bank_id][item["document_id"]] = item
        return RetainResponse(bank_id=bank_id, success=True, items_count=len(items), var_async=False)

    def recall(bank_id, **kwargs):
        assert kwargs["tags_match"] == "any_strict"
        selected = [
            item for item in documents.get(bank_id, {}).values()
            if set(kwargs["tags"]).intersection(item["tags"])
        ]
        return RecallResponse(
            results=[
                RecallResult(
                    id=item["document_id"], document_id=item["document_id"], text="Extracted text",
                    chunk_id=item["document_id"],
                )
                for item in selected
            ],
            chunks={
                item["document_id"]: ChunkData(
                    id=item["document_id"], text=item["content"], chunk_index=0, truncated=False,
                )
                for item in selected
            },
        )

    client.create_bank.side_effect = create_bank
    client.retain_batch.side_effect = retain_batch
    client.recall.side_effect = recall
    monkeypatch.setattr("ghostspec.cli.connect_memory", lambda: nullcontext(client))
    monkeypatch.setattr("ghostspec.engine.connect_memory", lambda: nullcontext(client))
    return SimpleNamespace(client=client, documents=documents)


def groq_proposal(event, **changes):
    completion = Mock()
    check = {
        "field": event.field, "consumer": event.consumer, "version": event.version,
        "constraint": event.constraint, "evidence_ids": [event.event_id],
        "reason": "The consumer requires the value to import an order.",
    }
    function = SimpleNamespace(
        name="propose_compatibility_checks", arguments=json.dumps({"checks": [{**check, **changes}]}),
    )
    completion.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[SimpleNamespace(function=function)]))],
    )
    return completion


def test_default_riverpay_stage_uses_existing_engine_binding(monkeypatch):
    check = Mock(side_effect=RuntimeError("engine invoked"))
    monkeypatch.setattr("ghostspec.cli.run_check", check)
    result = CliRunner().invoke(app, ["check", "--stage", "20"])
    assert str(result.exception) == "engine invoked"
    check.assert_called_once_with(STAGE_BANKS[20])


@pytest.mark.parametrize(("args", "message"), [
    (["check"], "Choose --stage"),
    (["check", "--bank", BANK], "complete input set"),
    ([*check_args(), "--stage", "1"], "--stage cannot"),
    (check_args(bank="ghostspec-cold"), "Reserved demo bank"),
    (["ingest", "--history", str(EXAMPLE / "history.jsonl"), "--bank", "GHOSTSPEC-MATURE"], "Reserved demo bank"),
])
def test_custom_cli_rejects_invalid_mode_before_provider(args, message, memory):
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    assert message in result.output
    memory.client.create_bank.assert_not_called()
    memory.client.recall.assert_not_called()


@pytest.mark.parametrize(("filename", "content", "expected"), [
    ("missing.json", None, "Cannot read"),
    ("before.json", "{broken", "Expecting property name"),
    ("after.json", "[]", "must contain a JSON object"),
    ("schema.json", "{broken", "Expecting property name"),
    ("history.jsonl", '{"field":"invalid-only"}', "event_id"),
])
def test_custom_cli_rejects_missing_and_malformed_files(filename, content, expected, tmp_path, memory):
    option = "--before" if filename == "missing.json" else "--" + filename.split(".")[0]
    path = tmp_path / filename
    if content is not None:
        path.write_text(content, encoding="utf-8")
    args = check_args()
    args[args.index(option) + 1] = str(path)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2 and expected in result.output
    memory.client.recall.assert_not_called()


def test_invalid_ingest_validates_the_entire_history_before_retaining(tmp_path, memory):
    path = tmp_path / "invalid.jsonl"
    path.write_text((EXAMPLE / "complaint.jsonl").read_text(encoding="utf-8") + "INVALID\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["ingest", "--history", str(path), "--bank", BANK])
    assert result.exit_code == 2
    assert "invalid.jsonl:2" in result.output
    memory.client.create_bank.assert_not_called()
    memory.client.retain_batch.assert_not_called()


def test_order_example_same_bank_warn_then_real_pytest_fail(inputs, memory, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    groq = groq_proposal(inputs.history["ORD-102"])
    engine = run_check

    def injected_engine(bank_id, *, custom):
        return engine(bank_id, custom=custom, groq_client=groq, artifact_root=tmp_path)

    monkeypatch.setattr("ghostspec.cli.run_check", injected_engine)
    runner = CliRunner()
    args = check_args()
    ingest = ["ingest", "--bank", BANK, "--history"]

    empty = runner.invoke(app, args)
    assert empty.exit_code == 0 and "Final verdict: UNKNOWN" in empty.output
    complaint = runner.invoke(app, [*ingest, str(EXAMPLE / "complaint.jsonl")])
    assert complaint.exit_code == 0 and "1 incident" in complaint.output
    warm = runner.invoke(app, args)
    assert warm.exit_code == 0 and "Final verdict: WARN" in warm.output
    assert "ORD-101" in warm.output and "Investigate" in warm.output
    groq.chat.completions.create.assert_not_called()

    confirmed = runner.invoke(app, [*ingest, str(EXAMPLE / "history.jsonl")])
    assert confirmed.exit_code == 0 and "2 incident" in confirmed.output
    again = runner.invoke(app, [*ingest, str(EXAMPLE / "history.jsonl")])
    assert again.exit_code == 0
    assert set(memory.documents[BANK]) == {"ORD-101", "ORD-102"}
    assert memory.documents[BANK]["ORD-102"]["timestamp"] == inputs.history["ORD-102"].occurred_at

    mature = runner.invoke(app, args)
    assert mature.exit_code == 1 and "Final verdict: FAIL" in mature.output
    assert "before.json schema validation: PASS" in mature.output
    assert "after.json schema validation: PASS" in mature.output
    assert "before.json pytest: PASS (exit 0)" in mature.output
    assert "after.json pytest: FAIL (exit 1)" in mature.output
    assert "GhostSpec compatibility failure (NON_NULL)" in mature.output
    assert "ORD-102" in mature.output
    assert memory.client.retain_batch.call_count == 3
    assert all(call.kwargs["bank_id"] == BANK for call in memory.client.recall.call_args_list)


def test_dynamic_recall_matches_any_changed_field_with_exact_scope(inputs, memory):
    first = inputs.history["ORD-102"]
    second = first.model_copy(update={"event_id": "ORD-103", "field": "shipping_weight"})
    wrong_endpoint = first.model_copy(update={"event_id": "ORD-104", "endpoint": "GET /v1/invoices"})
    wrong_field = first.model_copy(update={"event_id": "ORD-105", "field": "unrelated"})
    history = {event.event_id: event for event in (first, second, wrong_endpoint, wrong_field)}
    ingest_history(memory.client, BANK, history.values())
    level, evidence = recall_custom_evidence(memory.client, BANK, ENDPOINT, {"shipping_weight", "order_reference"}, history)
    assert level == EvidenceLevel.VERIFIED
    assert set(event.event_id for event in evidence) == {"ORD-102", "ORD-103"}
    request = memory.client.recall.call_args.kwargs
    assert ENDPOINT in request["query"] and "shipping_weight" in request["query"]
    assert "order_reference" in request["query"] and "created_at" not in request["query"]
    assert len(request["tags"]) == 2 and request["tags_match"] == "any_strict"


def test_forged_provider_scope_is_filtered_even_if_recalled(inputs):
    first = inputs.history["ORD-102"]
    wrong_endpoint = first.model_copy(update={"event_id": "ORD-104", "endpoint": "GET /v1/invoices"})
    wrong_field = first.model_copy(update={"event_id": "ORD-105", "field": "unrelated"})
    events = (wrong_endpoint, wrong_field)
    client = Mock(spec=Hindsight)
    client.recall.return_value = RecallResponse(results=[
        RecallResult(id=event.event_id, document_id=event.event_id, text=event.model_dump_json())
        for event in events
    ])
    history = {event.event_id: event for event in events}
    assert recall_custom_evidence(client, BANK, ENDPOINT, {"order_reference"}, history) == (EvidenceLevel.UNKNOWN, ())


def test_recalled_source_must_match_local_history(inputs, memory, tmp_path):
    old_event = inputs.history["ORD-102"].model_copy(update={"version": "1.7"})
    ingest_history(memory.client, BANK, [old_event])
    report = run_check(BANK, custom=inputs, artifact_root=tmp_path)
    assert report.verdict == Status.DEGRADED
    assert "did not match" in report.memory_error and not report.checks


@pytest.mark.parametrize("wrong", [
    {"constraint": "OFFSET_COMPATIBLE"},
    {"evidence_ids": ["ORD-999"]},
    {"version": "2.0"},
])
def test_custom_reasoning_rejects_unverified_proposals(inputs, memory, tmp_path, wrong):
    event = inputs.history["ORD-102"]
    ingest_history(memory.client, BANK, [event])
    report = run_check(BANK, custom=inputs, groq_client=groq_proposal(event, **wrong), artifact_root=tmp_path)
    assert report.reasoning.mode == ReasoningMode.DETERMINISTIC
    assert [check.proposal.evidence_ids for check in report.checks] == [["ORD-102"]]
    assert report.checks[0].proposal.version == "1.8"
    assert report.verdict == Status.FAIL


def test_unavailable_hindsight_degrades_custom_mode(inputs, monkeypatch):
    monkeypatch.setattr("ghostspec.engine.connect_memory", Mock(side_effect=MemoryUnavailable("Provider down.")))
    report = run_check(BANK, custom=inputs)
    assert report.verdict == Status.DEGRADED and not report.checks


def test_removed_optional_field_still_runs_verified_non_null_test(inputs, memory, tmp_path):
    event = inputs.history["ORD-102"]
    ingest_history(memory.client, BANK, [event])
    custom = replace(inputs, after={"order_id": "ord_204"}, schema={**inputs.schema, "required": ["order_id"]})
    report = run_check(BANK, custom=custom, groq_client=groq_proposal(event), artifact_root=tmp_path)
    assert report.schema_errors["after.json"] is None
    assert report.verdict == Status.FAIL
    result = report.checks[0]
    assert result.before.process.returncode == 0 and result.after.process.returncode == 1


def test_custom_groq_fallback_uses_verified_evidence_and_skips_migration(inputs, memory, monkeypatch, tmp_path):
    migration = Mock(side_effect=AssertionError("Demo migration ran for custom inputs"))
    monkeypatch.setattr("ghostspec.engine.recall_migration", migration)
    ingest_history(memory.client, BANK, inputs.history.values())
    groq = Mock()
    groq.chat.completions.create.side_effect = APIConnectionError(request=httpx.Request("POST", "https://api.groq.com"))
    report = run_check(BANK, custom=inputs, groq_client=groq, artifact_root=tmp_path)
    assert report.reasoning.mode == ReasoningMode.DETERMINISTIC and report.reasoning.error
    assert report.compatibility == report.verdict == Status.FAIL
    migration.assert_not_called()


def test_custom_schema_rejects_external_references_before_provider(inputs, memory):
    custom = replace(inputs, schema={"$ref": "https://example.invalid/schema.json"})
    report = run_check(BANK, custom=custom)
    assert report.verdict == Status.FAIL
    assert "self-contained JSON Schema" in report.schema_errors["before.json"]
    memory.client.recall.assert_not_called()
