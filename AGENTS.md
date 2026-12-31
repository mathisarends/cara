# Agent Instructions

- Write model and skill instructions in English. Dialogue examples may use the user's language.
- Re-export only the public API from a package `__init__.py`.
- Prefer concrete types, typed protocols or explicit branches over `getattr` probing, unless the code supports several external shapes.
- Use dataclasses for data containers, regular classes for behavior or validation.
- Name injected dependencies and stored collaborators by role: `registration_service`, not `service`, `client` or `config`.
- Complete API renames everywhere. Add aliases or shims only on request.

## Smelt

- After editing, run `uv run smelt check --changed`. Fix findings, do not suppress them.
- Use domain facades. Select integrations in `cara.composition`.
- Before adding integration libraries, read [Optional integrations](docs/development.md#optional-integrations).

## Tests

Test only regressions, domain rules, edge cases and public contracts. Avoid excessive mocking and tests of implementation details, data containers or type guarantees.

Run the smallest relevant suite.
