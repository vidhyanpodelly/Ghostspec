from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from enum import StrEnum
from importlib.resources import files
import os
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


def history_retain_item(event: HistoryEvent) -> dict:
    return {
        "document_id": event.event_id,
        "timestamp": event.occurred_at,
        "content": event.model_dump_json(exclude_none=True),
        "context": "Synthetic RiverPay compatibility history",
        "tags": [
            _HISTORY_TAG,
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
