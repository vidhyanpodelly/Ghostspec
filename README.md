# GhostSpec — Your API remembers its mistakes.

Turn historical production incidents into executable API compatibility regression tests.

An API schema can accept two representations of the same value even when a deployed client accepts only one. In GhostSpec’s synthetic RiverPay demo, `created_at` changes from `2026-12-17T10:30:00Z` to `2026-12-17T10:30:00+00:00`. Both pass JSON Schema date-time validation. AtlasPay Android v2.4’s legacy parser rejects the numeric offset, a requirement captured in incident `INC-1042`.

## Install

GhostSpec requires **Python 3.12 or newer**. Python 3.12 is the tested version. From the repository root, create and activate a virtual environment:

```sh
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

On Windows PowerShell, activate with `.\.venv\Scripts\Activate.ps1`. Use the installed CLI from the repository root.

## One-minute demo

After setting up Hindsight and Groq below, seed the demo banks once, then run the demo:

```sh
ghostspec seed
ghostspec diff
ghostspec demo
ghostspec check --stage 20
```

The three stages use the same response fixtures. The mature check shows the cited incident and runs real pytest subprocesses. Before `MIG-92` is confirmed, the legacy test exits **0** for the original response and **1** for the changed response. `ghostspec check` exits 1 for a final `FAIL` or `DEGRADED` verdict. For a local demo without provider credentials, run `ghostspec diff` and `ghostspec reproduce`. See [the 60-second script](DEMO.md).

## Provider setup

Copy [`.env.example`](.env.example) to a local `.env` if you do not already have one. Fill in these settings locally:

| Setting | Value |
| --- | --- |
| `HINDSIGHT_API_URL` | `https://api.hindsight.ai` for Hindsight Cloud |
| `HINDSIGHT_API_KEY` | A Hindsight Cloud API key |
| `GROQ_API_KEY` | A Groq API key with access to `openai/gpt-oss-120b` |
| `BAND_AGENT_ID`, `BAND_API_KEY` | The registered GhostSpec agent ID and its agent API key |
| `BAND_AUTHORIZED_IDENTITY`, `BAND_AUTHORIZED_ROOM` | The exact Band user ID and room ID authorized to confirm the migration |

**Hindsight Cloud.** Create a Cloud API key and run `ghostspec seed`. It creates the following demo banks and retains synthetic events under stable document IDs. Reseeding replaces history records and preserves any `MIG-92` confirmation. GhostSpec uses recalled document IDs to select and validate structured evidence. [Hindsight Cloud API keys](https://docs.hindsight.ai/cloud/api-keys/)

| Stage | Hindsight bank | Seeded events | Compatibility before migration |
| --- | --- | ---: | --- |
| 1 · Cold | `ghostspec-cold` | 0 | **UNKNOWN** · No relevant evidence |
| 5 · Warm | `ghostspec-warm` | 4 | **WARN** · Unconfirmed complaint `RP-102` |
| 20 · Mature | `ghostspec-mature` | 19 | **FAIL** · Verified `INC-1042`, reproduced by pytest |

**Groq.** `openai/gpt-oss-120b` proposes evidence-backed checks through function calling. A malformed tool response can trigger one retry and a separate strict JSON Schema request. If Groq is unavailable or returns an invalid proposal, GhostSpec uses the verified constraints it actually recalled. Provider health stays visible alongside the test verdict. [Groq structured outputs](https://console.groq.com/docs/structured-outputs)

**Band Desktop.** Register an SDK agent named **GhostSpec** in Band, add it to a room, and open that room in Band Desktop. Set the four `BAND_*` values above, then run `ghostspec band`. Select the agent using the room’s mention picker and send `@GhostSpec check`. From the configured user and room, `@GhostSpec confirm MIG-92` records that v2.4 is retired and v3.2 is active. A subsequent check recalls that confirmation, preserves `INC-1042`, and tests the modern offset-compatible parser. [Band agent and room setup](https://docs.band.ai/quickstart)

## CLI

| Command | Purpose |
| --- | --- |
| `ghostspec diff` | Show the response diff and schema validation |
| `ghostspec reproduce` | Run the legacy parser against both fixtures locally |
| `ghostspec seed` | Populate the synthetic Hindsight banks |
| `ghostspec ingest --history PATH --bank NAME` | Add or replace incident records in a custom Hindsight bank |
| `ghostspec memory --stage 20` | Inspect recalled evidence |
| `ghostspec check --stage 20` | Run evidence-backed checks and retain pytest artifacts in `.ghostspec/` |
| `ghostspec demo` | Run stages 1, 5, and 20 in order |
| `ghostspec band` | Start the Band room adapter |
| `ghostspec reset-migration --confirm MIG-92` | Delete the verified synthetic migration document from the mature bank |
| `ghostspec --help` | Show all commands |

Both stage options accept `1`, `5`, or `20`.

## Custom API inputs

Supply `--before`, `--after`, `--schema`, `--history`, `--endpoint`, and `--bank` together on `ghostspec check`. Use a custom bank name and an endpoint that matches the history exactly. The RiverPay `check --stage`, `demo` and `band` commands use the bundled fixtures as before.

The [fictional orders API](examples/orders-api/) includes a schema that allows `order_reference` to be null. Run these commands in PowerShell after setting up [the providers](#provider-setup). Each evaluation uses a fresh bank, then both checks use that same bank in separate CLI processes.

```powershell
$bank = "orders-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
$checkArgs = @('check', '--bank', $bank, '--endpoint', 'GET /v1/orders/{order_id}',
  '--before', 'examples/orders-api/before.json', '--after', 'examples/orders-api/after.json',
  '--schema', 'examples/orders-api/schema.json', '--history', 'examples/orders-api/history.jsonl')
ghostspec ingest --bank $bank --history examples/orders-api/complaint.jsonl
ghostspec @checkArgs
ghostspec ingest --bank $bank --history examples/orders-api/history.jsonl
ghostspec @checkArgs
```

The first check warns about the unconfirmed complaint (`ORD-101`). The second recalls confirmed incident `ORD-102` for HarborDesk Fulfillment v1.8, runs a `NON_NULL` test, and produces a pytest failure for the changed response. Reingesting identical records preserves a single document per event ID. An event ID identifies that incident and should be kept distinct from unrelated incidents.

Each UTF-8 JSONL line is a history record with `event_id`, timezone-aware ISO 8601 `occurred_at`, `consumer`, `version`, `endpoint`, `component`, `field`, `event_type`, `description`, and `verification` (`confirmed` or `unconfirmed`). Set `constraint` for a confirmed assertion using `UTC_Z_SUFFIX`, `NON_NULL`, or `INTEGER_ONLY`. [Example history](examples/orders-api/history.jsonl)

`ingest` sends history records to Hindsight. A custom check sends the endpoint and changed field names for Hindsight recall, then matches recalled source records to the supplied history. When a verified constraint applies, changed values and validated recalled evidence go to Groq. Only matching, verified assertions can run through the local pytest templates. Unconfirmed evidence stays advisory.

## How it works

```mermaid
flowchart LR
    CLI["CLI or Band check"] --> Diff["Validate and diff fixture responses"]
    Diff --> Recall["Recall history from Hindsight"]
    Recall --> Reconcile["Validate evidence and reconcile retirement"]
    Reconcile --> Groq["Groq proposes checks"]
    Groq --> Checks["Validate proposals against recalled evidence"]
    Reconcile --> Checks
    Checks --> Pytest["Run trusted pytest templates"]
    Pytest --> Report["Report evidence, provider health, and verdict"]
    Band["Authorized Band confirmation"] --> Migration["Retain MIG-92 in Hindsight"]
    Migration --> Recall
```

Supported proposal rules are `UTC_Z_SUFFIX` (legacy literal-`Z` parsing), `NON_NULL` (non-null value), and `INTEGER_ONLY` (JSON integer). A verified migration can also activate the deterministic `OFFSET_COMPATIBLE` parser check.

## Dataset and current limits

RiverPay, Northstar Orders, the demo clients, and the bundled records are synthetic. Custom responses must be top-level JSON objects and use a self-contained JSON Schema object. Checks apply to top-level changed fields and the consumer versions in recalled evidence. Retirement reconciliation is limited to the RiverPay demo. Live memory needs reachable Hindsight. The Band adapter implements two mention commands and one predefined migration. Its local smoke tests use Band SDK test tools and mocked providers. Live Band delivery requires a configured agent and room.

## Contributing

Open an issue with the behavior you observed and reproduction steps, or send a focused pull request. Use synthetic fixtures and add a test for changed behavior. Run `python -m pytest` and `python scripts/smoke.py` for the local `core`, `custom`, and `band` checks. The `memory`, `e2e`, and `fallback` smoke modes use live Hindsight. The `e2e` mode also uses live Groq. The `e2e` and `fallback` checks expect the pre-migration baseline.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
