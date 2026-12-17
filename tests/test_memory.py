from unittest.mock import call, create_autospec

from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException
from hindsight_client_api.models import ListDocumentsResponse, RecallResponse, RecallResult, RetainResponse
import pytest
from typer.testing import CliRunner

from ghostspec.cli import app
from ghostspec.memory import EvidenceLevel, STAGE_BANKS, classify_evidence, load_history, recall_evidence, seed_banks


@pytest.fixture
def client():
    return create_autospec(Hindsight, instance=True, spec_set=True)


def recalled(*document_ids):
    return RecallResponse(results=[
        RecallResult(id=str(index), text="Provider text is never used for classification.", document_id=document_id)
        for index, document_id in enumerate(document_ids)
    ])


def test_synthetic_history_is_chronological_and_has_no_verified_warm_constraint():
    events = tuple(load_history().values())
    assert len(events) == 19
    assert [event.occurred_at for event in events] == sorted(event.occurred_at for event in events)
    assert "MIG-92" not in {event.event_id for event in events}
    assert all(event.constraint is None for event in events[:4])
    assert classify_evidence(events[:4]) == EvidenceLevel.WARN


def test_seed_uses_expected_bank_partitions_and_replaces_stable_ids(client):
    client.list_documents.return_value = ListDocumentsResponse(items=[], total=0, limit=1, offset=0)
    client.retain_batch.side_effect = lambda bank_id, items: RetainResponse(
        success=True, bank_id=bank_id, items_count=len(items), var_async=False,
    )

    expected_counts = {"ghostspec-cold": 0, "ghostspec-warm": 4, "ghostspec-mature": 19}
    assert seed_banks(client) == expected_counts
    assert seed_banks(client) == expected_counts
    assert client.create_bank.call_args_list == [
        call(bank_id=bank, retain_extraction_mode="verbatim") for bank in expected_counts
    ] * 2
    warm_call, mature_call, warm_repeat, mature_repeat = client.retain_batch.call_args_list
    assert (warm_call, mature_call) == (warm_repeat, mature_repeat)
    for retain_call, bank in zip((warm_call, mature_call), ("ghostspec-warm", "ghostspec-mature"), strict=True):
        assert retain_call.kwargs["bank_id"] == bank
        items = retain_call.kwargs["items"]
        assert [item["document_id"] for item in items] == list(load_history())[:expected_counts[bank]]
        assert all(item["update_mode"] == "replace" and item["timestamp"] for item in items)
        assert all("riverpay-synthetic" in item["tags"] for item in items)


def test_empty_recall_never_reads_fixture(client, monkeypatch):
    client.recall.return_value = recalled()
    def unexpected_read():
        pytest.fail("Empty recall must not read the history fixture.")

    monkeypatch.setattr("ghostspec.memory.load_history", unexpected_read)
    assert recall_evidence(client, "ghostspec-mature") == (EvidenceLevel.UNKNOWN, ())


@pytest.mark.parametrize("stage", [1, 5, 20])
def test_same_recalled_ids_have_same_evidence_level_at_every_stage(client, stage):
    client.recall.return_value = recalled("missing", None, "RP-109", "RP-102", "RP-102")
    level, events = recall_evidence(client, STAGE_BANKS[stage])
    assert level == EvidenceLevel.WARN
    assert [event.event_id for event in events] == ["RP-102"]
    assert all(request.kwargs["bank_id"] == STAGE_BANKS[stage] for request in client.recall.call_args_list)


def test_follow_up_retrieves_verified_source_and_keeps_confirmed_context(client):
    client.recall.side_effect = [
        recalled("RP-112", "RP-107", "RP-102"),
        recalled("INC-1042", "RP-102"),
    ]
    level, events = recall_evidence(client, "ghostspec-cold")
    assert level == EvidenceLevel.VERIFIED
    assert [event.event_id for event in events] == ["RP-102", "INC-1042", "RP-107", "RP-112"]
    assert "version:2.4" in client.recall.call_args.kwargs["tags"]


def test_confirmed_fix_and_other_consumer_versions_do_not_establish_constraint(client):
    client.recall.return_value = recalled("RP-107", "RP-112", "RP-113", "RP-109")
    level, events = recall_evidence(client, "ghostspec-mature")
    assert level == EvidenceLevel.UNKNOWN
    assert [event.event_id for event in events] == ["RP-107", "RP-112", "RP-113"]


def test_missing_credentials_report_degraded(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HINDSIGHT_API_KEY", "")
    monkeypatch.setenv("HINDSIGHT_API_URL", "")
    result = CliRunner().invoke(app, ["memory", "--stage", "1"])
    assert result.exit_code == 1
    assert "DEGRADED" in result.output


def test_provider_error_is_degraded_and_does_not_print_error_body(client, monkeypatch):
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-secret")
    monkeypatch.setenv("HINDSIGHT_API_URL", "https://example.invalid")
    monkeypatch.setattr("ghostspec.memory.Hindsight", lambda **kwargs: client)
    client.__enter__.return_value = client
    client.recall.side_effect = ApiException(status=401, body="test-secret")
    result = CliRunner().invoke(app, ["memory", "--stage", "20"])
    assert result.exit_code == 1
    assert "DEGRADED" in result.output
    assert "HTTP 401" in result.output
    assert "test-secret" not in result.output
