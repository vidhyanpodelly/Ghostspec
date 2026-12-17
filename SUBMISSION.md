# GhostSpec hackathon submission

## Project description · 50 words

GhostSpec turns historical production incidents into executable API compatibility regression tests. It compares schema-valid responses, recalls version-specific evidence from Hindsight, and uses Groq to propose checks. Trusted pytest templates reproduce failures. An authorized Band room confirmation records a migration so retired clients stop constraining changes while active clients remain tested.

## Hindsight integration · 100 words

GhostSpec seeds three Hindsight Cloud banks with zero, four, and nineteen synthetic RiverPay history events. Stable document IDs let repeated seeding replace records. During a check, Hindsight recalls timestamp incidents, fixes, and consumer context. GhostSpec validates evidence against fixture records selected by recalled document IDs. An unconfirmed complaint produces WARN. Confirmed incident INC-1042 enables an executable rule for AtlasPay Android v2.4. A separate targeted recall retrieves MIG-92 after authorized confirmation. Deterministic reconciliation preserves the incident, removes the retired version from applicable checks, and tests active v3.2 against both responses. Recall errors are visible in provider health and evidence stays grounded.

## Band integration · 50 words

GhostSpec joins Band rooms through a custom Python SDK adapter. A check mention returns the mature bank verdict, evidence IDs, consumer version, and pytest result. A configured Band user and room can confirm MIG-92, recording the synthetic retirement and enabling the modern parser check. Local tests cover routing and authorization.

## Technical innovation

- Hindsight document IDs connect retrieved memories to version-specific, structured evidence.
- Groq proposals are checked against confirmed, applicable evidence. Trusted pytest templates run the checks and produce independently observable exit codes.
- Migration reconciliation preserves the historical incident and updates which client versions are evaluated. Provider health and compatibility remain separately visible.

## Draft LinkedIn post

Both API responses passed the schema. A legacy Android client still broke.

We built **GhostSpec** at the hackathon to turn incidents like that into executable compatibility tests. In our synthetic RiverPay demo, Hindsight recalls a timestamp incident, Groq proposes an evidence-backed check, and pytest reproduces the parsing failure. A controlled Band room confirmation lets us record a client retirement and test the version still in use.

What compatibility rule is still hiding in one of your incident reports?

## Article outline

1. **The timestamp change** · Walk through the two schema-valid UTC representations and the legacy parser.
2. **Cold, warm, and mature memory** · Show the evidence behind each decision and why the unconfirmed report earns a warning.
3. **From retrieval to pytest** · Explain source document IDs, proposal validation, and the observed before and after exit codes.
4. **When clients retire** · Show how an authorized Band confirmation changes the active check while preserving the incident.
5. **Try the demo** · Document setup, fallback behavior, and the scope of the synthetic dataset.

## Individual video talking points

Choose the segment that reflects your actual contribution.

- **CLI and tests** · Show the diff, explain why both schemas pass, and show the two pytest exit codes.
- **Memory** · Explain the three banks, contrast `RP-102` with `INC-1042`, and show how a recalled document is validated.
- **Reasoning** · Explain exactly what Groq can propose, which proposals get rejected, and what runs during a provider outage.
- **Band and migration** · Explain sender and room authorization, show the updated v3.2 check, and identify whether footage shows live Band or the local adapter smoke.
