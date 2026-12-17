import asyncio
from difflib import unified_diff
import json
import logging
from pathlib import Path
from typing import Annotated, Any

from jsonschema import ValidationError
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
import typer

from .contracts import validate_response
from .demo import expected_reproduction, load_demo, reproduce_demo
from .engine import Status, run_check
from .inputs import load_custom_inputs
from .memory import (
    STAGE_BANKS, HistoryEvent, MemoryUnavailable, connect_memory, connect_memory_async,
    ingest_history, load_incident_history, recall_evidence, seed_banks, validate_custom_bank,
)
from .migration import MIGRATION, reset_migration as reset_migration_document


app = typer.Typer(
    help="Detect API compatibility regressions that pass schema validation.",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
console = Console()

_STYLES = {"PASS": "green", "WARN": "yellow", "FAIL": "bold red", "DEGRADED": "yellow", "VERIFIED": "cyan"}


@app.callback()
def quiet_providers() -> None:
    for name in ("groq", "hindsight_client", "hindsight_client_api", "httpx", "httpcore", "band"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _heading(detail: str) -> None:
    console.print(Text.assemble(("GhostSpec", "bold cyan"), (f"  |  {detail}", "dim")))


def _status(label: str, status: str, detail: str = "") -> None:
    console.print(Text.assemble((f"{label}: ", ""), (status, _STYLES.get(status, "")), (detail, "")))


def _print_diff(before: dict[str, Any], after: dict[str, Any], title: str = "Synthetic payment responses") -> None:
    lines = unified_diff(
        json.dumps(before, indent=2).splitlines(),
        json.dumps(after, indent=2).splitlines(),
        fromfile="before.json",
        tofile="after.json",
        lineterm="",
    )
    _heading(title)
    console.print(Syntax("\n".join(lines), "diff"))


@app.command()
def diff() -> None:
    """Compare the synthetic responses and validate each against the schema."""
    before, after, schema = load_demo()
    _print_diff(before, after)
    valid = True
    for name, response in (("before.json", before), ("after.json", after)):
        try:
            validate_response(response, schema)
        except ValidationError as error:
            _status(f"{name} schema validation", "FAIL", f" ({error.message})")
            valid = False
        else:
            _status(f"{name} schema validation", "PASS")
    if not valid:
        raise typer.Exit(1)


@app.command()
def reproduce() -> None:
    """Run the legacy timestamp regression against both synthetic responses."""
    _heading("Synthetic payment responses")
    try:
        before, after = reproduce_demo()
    except (RuntimeError, ValidationError) as error:
        console.print(Text(str(error), style="red"))
        raise typer.Exit(1) from error

    for name, result in (("before.json", before), ("after.json", after)):
        _status(f"{name} pytest", "PASS" if result.returncode == 0 else "FAIL", f" (exit {result.returncode})")
        for output in (result.stdout, result.stderr):
            if output.strip():
                console.print(Text(output.rstrip()))

    if not expected_reproduction(before, after):
        raise typer.Exit(1)


@app.command()
def seed() -> None:
    """Seed the three Hindsight banks with synthetic RiverPay history."""
    _heading("Hindsight seed")
    try:
        with connect_memory() as client:
            counts = seed_banks(client)
    except MemoryUnavailable as error:
        console.print(Text(f"DEGRADED: {error}", style="yellow"))
        raise typer.Exit(1) from None
    for bank_id, count in counts.items():
        console.print(f"{bank_id}: {count} synthetic RiverPay events")


@app.command()
def memory(stage: Annotated[int, typer.Option(help="Hindsight bank stage: 1, 5, or 20.")]) -> None:
    """Recall and verify evidence for the payment timestamp change."""
    bank_id = _bank_for_stage(stage)
    _heading("Hindsight recall")
    try:
        with connect_memory() as client:
            level, events = recall_evidence(client, bank_id)
    except MemoryUnavailable as error:
        console.print(Text(f"{bank_id}: DEGRADED ({error})", style="yellow"))
        raise typer.Exit(1) from None

    _status(bank_id, level)
    _print_evidence(events)


def _bank_for_stage(stage: int) -> str:
    if stage not in STAGE_BANKS:
        raise typer.BadParameter("Choose 1, 5, or 20.", param_hint="--stage")
    return STAGE_BANKS[stage]


def _print_evidence(events: tuple[HistoryEvent, ...], title: str = "Synthetic RiverPay evidence") -> None:
    if not events:
        console.print(Text("No historical evidence recalled.", style="dim"))
        return
    table = Table(title=title, header_style="cyan", pad_edge=False)
    table.add_column("Document ID", style="bold cyan", no_wrap=True)
    table.add_column("Consumer", style="cyan")
    table.add_column("Date (UTC)", no_wrap=True)
    table.add_column("Verification", no_wrap=True)
    for event in events:
        table.add_row(
            Text(event.event_id), Text(f"{event.consumer} v{event.version}"),
            event.occurred_at.date().isoformat(),
            Text(event.verification, style="yellow" if event.verification == "unconfirmed" else "cyan"),
        )
    console.print(table)


@app.command()
def ingest(
    history: Annotated[Path, typer.Option(help="Incident history JSONL file.")],
    bank: Annotated[str, typer.Option(help="Custom Hindsight bank.")],
) -> None:
    """Retain incident history in a custom bank without clearing it."""
    try:
        bank_id = validate_custom_bank(bank)
        events = load_incident_history(history)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None
    try:
        with connect_memory() as client:
            count = ingest_history(client, bank_id, events.values())
    except MemoryUnavailable as error:
        _status("Hindsight ingestion", "DEGRADED", f" ({error})")
        raise typer.Exit(1) from None
    console.print(Text(f"Hindsight confirmed {count} incident records in {bank_id}.", style="cyan"))


@app.command()
def check(
    stage: Annotated[int | None, typer.Option(help="RiverPay Hindsight bank stage: 1, 5, or 20.")] = None,
    before: Annotated[Path | None, typer.Option(help="Original JSON response for a custom check.")] = None,
    after: Annotated[Path | None, typer.Option(help="Changed JSON response for a custom check.")] = None,
    schema: Annotated[Path | None, typer.Option(help="JSON Schema for a custom check.")] = None,
    history: Annotated[Path | None, typer.Option(help="Incident history JSONL for evidence validation.")] = None,
    endpoint: Annotated[str | None, typer.Option(help="Exact endpoint as recorded in the incident history.")] = None,
    bank: Annotated[str | None, typer.Option(help="Custom Hindsight bank to recall from.")] = None,
) -> None:
    """Check a response change against recalled compatibility evidence."""
    options = {"--before": before, "--after": after, "--schema": schema, "--history": history, "--endpoint": endpoint, "--bank": bank}
    custom = any(value is not None for value in options.values())
    if custom:
        if stage is not None:
            raise typer.BadParameter("--stage cannot be combined with custom input options.", param_hint="--stage")
        missing = [name for name, value in options.items() if value is None]
        if missing:
            raise typer.BadParameter(f"Custom checks require the complete input set. Missing {', '.join(missing)}.")
        try:
            bank_id = validate_custom_bank(bank)
            inputs = load_custom_inputs(before, after, schema, history, endpoint)
        except ValueError as error:
            raise typer.BadParameter(str(error)) from None
        report = run_check(bank_id, custom=inputs)
        _print_diff(report.before, report.after, f"API responses | {inputs.endpoint}")
    else:
        if stage is None:
            raise typer.BadParameter("Choose --stage 1, 5, or 20, or supply all custom input options.")
        report = run_check(_bank_for_stage(stage))
        _print_diff(report.before, report.after)
    for fixture, error in report.schema_errors.items():
        _status(f"{fixture} schema validation", "FAIL" if error else "PASS", f" ({error})" if error else "")

    console.print(Text(f"Memory source: Hindsight / {report.bank_id}", style="cyan"))
    if report.memory_error:
        _status("Hindsight health", "DEGRADED", f" ({report.memory_error})")
    if report.memory_level is not None:
        if not report.memory_error:
            console.print("Hindsight health: OK")
        _status("Historical evidence", report.memory_level)
        evidence = report.evidence + ((report.migration,) if report.migration else ())
        if custom:
            _print_evidence(evidence, "Recalled compatibility evidence")
            for event in report.evidence:
                if event.verification == "unconfirmed":
                    console.print(Text(f"Investigate {event.event_id} for {event.consumer} v{event.version}, field {event.field}.", style="yellow"))
        else:
            _print_evidence(evidence)
    elif not report.memory_error:
        console.print("Hindsight recall: not run")
    if report.migration:
        event = report.migration
        console.print(Text(
            f"{event.event_id}: {event.consumer} v{event.retired_version} retired, v{event.version} active.",
            style="cyan",
        ))

    if report.reasoning is None:
        console.print("Groq reasoning: not run")
    else:
        console.print(f"Reasoning mode: {report.reasoning.mode}")
        if report.reasoning.error:
            _status("Groq health", "DEGRADED", f" ({report.reasoning.error})")
        else:
            console.print("Groq health: OK")
        if not report.checks:
            console.print("Reasoning summary: No verified checks executed.")

    if not report.checks:
        console.print("Pytest: no checks run")
    if report.execution_error:
        console.print(Text(report.execution_error))
    for result in report.checks:
        proposal = result.proposal
        console.print(Text.assemble(
            (f"{proposal.field} | {proposal.consumer} v{proposal.version} | {proposal.constraint} | ", ""),
            (", ".join(proposal.evidence_ids), "bold cyan"),
        ))
        console.print(Text(f"Reasoning summary: {proposal.reason}"))
        for test in (result.before, result.after):
            if test.path.is_file():
                console.print(Text(f"Generated regression test: {test.path}"))
            if test.process is None:
                _status(f"{test.fixture} pytest", test.status, f" ({test.error})")
                continue
            _status(f"{test.fixture} pytest", test.status, f" (exit {test.process.returncode})")
            if test.status == Status.FAIL:
                failure = next((line for line in test.process.stdout.splitlines() if "E   AssertionError:" in line), "")
                if failure:
                    console.print(Text(failure.removeprefix("E   "), style="red"))
            elif test.status == Status.DEGRADED:
                console.print(Text((test.process.stderr or test.process.stdout).rstrip(), style="yellow"))

    _status("Compatibility", report.compatibility)
    _status("Final verdict", report.verdict)
    if report.verdict in (Status.FAIL, Status.DEGRADED):
        raise typer.Exit(1)


@app.command()
def demo() -> None:
    """Run all three Hindsight stages in order."""
    _heading("Synthetic RiverPay demo")
    table = Table("Stage", "Schema", "History", "Compatibility", "Verdict", "After pytest", pad_edge=False)
    degraded = False
    for stage, bank in STAGE_BANKS.items():
        report = run_check(bank)
        schema = "FAIL" if any(report.schema_errors.values()) else "PASS"
        history = report.memory_level or "UNKNOWN"
        results = ", ".join(
            f"{result.after.status} ({result.after.process.returncode})" if result.after.process else str(result.after.status)
            for result in report.checks
        ) or "No check"
        table.add_row(
            str(stage), Text(schema, style=_STYLES[schema]), Text(history, style=_STYLES.get(history, "")),
            Text(report.compatibility, style=_STYLES.get(report.compatibility, "")),
            Text(report.verdict, style=_STYLES.get(report.verdict, "")), results,
        )
        error = report.memory_error or report.execution_error or (report.reasoning and report.reasoning.error)
        if error:
            _status(f"Stage {stage} provider or execution health", "DEGRADED", f" ({error})")
        degraded |= report.verdict == Status.DEGRADED
    console.print(table)
    if degraded:
        raise typer.Exit(1)


@app.command()
def band() -> None:
    """Connect the GhostSpec agent to Band rooms."""
    from .band_agent import BandUnavailable, run_band

    _heading("Band room agent")
    try:
        asyncio.run(run_band())
    except BandUnavailable as error:
        _status("Band", "DEGRADED", f" ({error})")
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        console.print("GhostSpec stopped.")


@app.command()
def reset_migration(
    confirm: Annotated[str, typer.Option(help="Explicitly type MIG-92 to delete that synthetic document.")],
) -> None:
    """Delete only the synthetic MIG-92 confirmation from the mature bank."""
    if confirm != MIGRATION.event_id:
        raise typer.BadParameter("Type MIG-92 to confirm deletion.", param_hint="--confirm")

    async def remove() -> bool:
        async with connect_memory_async() as client:
            return await reset_migration_document(client)

    try:
        deleted = asyncio.run(remove())
    except MemoryUnavailable as error:
        _status("Migration reset", "DEGRADED", f" ({error})")
        raise typer.Exit(1) from None
    console.print(Text(f"MIG-92 {'deleted from' if deleted else 'absent from'} ghostspec-mature.", style="cyan"))
