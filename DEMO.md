# GhostSpec in 60 seconds

## Before recording

Install with `pip install -e .`, configure Hindsight and Groq, and run `ghostspec seed`. Open a terminal at the repository root. For the live Band segment, start `ghostspec band` separately, open the configured room, and sign in as the authorized user. Start with `MIG-92` absent. For a repeat demo, the explicit reset is `ghostspec reset-migration --confirm MIG-92`.

| Time | Show | Say |
| --- | --- | --- |
| 0–10 s | `ghostspec diff` | “This timestamp changes from literal Z to plus-zero-zero. Both responses pass the same schema.” |
| 10–27 s | `ghostspec demo` | “Cold memory has no history, so the result is UNKNOWN. Warm memory recalls an unconfirmed complaint, so it warns. Mature memory recalls INC-1042, which confirms the legacy Android requirement.” |
| 27–42 s | `ghostspec check --stage 20` | “Here’s the real pytest run. The old response passes with exit zero. The changed response fails with exit one. You can rerun the generated test.” |
| 42–60 s | In Band, send `@GhostSpec confirm MIG-92`, then `@GhostSpec check` | “The authorized confirmation records v2.4’s retirement. GhostSpec keeps the original incident and tests active v3.2. A pass now comes from running its offset-compatible parser.” |

If live Band is unavailable, show `python scripts/smoke.py band` and identify it as local adapter verification with mocked providers and real pytest execution.
