# Agent Instructions

- Write model and skill instructions in English throughout the repository. Dialogue examples may use the user's language.
- Re-export only the intended public API from a package `__init__.py`.
- Prefer concrete types, typed protocols or explicit branches over duck-typed fallback logic such as `getattr` probing, unless the code genuinely supports several external shapes.
- Use dataclasses only for classes that are primarily data containers. Prefer regular classes when a class owns significant behavior or validation logic.
- Name injected dependencies and stored collaborators by their concrete role, such as `registration_service`, `room_connector` or `gateway_client`, not `service`, `client`, `registry` or `config`: `self._registration_service.register()` should read without looking up the attribute's type.
- When renaming an API, complete the rename throughout the codebase instead of leaving compatibility aliases or other transitional shims unless explicitly requested.

## Optional integrations

An integration that only some homes have, such as Hue or the camera, brings its libraries through an extra in `pyproject.toml`, listed in `cara.extras.Extra`.

- `cara.settings` must load without any extra. An extension's facade imports only what works without its extra eagerly; library-bound exports load on first access through the facade's `__getattr__`, or the library is imported where the plugin starts using it.
- The composition root decides: `installed(Extra.X)` for integrations that turn on by themselves, `require_extra(Extra.X, feature)` for ones `cara.yml` turns on. It imports a lazily exported class inside the function that builds it.
- A new extra needs an entry under `architecture.optional_imports.extras` and one under `architecture.importers` in `smelt.yml`, so Smelt keeps its library out of startup and inside the package that integrates it.

## Smelt

`smelt.yml` turns Cara's code conventions and extension boundaries into checks, so they are not repeated here. Use the `smelt` skill in `.agents/skills/smelt` for details.

- After editing, run `uv run smelt check --changed` and fix the findings rather than suppressing them. `uv run smelt verify` runs the same checks as CI, including Ruff.
- `.smelt/base.yml` and `.smelt/ruff.toml` are managed copies of the shared Smelt Policy. Put what Cara decides differently in `smelt.yml` or `pyproject.toml`.
- Extensions in `cara/extensions` never import each other. Move a concept that two extensions need into the shared core.
- A deliberate exception names the rule and a reason: `# smelt: ignore[<rule>] -- <reason>`.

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
