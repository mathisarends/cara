# Agent Instructions

- Write model and skill instructions in English throughout the repository. Dialogue examples may use the user's language.
- Package `__init__.py` files that re-export symbols from sibling modules must use explicit relative imports, for example `from .module import PublicName`.
- Prefer a one-dot relative import for modules within the current package. Use absolute imports for everything that would require two or more dots. Outside a package, import its public symbols from the package facade.
- Re-export only the intended public API from package `__init__.py` files. Define `__all__` only in package `__init__.py` files; never add it to regular modules. Mark module-private implementation details with a leading underscore.
- Do not give a symbol a leading underscore when it is imported by another module. Leading underscores are reserved for implementation details used only within their defining module.
- Do not add `from __future__ import annotations` defensively by default; the project targets Python 3.14, so only use it when a concrete compatibility reason requires it.
- Annotate asynchronous generator functions decorated with `@asynccontextmanager` as `AsyncGenerator[YieldType]`, not `AsyncIterator[YieldType]`. The decorated function must match `contextlib.asynccontextmanager`'s generator contract; using `AsyncIterator` there is deprecated by the type checker.
- Avoid defensive `getattr` probing for known APIs. Prefer concrete types, typed protocols, or explicit branches over duck-typed fallback logic unless the code genuinely supports multiple external shapes.
- Use dataclasses only for classes that are primarily data containers. Prefer regular classes when a class owns significant behavior or validation logic.
- Keep class attributes and instance variables private by default. Expose public attributes only when they are intentionally part of the public API.
- Name injected dependencies and stored collaborators by their concrete role, such as `registration_service`, `room_connector`, or `gateway_client`. Avoid generic or abbreviated names such as `service`, `client`, `registry`, or `config` when the specific role is known; call sites like `self._registration_service.register()` should remain understandable without looking up the attribute's type.
- Prefer private module-level helper functions for module-local or cross-module logic instead of static methods that do not need class state.
- Do not inline factory or constructor calls as arguments to another operation. Assign the created object to a descriptive local variable first, especially before passing it to a repository or service call.
- When renaming an API, complete the rename throughout the codebase instead of leaving compatibility aliases or other transitional shims unless explicitly requested.

## Optional integrations

An integration that only some homes have, such as Hue or the camera, brings its libraries through an extra in `pyproject.toml`, listed in `cara.extras.Extra`.

- `cara.settings` must load without any extra. An extension's facade imports only what works without its extra eagerly; library-bound exports load on first access through the facade's `__getattr__`, or the library is imported where the plugin starts using it.
- The composition root decides: `installed(Extra.X)` for integrations that turn on by themselves, `require_extra(Extra.X, feature)` for ones `cara.yml` turns on. It imports a lazily exported class inside the function that builds it.
- Smelt checks that startup stays free of extras. A new extra needs an entry under `architecture.optional_imports` with the startup modules that must load without it, and its library an entry under `architecture.importers` with the package that integrates it.

## Smelt

`smelt.yml` turns these conventions and the extension boundaries into checks. Use the `smelt` skill in `.agents/skills/smelt` for details.

- Before writing a new file, run `uv run smelt context <path> --guide` and follow the rules it lists.
- After editing, run `uv run smelt check --changed --fail-on warning --format concise` and fix the findings rather than suppressing them.
- Extensions in `cara/extensions` never import each other. Move a concept that two extensions need into the shared core.
- Code outside an extension imports it only through the extension's package `__init__.py`.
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
