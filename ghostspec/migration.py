from dataclasses import dataclass
from datetime import UTC, datetime

from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException
from hindsight_client_api.models import DocumentResponse
from pydantic import ConfigDict, ValidationError

from .contracts import MigrationRule
from .memory import HistoryEvent, MATURE_BANK, MemoryUnavailable, PAYMENTS_ENDPOINT, history_retain_item


class MigrationEvent(HistoryEvent):
    model_config = ConfigDict(extra="forbid", frozen=True)

    retired_version: str


MIGRATION = MigrationEvent(
    event_id="MIG-92",
    occurred_at=datetime(2026, 12, 15, 10, tzinfo=UTC),
    consumer="AtlasPay Android",
    version="3.2",
    retired_version="2.4",
    endpoint=PAYMENTS_ENDPOINT,
    component="format_utc",
    field="created_at",
    event_type="migration_confirmation",
    description=(
        "Synthetic RiverPay migration confirmation. AtlasPay Android v2.4 is retired. "
        "AtlasPay Android v3.2 remains active and verified parsing payment created_at "
        "with both literal UTC Z and numeric UTC offsets."
    ),
    verification="confirmed",
)
_MIGRATION_TAG = "ghostspec-synthetic-migration:MIG-92"


@dataclass(frozen=True)
class ModernCheck:
    field: str
    consumer: str
    version: str
    evidence_ids: tuple[str, ...]
    constraint: MigrationRule = MigrationRule.OFFSET_COMPATIBLE
    reason: str = "The confirmed active version accepts literal Z and numeric UTC offsets."


def _matches_record(content: str | None) -> bool:
    if content is None:
        return False
    try:
        return MigrationEvent.model_validate_json(content) == MIGRATION
    except ValidationError:
        return False


def recall_migration(client: Hindsight, bank_id: str) -> MigrationEvent | None:
    if bank_id != MATURE_BANK:
        return None
    response = client.recall(
        bank_id=bank_id,
        query="Find RiverPay MIG-92 AtlasPay Android v2.4 retirement and verified v3.2 created_at offset parsing.",
        types=["world", "experience"],
        tags=[_MIGRATION_TAG], tags_match="all_strict",
        max_tokens=800, include_chunks=True, max_chunk_tokens=1200,
    )
    found = False
    for result in response.results:
        if result.document_id != MIGRATION.event_id:
            continue
        found = True
        chunk = (response.chunks or {}).get(result.chunk_id) if result.chunk_id else None
        if _matches_record(chunk.text if chunk and not chunk.truncated else None) or _matches_record(result.text):
            return MIGRATION
    if found:
        raise MemoryUnavailable("The recalled MIG-92 document did not match the synthetic confirmation.")
    return None


def active_evidence(events: tuple[HistoryEvent, ...], migration: MigrationEvent) -> tuple[HistoryEvent, ...]:
    return tuple(
        event for event in events
        if (event.consumer, event.version) != (migration.consumer, migration.retired_version)
    )


async def _stored_migration(client: Hindsight) -> DocumentResponse | None:
    try:
        document = await client.documents.get_document(
            bank_id=MATURE_BANK, document_id=MIGRATION.event_id, _request_timeout=15,
        )
    except ApiException as error:
        if error.status == 404:
            return None
        raise
    if (
        document.id != MIGRATION.event_id or document.bank_id != MATURE_BANK
        or _MIGRATION_TAG not in (document.tags or [])
        or not _matches_record(document.original_text)
    ):
        raise MemoryUnavailable("The stored MIG-92 document differs from the predefined synthetic confirmation.")
    return document


async def retain_migration(client: Hindsight) -> bool:
    if await _stored_migration(client) is not None:
        return False
    item = history_retain_item(MIGRATION)
    item["tags"].append(_MIGRATION_TAG)
    response = await client.aretain_batch(bank_id=MATURE_BANK, items=[item], document_tags=[_MIGRATION_TAG])
    if not response.success or response.items_count != 1:
        raise MemoryUnavailable("Hindsight did not retain the MIG-92 confirmation.")
    return True


async def reset_migration(client: Hindsight) -> bool:
    if await _stored_migration(client) is None:
        return False
    try:
        response = await client.documents.delete_document(
            bank_id=MATURE_BANK, document_id=MIGRATION.event_id, _request_timeout=15,
        )
    except ApiException as error:
        if error.status == 404:
            return False
        raise
    if not response.success or response.document_id != MIGRATION.event_id:
        raise MemoryUnavailable("Hindsight did not confirm deletion of the synthetic MIG-92 document.")
    return True
