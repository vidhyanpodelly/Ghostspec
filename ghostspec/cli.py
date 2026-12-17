from difflib import unified_diff
import json

from jsonschema import ValidationError
from rich.console import Console
from rich.syntax import Syntax
from rich.text import Text
import typer

from .contracts import validate_response
from .demo import expected_reproduction, load_demo, reproduce_demo


app = typer.Typer(
    help="Detect API compatibility regressions that pass schema validation.",
    add_completion=False,
)
console = Console()


@app.command()
def diff() -> None:
    """Compare the synthetic responses and validate each against the schema."""
    before, after, schema = load_demo()
    lines = unified_diff(
        json.dumps(before, indent=2).splitlines(),
        json.dumps(after, indent=2).splitlines(),
        fromfile="before.json",
        tofile="after.json",
        lineterm="",
    )
    console.print("Synthetic payment responses")
    console.print(Syntax("\n".join(lines), "diff"))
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
