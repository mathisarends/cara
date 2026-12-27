# Agent Instructions

- Write model and skill instructions in English. Dialogue examples may use the user's language.
- Re-export only the intended public API from a package `__init__.py`.
- Prefer concrete types, typed protocols or explicit branches over duck-typed fallback logic such as `getattr` probing, unless the code genuinely supports several external shapes.
- Use dataclasses only for classes that are primarily data containers. Prefer regular classes when a class owns significant behavior or validation logic.
- Name injected dependencies and stored collaborators by their concrete role, such as `registration_service`, `room_connector` or `gateway_client`, not `service`, `client`, `registry` or `config`: `self._registration_service.register()` should read without looking up the attribute's type.
- When renaming an API, complete the rename throughout the codebase instead of leaving compatibility aliases or other shims unless explicitly requested.

## Smelt

`smelt.yml` turns Cara's code conventions and package boundaries into checks.

- After editing, run `uv run smelt check --changed` and fix the findings rather than suppressing them. CI runs the four checks in `.github/workflows/smelt.yml`.
- Use domain facades. Select integrations in `cara.composition`.
- Before adding an integration that needs its own library, read [Optional integrations](docs/development.md#optional-integrations).

## Tests

Do not automatically add unit tests for every change.

Add tests only when they protect meaningful behavior:
- regressions
- domain rules
- edge cases
- public contracts

Avoid:
- tests for implementation details
- excessive mocking
- tests for simple data containers
- duplicating type-system guarantees

Always run the smallest relevant existing test suite.
