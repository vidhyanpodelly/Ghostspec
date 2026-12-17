from difflib import unified_diff
import json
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
from .memory import STAGE_BANKS, HistoryEvent, MemoryUnavailable, connect_memory, recall_evidence, seed_banks


app = typer.Typer(
    help="Detect API compatibility regressions that pass schema validation.",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
console = Console()


def _print_diff(before: dict[str, Any], after: dict[str, Any]) -> None:
    lines = unified_diff(
        json.dumps(before, indent=2).splitlines(),
        json.dumps(after, indent=2).splitlines(),
        fromfile="before.json",
        tofile="after.json",
        lineterm="",
    )
    console.print("Synthetic payment responses")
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
            console.print(Text(f"{name} schema validation: FAIL ({error.message})", style="red"))
            valid = False
        else:
            console.print(Text(f"{name} schema validation: PASS", style="green"))
    if not valid:
        raise typer.Exit(1)


@app.command()
def reproduce() -> None:
    """Run the legacy timestamp regression against both synthetic responses."""
    console.print("Synthetic payment responses")
    try:
        before, after = reproduce_demo()
    except (RuntimeError, ValidationError) as error:
        console.print(Text(str(error), style="red"))
        raise typer.Exit(1) from error

    for name, result in (("before.json", before), ("after.json", after)):
        console.print(f"{name} pytest exit code {result.returncode}")
        for output in (result.stdout, result.stderr):
            if output.strip():
                console.print(Text(output.rstrip()))

    if not expected_reproduction(before, after):
        raise typer.Exit(1)


@app.command()
def seed() -> None:
    """Seed the three Hindsight banks with synthetic RiverPay history."""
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
    try:
        with connect_memory() as client:
            level, events = recall_evidence(client, bank_id)
    except MemoryUnavailable as error:
        console.print(Text(f"{bank_id}: DEGRADED ({error})", style="yellow"))
        raise typer.Exit(1) from None

    console.print(f"{bank_id}: {level}")
    _print_evidence(events)


def _bank_for_stage(stage: int) -> str:
    if stage not in STAGE_BANKS:
        raise typer.BadParameter("Choose 1, 5, or 20.", param_hint="--stage")
    return STAGE_BANKS[stage]


def _print_evidence(events: tuple[HistoryEvent, ...]) -> None:
    table = Table("Event ID", "Consumer", "Date (UTC)", "Verification", title="Synthetic RiverPay evidence")
    for event in events:
        table.add_row(
            event.event_id, f"{event.consumer} v{event.version}",
            event.occurred_at.date().isoformat(), event.verification,
        )
    console.print(table)


@app.command()
def check(stage: Annotated[int, typer.Option(help="Hindsight bank stage: 1, 5, or 20.")]) -> None:
    """Check a response change against recalled compatibility evidence."""
    report = run_check(_bank_for_stage(stage))
    _print_diff(report.before, report.after)
    for fixture, error in report.schema_errors.items():
        result = f"FAIL ({error})" if error else "PASS"
        console.print(Text(f"{fixture} schema validation: {result}"))

    console.print(f"Memory source: Hindsight / {report.bank_id}")
    if report.memory_error:
        console.print(Text(f"Hindsight health: DEGRADED ({report.memory_error})"))
    elif report.memory_level is not None:
        console.print("Hindsight health: OK")
        console.print(f"Historical evidence: {report.memory_level}")
        _print_evidence(report.evidence)
    else:
        console.print("Hindsight recall: not run")

    if report.reasoning is None:
        console.print("Groq reasoning: not run")
    else:
        console.print(f"Reasoning mode: {report.reasoning.mode}")
        if report.reasoning.error:
            console.print(Text(f"Groq health: DEGRADED ({report.reasoning.error})"))
        else:
            console.print("Groq health: OK")
        if not report.reasoning.checks:
            console.print("Reasoning summary: No applicable verified checks.")
        for proposal in report.reasoning.checks:
            console.print(Text(
                f"{proposal.field} | {proposal.consumer} v{proposal.version} | {proposal.constraint} "
                f"| {', '.join(proposal.evidence_ids)}"
            ))
            console.print(Text(f"Reasoning summary: {proposal.reason}"))

    if not report.checks:
        console.print("Pytest: no checks run")
    if report.execution_error:
        console.print(Text(report.execution_error))
    for result in report.checks:
        for test in (result.before, result.after):
            if test.path.is_file():
                console.print(Text(f"Generated regression test: {test.path}"))
            if test.process is None:
                console.print(Text(f"{test.fixture} pytest: {test.status} ({test.error})"))
                continue
            console.print(f"{test.fixture} pytest: {test.status} (exit {test.process.returncode})")
            for output in (test.process.stdout, test.process.stderr):
                if output.strip():
                    console.print(Text(output.rstrip()))

    console.print(f"Compatibility: {report.compatibility}")
    console.print(f"Final verdict: {report.verdict}")
    if report.verdict in (Status.FAIL, Status.DEGRADED):
        raise typer.Exit(1)
