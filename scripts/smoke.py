import argparse
from pathlib import Path
import subprocess
import sys
from time import sleep

from groq import Groq
import httpx

from ghostspec.demo import expected_reproduction, reproduce_demo
from ghostspec.engine import CheckReport, Status, run_check
from ghostspec.memory import EvidenceLevel, MemoryUnavailable, STAGE_BANKS, connect_memory, recall_evidence
from ghostspec.reasoning import ReasoningMode


def smoke_core() -> int:
    before, after = reproduce_demo()
    for name, result in (("before.json", before), ("after.json", after)):
        print(f"{name} pytest exit code {result.returncode}")
        for output in (result.stdout, result.stderr):
            if output.strip():
                print(output.rstrip())
    return 0 if expected_reproduction(before, after) else 1


def smoke_memory() -> int:
    expected = (
        (STAGE_BANKS[1], EvidenceLevel.UNKNOWN, None),
        (STAGE_BANKS[5], EvidenceLevel.WARN, "RP-102"),
        (STAGE_BANKS[20], EvidenceLevel.VERIFIED, "INC-1042"),
    )
    passed = True
    try:
        with connect_memory() as client:
            for bank_id, expected_level, expected_id in expected:
                for delay in (0, 2, 4, 8):
                    if delay:
                        sleep(delay)
                    level, events = recall_evidence(client, bank_id)
                    ids = {event.event_id for event in events}
                    correct = level == expected_level and (
                        expected_id in ids if expected_id else not ids
                    )
                    if correct:
                        break
                print(f"{bank_id}: {level} (expected {expected_level}), evidence {sorted(ids)}")
                passed &= correct
    except MemoryUnavailable as error:
        print(f"DEGRADED: {error}")
        return 1
    return 0 if passed else 1


def _summarize_check(report: CheckReport) -> None:
    mode = report.reasoning.mode if report.reasoning else "not run"
    exits = [
        (check.before.process.returncode if check.before.process else None,
         check.after.process.returncode if check.after.process else None)
        for check in report.checks
    ]
    schema = "FAIL" if any(report.schema_errors.values()) else "PASS"
    print(f"{report.bank_id}: schema {schema}, compatibility {report.compatibility}, "
          f"verdict {report.verdict}, mode {mode}, pytest exit codes {exits}")
    error = report.memory_error or report.execution_error or (report.reasoning and report.reasoning.error)
    if error:
        print(f"DEGRADED: {error}")


def _verified_regression(report: CheckReport) -> bool:
    return (
        report.memory_level == EvidenceLevel.VERIFIED
        and report.compatibility == Status.FAIL
        and any(
            "INC-1042" in check.proposal.evidence_ids
            and check.before.status == Status.PASS
            and check.after.status == Status.FAIL
            and check.after.path.is_file()
            for check in report.checks
        )
    )


def smoke_e2e() -> int:
    passed = True
    for stage, status in ((1, Status.UNKNOWN), (5, Status.WARN), (20, Status.FAIL)):
        report = run_check(STAGE_BANKS[stage])
        _summarize_check(report)
        correct = (
            not any(report.schema_errors.values())
            and report.verdict == status
            and report.reasoning is not None
            and report.reasoning.mode in (ReasoningMode.TOOL, ReasoningMode.JSON_SCHEMA)
            and (_verified_regression(report) if status == Status.FAIL else not report.checks)
        )
        passed &= correct
    return 0 if passed else 1


def smoke_fallback() -> int:
    def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "Simulated Groq outage"}})

    transport = httpx.MockTransport(unavailable)
    with Groq(api_key="unused", max_retries=0, timeout=15, http_client=httpx.Client(transport=transport)) as client:
        report = run_check(STAGE_BANKS[20], groq_client=client)
    _summarize_check(report)
    correct = (
        not any(report.schema_errors.values())
        and report.verdict == Status.FAIL
        and _verified_regression(report)
        and report.reasoning is not None
        and report.reasoning.mode == ReasoningMode.DETERMINISTIC
        and report.reasoning.error == "Groq request failed (HTTP 503)."
    )
    return 0 if correct else 1


def _local_pytest(*args: str) -> int:
    root = Path(__file__).resolve().parents[1]
    try:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *args],
            cwd=root, timeout=60, check=False,
        ).returncode
    except subprocess.TimeoutExpired:
        print("Local pytest smoke timed out.")
        return 1


def smoke_band() -> int:
    print("Local Band adapter smoke with SDK test tools and mocked providers.", flush=True)
    return _local_pytest("tests/test_band.py")


def smoke_custom() -> int:
    print("Local order API smoke with mocked providers and real regression subprocesses.", flush=True)
    return _local_pytest("tests/test_custom_inputs.py", "-k", "order_example")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify GhostSpec against synthetic fixtures.")
    modes = {
        "core": smoke_core, "memory": smoke_memory, "e2e": smoke_e2e,
        "fallback": smoke_fallback, "band": smoke_band, "custom": smoke_custom,
    }
    parser.add_argument("mode", nargs="?", choices=modes, help="Defaults to the local core, custom and Band checks.")
    args = parser.parse_args()
    if args.mode is None:
        return int(any((smoke_core(), smoke_custom(), smoke_band())))
    return modes[args.mode]()


if __name__ == "__main__":
    raise SystemExit(main())
