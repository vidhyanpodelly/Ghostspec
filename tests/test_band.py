import asyncio
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from functools import partial
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from band.core.types import AgentInput, HistoryProvider, PlatformMessage
from band.testing import FakeAgentTools
from hindsight_client_api.exceptions import ApiException
from hindsight_client_api.models import ChunkData, DeleteDocumentResponse, DocumentResponse, RecallResponse, RecallResult, RetainResponse
import pytest
from typer.testing import CliRunner

from ghostspec.band_agent import GhostSpecAdapter
from ghostspec.cli import app
from ghostspec.contracts import MigrationRule, check_compatibility
from ghostspec.engine import Status, run_check
from ghostspec.memory import MATURE_BANK, MemoryUnavailable, load_history
from ghostspec.migration import MIGRATION, active_evidence, recall_migration, reset_migration


AGENT = "agent-ghostspec"
USER = "user-authorized"
ROOM = "room-authorized"


@pytest.fixture
def providers(monkeypatch, tmp_path):
    stored = {}
    hindsight = Mock()

    async def get_document(bank_id, document_id, *, _request_timeout):
        if (bank_id, document_id) not in stored:
            raise ApiException(status=404)
        item = stored[bank_id, document_id]
        return DocumentResponse(
            id=document_id, bank_id=bank_id, original_text=item["content"], content_hash=None,
            created_at="2026-12-15", updated_at="2026-12-15", memory_unit_count=1, tags=item["tags"],
        )

    async def write(bank_id, items, document_tags):
        for item in items:
            stored[bank_id, item["document_id"]] = item
        return RetainResponse(bank_id=bank_id, success=True, items_count=len(items), var_async=False)

    async def delete_document(bank_id, document_id, *, _request_timeout):
        del stored[bank_id, document_id]
        return DeleteDocumentResponse(success=True, message="", document_id=document_id, memory_units_deleted=1)

    def recall(bank_id, query, **kwargs):
        if "MIG-92" in query:
            item = stored.get((bank_id, MIGRATION.event_id))
            results = [RecallResult(id="migration", text=item["content"], document_id="MIG-92")] if item else []
        else:
            results = [RecallResult(id="incident", text="historical fact", document_id="INC-1042")]
        return RecallResponse(results=results)

    hindsight.documents.get_document = AsyncMock(side_effect=get_document)
    hindsight.documents.delete_document = AsyncMock(side_effect=delete_document)
    hindsight.aretain_batch = AsyncMock(side_effect=write)
    hindsight.recall.side_effect = recall

    @asynccontextmanager
    async def async_memory():
        yield hindsight

    groq = Mock()
    def propose(**kwargs):
        if '"event_id": "INC-1042"' in kwargs["messages"][1]["content"]:
            arguments = ('{"checks":[{"field":"created_at","consumer":"AtlasPay Android",'
                         '"version":"2.4","constraint":"UTC_Z_SUFFIX","evidence_ids":["INC-1042"],'
                         '"reason":"Legacy Android build requires Z."}]}')
        else:
            arguments = '{"checks":[]}'
        function = SimpleNamespace(name="propose_compatibility_checks", arguments=arguments)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            tool_calls=[SimpleNamespace(function=function)]
        ))])

    groq.chat.completions.create.side_effect = propose
    monkeypatch.setattr("ghostspec.engine.connect_memory", lambda: nullcontext(hindsight))
    monkeypatch.setattr("ghostspec.band_agent.connect_memory_async", async_memory)
    monkeypatch.setattr("ghostspec.cli.connect_memory_async", async_memory)
    engine = partial(run_check, groq_client=groq, artifact_root=tmp_path)
    monkeypatch.setattr("ghostspec.band_agent.run_check", engine)
    return SimpleNamespace(stored=stored, hindsight=hindsight, engine=engine)


def _message(content, *, sender=USER, room=ROOM, mentioned=True, sender_type="User"):
    return PlatformMessage(
        id="message-001", room_id=room, content=content, sender_id=sender,
        sender_type=sender_type, sender_name="Authorized display name", message_type="text",
        metadata={"mentions": [{"id": AGENT, "handle": "riverpay/ghostspec"}]} if mentioned else {},
        created_at=datetime.now(UTC),
    )


async def _dispatch(message, adapter=None):
    adapter = adapter or GhostSpecAdapter(AGENT, USER, ROOM)
    tools = FakeAgentTools(room_id=message.room_id, agent_id=AGENT)
    await adapter.on_event(AgentInput(
        msg=message, tools=tools, history=HistoryProvider([]), participants_msg=None,
        contacts_msg=None, is_session_bootstrap=False, room_id=message.room_id,
    ))
    return tools


def test_unmentioned_and_unknown_messages_do_not_run_commands(providers):
    for message in (_message("@GhostSpec confirm MIG-92", mentioned=False), _message("@GhostSpec reset MIG-92")):
        tools = asyncio.run(_dispatch(message))
        tools.assert_no_messages_sent()
    providers.hindsight.aretain_batch.assert_not_awaited()
    providers.hindsight.recall.assert_not_called()


@pytest.mark.parametrize("identity", [
    {"sender": "impostor"}, {"room": "other-room"}, {"sender_type": "Agent"},
])
def test_confirmation_requires_authorized_user_and_room(providers, identity):
    tools = asyncio.run(_dispatch(_message("@GhostSpec confirm MIG-92", **identity)))
    tools.assert_message_sent(content="MIG-92 confirmation denied for this Band user or room.")
    providers.hindsight.aretain_batch.assert_not_awaited()


def test_confirmation_requires_explicit_authorization(providers):
    adapter = GhostSpecAdapter(AGENT, "", ROOM)
    tools = asyncio.run(_dispatch(_message("@GhostSpec confirm MIG-92"), adapter))
    tools.assert_message_sent(content="MIG-92 confirmation denied for this Band user or room.")
    providers.hindsight.aretain_batch.assert_not_awaited()


def test_routing_and_duplicate_confirmation_preserve_incident_and_run_modern_pytest(providers):
    async def scenario():
        adapter = GhostSpecAdapter(AGENT, USER, ROOM)
        before = await _dispatch(_message("@riverpay/ghostspec check"), adapter)
        assert "AtlasPay Android v2.4 [INC-1042]" in before.messages_sent[0]["content"]
        assert "after FAIL (exit 1)" in before.messages_sent[0]["content"]

        first = await _dispatch(_message(f"@[[{AGENT}]] confirm MIG-92"), adapter)
        repeat = await _dispatch(_message("@GhostSpec confirm MIG-92"), adapter)
        assert "MIG-92 recorded" in first.messages_sent[0]["content"]
        assert "MIG-92 already recorded" in repeat.messages_sent[0]["content"]

        after = await _dispatch(_message("@GhostSpec check"), adapter)
        text = after.messages_sent[0]["content"]
        assert "GhostSpec: PASS" in text
        assert "AtlasPay Android v3.2 [MIG-92]" in text
        assert "before PASS (exit 0), after PASS (exit 0)" in text
        assert "AtlasPay Android v2.4 retired" in text

    asyncio.run(scenario())
    providers.hindsight.aretain_batch.assert_awaited_once()
    item = providers.stored[MATURE_BANK, MIGRATION.event_id]
    assert item["update_mode"] == "replace" and item["timestamp"] == MIGRATION.occurred_at
    assert "INC-1042" in load_history()
    assert "MIG-92" not in load_history()


def test_retirement_excludes_only_the_named_version_and_consumer():
    events = load_history()
    other_consumer = events["INC-1042"].model_copy(update={"consumer": "Other Android"})
    assert active_evidence(
        (events["INC-1042"], events["RP-116"], events["RP-113"], other_consumer), MIGRATION,
    ) == (events["RP-113"], other_consumer)


def test_wrong_recalled_migration_content_is_rejected():
    client = Mock()
    client.recall.return_value = RecallResponse(results=[
        RecallResult(id="migration", text="AtlasPay retired every version", document_id="MIG-92"),
    ])
    with pytest.raises(MemoryUnavailable, match="did not match"):
        recall_migration(client, MATURE_BANK)


def test_migration_recall_validates_the_original_chunk():
    client = Mock()
    client.recall.return_value = RecallResponse(
        results=[RecallResult(id="migration", text="Extracted summary", document_id="MIG-92", chunk_id="chunk")],
        chunks={"chunk": ChunkData(id="chunk", text=MIGRATION.model_dump_json(), chunk_index=0, truncated=False)},
    )
    assert recall_migration(client, MATURE_BANK) == MIGRATION
    assert client.recall.call_args.kwargs["include_chunks"]


def test_retirement_without_a_changed_applicable_field_is_unknown(providers, monkeypatch):
    asyncio.run(_dispatch(_message("@GhostSpec confirm MIG-92")))
    from ghostspec.demo import load_demo

    before, _, schema = load_demo()
    monkeypatch.setattr("ghostspec.engine.load_demo", lambda: (before, {**before, "amount": 13000}, schema))
    report = providers.engine(MATURE_BANK)
    assert report.migration == MIGRATION
    assert report.verdict == report.compatibility == Status.UNKNOWN
    assert not report.checks
    assert {event.event_id for event in report.evidence} == {"INC-1042"}


def test_modern_check_cannot_report_pass_when_pytest_fails(providers, monkeypatch):
    asyncio.run(_dispatch(_message("@GhostSpec confirm MIG-92")))
    regression = Mock(side_effect=[
        CompletedProcess([], 0, "", ""),
        CompletedProcess([], 1, "E AssertionError: GhostSpec compatibility failure (OFFSET_COMPATIBLE): bad", ""),
    ])
    monkeypatch.setattr("ghostspec.engine.run_regression", regression)
    report = providers.engine(MATURE_BANK)
    assert report.compatibility == report.verdict == Status.FAIL
    assert [call.args[2] for call in regression.call_args_list] == [MigrationRule.OFFSET_COMPATIBLE] * 2
    assert check_compatibility(MigrationRule.OFFSET_COMPATIBLE, "2026-12-17T10:30:00")


def test_reset_requires_confirmation_and_deletes_only_predefined_document(providers):
    asyncio.run(_dispatch(_message("@GhostSpec confirm MIG-92")))
    providers.stored[MATURE_BANK, "INC-1042"] = {"content": "keep", "tags": []}
    runner = CliRunner()
    rejected = runner.invoke(app, ["reset-migration", "--confirm", "INC-1042"])
    assert rejected.exit_code == 2
    providers.hindsight.documents.delete_document.assert_not_awaited()
    accepted = runner.invoke(app, ["reset-migration", "--confirm", "MIG-92"])
    assert accepted.exit_code == 0 and "MIG-92 deleted" in accepted.output
    providers.hindsight.documents.delete_document.assert_awaited_once_with(
        bank_id=MATURE_BANK, document_id="MIG-92", _request_timeout=15,
    )
    assert list(providers.stored) == [(MATURE_BANK, "INC-1042")]


def test_reset_refuses_non_demo_content_under_same_document_id(providers):
    providers.stored[MATURE_BANK, "MIG-92"] = {"content": "foreign document", "tags": []}
    with pytest.raises(MemoryUnavailable, match="differs"):
        asyncio.run(reset_migration(providers.hindsight))
    providers.hindsight.documents.delete_document.assert_not_awaited()
