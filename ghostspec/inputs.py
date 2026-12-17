from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .memory import HistoryEvent, load_incident_history


@dataclass(frozen=True)
class CustomInputs:
    before: dict[str, Any]
    after: dict[str, Any]
    schema: dict[str, Any]
    history: dict[str, HistoryEvent]
    endpoint: str


def _json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        raise ValueError(f"Cannot read {path} as a UTF-8 file.") from None
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}:{error.lineno}:{error.colno}: {error.msg}.") from None
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        raise ValueError(f"{path} must contain only finite JSON numbers.") from None
    return value


def load_custom_inputs(before: Path, after: Path, schema: Path, history: Path, endpoint: str) -> CustomInputs:
    endpoint = endpoint.strip()
    if not endpoint:
        raise ValueError("Endpoint cannot be empty.")
    return CustomInputs(_json_object(before), _json_object(after), _json_object(schema), load_incident_history(history), endpoint)
