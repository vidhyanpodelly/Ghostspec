from dataclasses import dataclass, field
from enum import StrEnum
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import mkdtemp
from typing import Any

from groq import Groq
from jsonschema import SchemaError, ValidationError

from .contracts import validate_response
from .demo import load_demo
from .inputs import CustomInputs
from .memory import (
    EvidenceLevel, HistoryEvent, MemoryUnavailable, PAYMENTS_ENDPOINT, classify_evidence,
    connect_memory, recall_custom_evidence, recall_evidence, validate_custom_bank,
)
from .migration import MigrationEvent, ModernCheck, active_evidence, recall_migration
from .reasoning import ProposedCheck, ReasoningResult, propose_checks
from .regression import is_compatibility_failure, run_regression


class Status(StrEnum):
    UNKNOWN = "UNKNOWN"
    WARN = "WARN"
    PASS = "PASS"
    FAIL = "FAIL"
    DEGRADED = "DEGRADED"


@dataclass(frozen=True)
class TestResult:
    fixture: str
    path: Path
    status: Status
    process: CompletedProcess[str] | None = None
    error: str | None = None


@dataclass(frozen=True)
class CheckResult:
    proposal: ProposedCheck | ModernCheck
    before: TestResult
    after: TestResult


@dataclass
class CheckReport:
    bank_id: str
    before: dict[str, Any]
    after: dict[str, Any]
    schema_errors: dict[str, str | None]
    changes: dict[str, dict[str, Any]] = field(default_factory=dict)
    evidence: tuple[HistoryEvent, ...] = ()
    memory_level: EvidenceLevel | None = None
    memory_error: str | None = None
    migration: MigrationEvent | None = None
    reasoning: ReasoningResult | None = None
    checks: tuple[CheckResult, ...] = ()
    compatibility: Status = Status.UNKNOWN
    execution_error: str | None = None

    @property
    def verdict(self) -> Status:
        if any(self.schema_errors.values()) or self.compatibility == Status.FAIL:
            return Status.FAIL
        if (
            self.memory_error or self.execution_error
            or (self.reasoning and self.reasoning.error)
            or any(Status.DEGRADED in (check.before.status, check.after.status) for check in self.checks)
        ):
            return Status.DEGRADED
        return self.compatibility


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    changes = {}
    for name in sorted(before.keys() | after.keys()):
        if name in before and name in after and (
            json.dumps(before[name], sort_keys=True) == json.dumps(after[name], sort_keys=True)
        ):
            continue
        changes[name] = {
            label: response[name] for label, response in (("before", before), ("after", after))
            if name in response
        }
    return changes


def _test_response(
    fixture: str, response: dict[str, Any], schema: dict[str, Any],
    proposal: ProposedCheck | ModernCheck, directory: Path,
    *, custom: bool = False,
) -> TestResult:
    path = directory / "test_regression.py"
    try:
        options = {"allow_missing_field": True} if custom else {}
        process = run_regression(response, schema, proposal.constraint, proposal.field, artifact_dir=directory, **options)
    except (OSError, RuntimeError, ValueError) as error:
        return TestResult(fixture, path, Status.DEGRADED, error=str(error))
    if process.returncode == 0:
        status = Status.PASS
    elif is_compatibility_failure(process, proposal.constraint):
        status = Status.FAIL
    else:
        status = Status.DEGRADED
    return TestResult(fixture, path, status, process=process)


def run_check(
    bank_id: str,
    *,
    groq_client: Groq | None = None,
    artifact_root: Path = Path(".ghostspec"),
    custom: CustomInputs | None = None,
) -> CheckReport:
    if custom is None:
        before, after, schema = load_demo()
        endpoint = PAYMENTS_ENDPOINT
    else:
        bank_id = validate_custom_bank(bank_id)
        before, after, schema = custom.before, custom.after, custom.schema
        endpoint = custom.endpoint
    schema_errors = {}
    for fixture, response in (("before.json", before), ("after.json", after)):
        try:
            validate_response(response, schema, local_only=custom is not None)
        except (SchemaError, ValidationError) as error:
            schema_errors[fixture] = error.message
        else:
            schema_errors[fixture] = None
    report = CheckReport(bank_id, before, after, schema_errors)
    if any(schema_errors.values()):
        return report

    report.changes = changed_fields(before, after)
    if custom is not None and not report.changes:
        return report
    history_available = False
    try:
        with connect_memory() as client:
            if custom is not None:
                report.memory_level, report.evidence = recall_custom_evidence(
                    client, bank_id, endpoint, report.changes.keys(), custom.history,
                )
            else:
                _, report.evidence = recall_evidence(client, bank_id)
                history_available = True
                report.migration = recall_migration(client, bank_id)
    except MemoryUnavailable as error:
        report.memory_error = str(error)
        if not history_available:
            return report
    evidence = active_evidence(report.evidence, report.migration) if report.migration else report.evidence
    if custom is None:
        report.memory_level = classify_evidence(tuple(
            event for event in evidence if event.field in report.changes
        ))
    if not report.migration and report.memory_level == EvidenceLevel.WARN:
        report.compatibility = Status.WARN
    if custom is not None and report.memory_level != EvidenceLevel.VERIFIED:
        return report
    report.reasoning = propose_checks(report.changes, evidence, endpoint, client=groq_client)
    proposals: tuple[ProposedCheck | ModernCheck, ...] = report.reasoning.checks
    migration = report.migration
    if migration and migration.endpoint == PAYMENTS_ENDPOINT and migration.field in report.changes:
        report.memory_level = EvidenceLevel.VERIFIED
        proposals += (ModernCheck(migration.field, migration.consumer, migration.version, (migration.event_id,)),)
    if not proposals:
        return report

    try:
        artifact_root.mkdir(parents=True, exist_ok=True)
        root = Path(mkdtemp(prefix="check-", dir=artifact_root.resolve()))
    except OSError:
        report.execution_error = "Could not create the regression artifact directory."
        return report

    report.checks = tuple(
        CheckResult(
            proposal,
            _test_response("before.json", before, schema, proposal, root / str(index) / "before", custom=custom is not None),
            _test_response("after.json", after, schema, proposal, root / str(index) / "after", custom=custom is not None),
        )
        for index, proposal in enumerate(proposals, 1)
    )
    statuses = {result.after.status for result in report.checks}
    if Status.FAIL in statuses:
        report.compatibility = Status.FAIL
    elif statuses == {Status.PASS} and all(result.before.status == Status.PASS for result in report.checks):
        report.compatibility = Status.PASS
    return report
