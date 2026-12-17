from importlib.resources import files
import json
import subprocess
from typing import Any

from .contracts import Rule
from .regression import run_regression


def load_demo() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    fixtures = files("ghostspec.fixtures")
    return (
        json.loads(fixtures.joinpath("before.json").read_text(encoding="utf-8")),
        json.loads(fixtures.joinpath("after.json").read_text(encoding="utf-8")),
        json.loads(fixtures.joinpath("schema.json").read_text(encoding="utf-8")),
    )


def reproduce_demo() -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    before, after, schema = load_demo()
    return (
        run_regression(before, schema, Rule.UTC_Z_SUFFIX, "created_at"),
        run_regression(after, schema, Rule.UTC_Z_SUFFIX, "created_at"),
    )


def expected_reproduction(
    before: subprocess.CompletedProcess[str], after: subprocess.CompletedProcess[str]
) -> bool:
    return (
        before.returncode == 0
        and after.returncode == 1
        and "AssertionError: GhostSpec compatibility failure (UTC_Z_SUFFIX):" in after.stdout
    )
