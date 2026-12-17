# GhostSpec — Hackathon Engineering Rules

Deadline: 5 hours.

Build a minimal working open-source developer CLI.

Stack:
- Python 3.12
- Typer
- Rich
- Pydantic
- pytest
- Hindsight Python client
- Groq Python SDK
- Band Python SDK

Strict rules:
1. Implement only the requested milestone.
2. Do not introduce React, Next.js, FastAPI, Docker,
   databases, queues, LangChain or agent frameworks.
3. Prefer simple functions over abstraction layers.
4. No authentication or user management.
5. Never execute LLM-generated source code.
6. Use predefined regression-test templates.
7. Never fabricate memory retrieval or test results.
8. Never hardcode results based on demo stage.
9. Never expose API keys in logs or committed files.
10. Verify installed SDK signatures before using them.
11. Use bounded retries and explicit timeouts.
12. Maintain one shared compatibility-check function.
13. Do not rewrite working modules unnecessarily.
14. Run relevant tests after implementation.
15. Fix failures before reporting completion.
16. Keep explanations under 150 words.
17. Do not add optional features without instruction.
18. Keep synthetic data clearly labelled.
19. Do not commit or push unless explicitly instructed.
20. Prioritise working software over elaborate architecture.

For every milestone, report:
- Files changed
- Commands executed
- Tests passed or failed
- Remaining blockers