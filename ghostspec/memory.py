from collections.abc import AsyncIterator, Collection, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from enum import StrEnum
from hashlib import sha256
from importlib.resources import files
import json
import os
from pathlib import Path
import re
from typing import Literal

from aiohttp import ClientError
from dotenv import find_dotenv, load_dotenv
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException
from hindsight_client_api.models import RecallResponse
from pydantic import AwareDatetime, BaseModel, ValidationError

from .contracts import Rule


MATURE_BANK = "ghostspec-mature"
STAGE_BANKS = {1: "ghostspec-cold", 5: "ghostspec-warm", 20: MATURE_BANK}
_BANK_SIZES = {"ghostspec-cold": 0, "ghostspec-warm": 4, MATURE_BANK: 19}
_HISTORY_TAG = "riverpay-synthetic"
PAYMENTS_ENDPOINT = "GET /v1/payments/{payment_id}"
_LEGACY_CONSUMER = "AtlasPay Android"
_LEGACY_VERSION = "2.4"
_QUERY = (
    "What did RiverPay learn about created_at timestamp regressions in the payments API "
    "and its shared format_utc serializer? Find AtlasPay complaints, confirmed literal Z "
    "requirements and fixes, and which consumer versions were affected, tested or still active."
)
_FOLLOW_UP = (
    "Find AtlasPay Android v2.4 reports or confirmed incidents involving payment created_at "
    "parsing, format_utc, a literal uppercase Z, or numeric UTC offsets."
)


class HistoryEvent(BaseModel):
    event_id: str
    occurred_at: AwareDatetime
    consumer: str
    version: str
    endpoint: str
    component: str
    field: str
    event_type: str
    description: str
    verification: Literal["confirmed", "unconfirmed"]
    constraint: Rule | None = None


class EvidenceLevel(StrEnum):
    UNKNOWN = "UNKNOWN"
    WARN = "WARN"
    VERIFIED = "VERIFIED"


class MemoryUnavailable(RuntimeError):
    """A safe-to-display explanation of a Hindsight failure."""


def _memory_client() -> Hindsight:
    env_file = find_dotenv(usecwd=True)
    if env_file:
        load_dotenv(env_file)
    url = os.getenv("HINDSIGHT_API_URL", "").strip()
    key = os.getenv("HINDSIGHT_API_KEY", "").strip()
    if not url or not key:
        raise MemoryUnavailable("Set HINDSIGHT_API_URL and HINDSIGHT_API_KEY for live Hindsight.")
    return Hindsight(base_url=url, api_key=key, timeout=45, max_attempts=2)


@contextmanager
def _memory_errors() -> Iterator[None]:
    try:
        yield
    except ApiException as error:
        status = f" (HTTP {error.status})" if isinstance(error.status, int) and error.status else ""
        raise MemoryUnavailable(f"Hindsight request failed{status}.") from None
    except (ClientError, OSError, ValidationError, ValueError):
        raise MemoryUnavailable("Hindsight connection or response failed.") from None


@contextmanager
def connect_memory() -> Iterator[Hindsight]:
    with _memory_errors(), _memory_client() as client:
        yield client


@asynccontextmanager
async def connect_memory_async() -> AsyncIterator[Hindsight]:
    with _memory_errors():
        async with aclosing(_memory_client()) as client:
            yield client


def load_history() -> dict[str, HistoryEvent]:
    fixture = files("ghostspec.fixtures").joinpath("history.jsonl")
    history = {}
    for line in fixture.read_text(encoding="utf-8").splitlines():
        event = HistoryEvent.model_validate_json(line)
        if event.event_id in history:
            raise ValueError("Duplicate event ID in the RiverPay history.")
        history[event.event_id] = event
    return history


def history_retain_item(
    event: HistoryEvent, *, context: str = "Synthetic RiverPay compatibility history", history_tag: str = _HISTORY_TAG,
) -> dict:
    return {
        "document_id": event.event_id,
        "timestamp": event.occurred_at,
        "content": event.model_dump_json(exclude_none=True),
        "context": context,
        "tags": [
            history_tag,
            f"field:{event.field}",
            f"component:{event.component}",
            f"consumer:{event.consumer.lower().replace(' ', '-')}",
            f"version:{event.version}",
            f"verification:{event.verification}",
        ],
        "update_mode": "replace",
    }


def seed_banks(client: Hindsight) -> dict[str, int]:
    events = list(load_history().values())
    if len(events) != max(_BANK_SIZES.values()):
        raise ValueError("Incorrect event count in the RiverPay history.")
    counts = {}
    for bank_id, size in _BANK_SIZES.items():
        client.create_bank(bank_id=bank_id, retain_extraction_mode="verbatim")
        if size:
            items = [history_retain_item(event) for event in events[:size]]
            retained = client.retain_batch(bank_id=bank_id, items=items)
            if not retained.success or retained.items_count != size:
                raise MemoryUnavailable(f"Hindsight did not retain all events for {bank_id}.")
        elif client.list_documents(bank_id=bank_id, limit=1).items:
            raise MemoryUnavailable(f"{bank_id} already contains documents. An empty bank is required.")
        counts[bank_id] = size
    return counts


def _applicable(event: HistoryEvent) -> bool:
    return (
        event.endpoint == PAYMENTS_ENDPOINT
        and event.consumer == _LEGACY_CONSUMER
        and event.version == _LEGACY_VERSION
    )


def classify_evidence(events: tuple[HistoryEvent, ...]) -> EvidenceLevel:
    level = EvidenceLevel.UNKNOWN
    for event in events:
        if event.field != "created_at" or not _applicable(event):
            continue
        if event.verification == "confirmed" and event.constraint == Rule.UTC_Z_SUFFIX:
            return EvidenceLevel.VERIFIED
        if event.verification == "unconfirmed" and event.event_type == "complaint":
            level = EvidenceLevel.WARN
    return level


def recall_evidence(client: Hindsight, bank_id: str) -> tuple[EvidenceLevel, tuple[HistoryEvent, ...]]:
    def recall(query: str, *extra_tags: str) -> RecallResponse:
        return client.recall(
            bank_id=bank_id, query=query, types=["world", "experience"], max_tokens=2500,
            tags=[_HISTORY_TAG, "field:created_at", *extra_tags], tags_match="all_strict",
        )

    history: dict[str, HistoryEvent] | None = None
    matches: dict[str, HistoryEvent] = {}

    def add_events(response: RecallResponse) -> None:
        nonlocal history
        for result in response.results:
            if not result.document_id:
                continue
            if history is None:
                history = load_history()
            event = history.get(result.document_id)
            if event and event.field == "created_at" and (
                event.endpoint == PAYMENTS_ENDPOINT or event.component == "format_utc"
            ):
                matches[event.event_id] = event

    add_events(recall(_QUERY))
    if classify_evidence(tuple(matches.values())) != EvidenceLevel.VERIFIED:
        add_events(recall(_FOLLOW_UP, "consumer:atlaspay-android", f"version:{_LEGACY_VERSION}"))
    evidence = tuple(sorted(matches.values(), key=lambda event: event.occurred_at))
    return classify_evidence(evidence), evidence


def validate_custom_bank(bank_id: str) -> str:
    bank_id = bank_id.strip()
    if bank_id.casefold() in STAGE_BANKS.values():
        raise ValueError("Reserved demo bank. Choose a different --bank for custom history.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", bank_id):
        raise ValueError("Bank names must start with a letter or number and use letters, numbers, dots, underscores or hyphens.")
    return bank_id


def load_incident_history(path: Path) -> dict[str, HistoryEvent]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise ValueError(f"Cannot read {path} as a UTF-8 history file.") from None

    history = {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            event = HistoryEvent.model_validate_json(line)
        except ValidationError as error:
            issues = [
                f"{'.'.join(map(str, item['loc'])) or 'record'}: {item['msg']}"
                for item in error.errors(include_input=False)
            ]
            raise ValueError(f"{path}:{number}: {'; '.join(issues)}") from None
        if any(not value.strip() for value in (event.event_id, event.endpoint, event.field, event.consumer, event.version)):
            raise ValueError(f"{path}:{number}: event_id, endpoint, field, consumer and version must be non-empty.")
        if event.event_id in history:
            raise ValueError(f"{path}:{number}: duplicate event_id.")
        history[event.event_id] = event
    return history


def _scope_tag(endpoint: str, field: str) -> str:
    scope = json.dumps([endpoint, field], separators=(",", ":")).encode("utf-8")
    return f"ghostspec-custom:{sha256(scope).hexdigest()}"


def ingest_history(client: Hindsight, bank_id: str, history: Collection[HistoryEvent]) -> int:
    bank_id = validate_custom_bank(bank_id)
    items = [
        history_retain_item(event, context="API compatibility history", history_tag=_scope_tag(event.endpoint, event.field))
        for event in history
    ]
    client.create_bank(bank_id=bank_id, retain_extraction_mode="verbatim")
    if not items:
        return 0
    retained = client.retain_batch(bank_id=bank_id, items=items)
    if not retained.success or retained.bank_id != bank_id or retained.items_count != len(items):
        raise MemoryUnavailable("Hindsight did not confirm every incident in the batch.")
    return retained.items_count


def _matches_history(source: str, event: HistoryEvent) -> bool:
    try:
        return HistoryEvent.model_validate_json(source) == event
    except ValidationError:
        return False


def recall_custom_evidence(
    client: Hindsight, bank_id: str, endpoint: str, fields: Collection[str], history: dict[str, HistoryEvent],
) -> tuple[EvidenceLevel, tuple[HistoryEvent, ...]]:
    bank_id = validate_custom_bank(bank_id)
    if not fields:
        return EvidenceLevel.UNKNOWN, ()
    names = sorted(fields)
    response = client.recall(
        bank_id=bank_id,
        query=(
            f"Which confirmed compatibility incidents or unconfirmed reports affect {endpoint} "
            f"for any of these changed response fields: {', '.join(names)}? Include consumer versions and constraints."
        ),
        types=["world", "experience"],
        tags=[_scope_tag(endpoint, name) for name in names],
        tags_match="any_strict",
        max_tokens=4096,
        include_chunks=True,
    )
    matches: dict[str, HistoryEvent] = {}
    unmatched = set()
    for result in response.results:
        event = history.get(result.document_id) if result.document_id else None
        if event is None:
            continue
        chunk = (response.chunks or {}).get(result.chunk_id) if result.chunk_id else None
        if not (
            (chunk and not chunk.truncated and _matches_history(chunk.text, event))
            or _matches_history(result.text, event)
        ):
            unmatched.add(event.event_id)
            continue
        matches[event.event_id] = event

    if unmatched.difference(matches):
        raise MemoryUnavailable("A recalled incident did not match the supplied history. Check that both use the same event records.")
    evidence = tuple(sorted(
        (event for event in matches.values() if event.endpoint == endpoint and event.field in fields),
        key=lambda event: (event.occurred_at, event.event_id),
    ))
    if any(event.verification == "confirmed" and event.constraint is not None for event in evidence):
        return EvidenceLevel.VERIFIED, evidence
    if any(event.verification == "unconfirmed" for event in evidence):
        return EvidenceLevel.WARN, evidence
    return EvidenceLevel.UNKNOWN, evidence
