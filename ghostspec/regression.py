from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any

from .contracts import MigrationRule, Rule, validate_response


_REGRESSION_TEST = """\
import json
from pathlib import Path

from ghostspec.contracts import check_compatibility


def test_compatibility():
    data = json.loads(Path(__file__).with_name("case.json").read_text(encoding="utf-8"))
    rule = data["rule"]
    reason = check_compatibility(rule, data["response"].get(data["field"]))
    assert reason is None, f"GhostSpec compatibility failure ({rule}): {reason}"
"""


def run_regression(
    response: dict[str, Any],
    schema: dict[str, Any],
    rule: Rule | MigrationRule,
    field: str,
    *,
    timeout: float = 15,
    artifact_dir: Path | None = None,
    allow_missing_field: bool = False,
) -> subprocess.CompletedProcess[str]:
    validate_response(response, schema)
    rule = MigrationRule(rule) if rule == MigrationRule.OFFSET_COMPATIBLE else Rule(rule)
    if not isinstance(response, dict) or not isinstance(field, str) or (field not in response and not allow_missing_field):
        raise ValueError("Expected a field present in the response.")
    data = json.dumps({"response": response, "rule": rule.value, "field": field}, allow_nan=False)

    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONOPTIMIZE"] = ""
    env["PYTHONIOENCODING"] = "utf-8"
    if artifact_dir is not None:
        artifact_dir.mkdir(parents=True)
    directory_context = (
        nullcontext(artifact_dir) if artifact_dir is not None else TemporaryDirectory(prefix="ghostspec-")
    )
    with directory_context as directory:
        path = Path(directory)
        (path / "test_regression.py").write_text(_REGRESSION_TEST, encoding="utf-8")
        (path / "case.json").write_text(data, encoding="utf-8")
        try:
            return subprocess.run(
                [
                    sys.executable, "-m", "pytest", "-q", "--tb=short", "--color=no",
                    "--noconftest", "test_regression.py",
                ],
                cwd=path,
                env=env,
                capture_output=True,
                encoding="utf-8",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"Regression pytest process timed out after {timeout} seconds.") from error


def is_compatibility_failure(result: subprocess.CompletedProcess[str], rule: Rule | MigrationRule) -> bool:
    return (
        result.returncode == 1
        and f"AssertionError: GhostSpec compatibility failure ({rule}):" in result.stdout
    )
