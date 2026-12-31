# Application integrations

Add either section or both to `~/.cara/cara.yml`. Restart Cara after changes. Keep credentials in the environment. If you use a local `.env`, start Cara with `uv run --env-file .env python -m cara`.

```yaml
integrations:
  huerise:
    url: http://127.0.0.1:8000
    api_key_env: HUERISE_API_KEY
  spotify:
    history:
      enabled: true
      interval_seconds: 300
```

## Huerise

Start [Huerise](https://github.com/mathisarends/huerise) separately with its Hue Bridge configured. Set `HUERISE_API_KEY` to the server's key. Use the base URL of a trusted server. Use HTTPS for a remote server. Cara adds `/api/v1/mcp/` for tools and `/api/v1/alarm-runs` for monitoring.

Ask Cara to list your sunrise alarms, change the wake time or skip tomorrow. Huerise schedules the fade and keeps running when Cara stops. Existing Cara alarms and routines stay in place. If you used the legacy `sunrise` bundle, review the old routines and disable duplicates and the bundle when moving to Huerise. Cara does not migrate schedules automatically.

Every minute Cara reads the latest 200 runs. She receives a notice once in a regular conversation for each failed or missed run from the last 24 hours. An outage alone says nothing about a particular alarm. Older failures remain searchable if they were imported.

## Spotify

Include `--extra spotify` with your usual `uv sync` extras. Authorize the Spotify user with `user-read-recently-played`. The worker uses Spotifyify's default cached grant for your `SPOTIFY_CLIENT_ID`, or user tokens in the environment.

For automatic renewal supply `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and a user `SPOTIFY_REFRESH_TOKEN`. For a short test, set `SPOTIFY_ACCESS_TOKEN`, `SPOTIFY_TOKEN_SCOPES` and the expiry in Unix seconds as `SPOTIFY_TOKEN_EXPIRES_AT`. Cara never opens a login window.

Ask what you listened to this morning. Sync starts with recent plays available from Spotify. It cannot reconstruct plays outside the API's history window. Each subsequent sync resumes after the newest imported timestamp. Tracks do not trigger conversation notices.

## Status and storage

Ask Cara to check her integrations. The agent can use `integration_status` and `list_integration_events`. Workers retry independently with increasing delays up to five minutes. Unavailable tools are tried again in the next session. Fix configuration errors and restart Cara.

Cara keeps the history and worker cursors in `~/.cara/timeline.sqlite3`. Removing a section stops its workers and hides its history from the integration tools. The database remains on disk without automatic expiry. To clear all integration history and cursors, stop Cara and remove that database. On restart, enabled sources may import recent items again.

## Adding an integration

Put the provider in `integrations/<name>/`. Register its factory under `[project.entry-points."cara.integrations"]` in [pyproject.toml](../pyproject.toml) and run `uv sync` with the required extras. Only install trusted providers. Their Python code runs in Cara's process.

The factory receives the provider's YAML value. Validate it in the provider, for example with Pydantic's `@validate_call` and a settings model. Return an [Integration](../cara/integrations/integration.py) with the entry point name, optional workers and optional Harnessed plugins. Keep network calls out of the factory.

- A [worker](../cara/integrations/worker.py) runs for the host's lifetime. Let cancellation propagate and release resources on exit. Raise on failure so the supervisor can retry.
- Use [EventWriter](../cara/integrations/events.py) to append JSON data with an offset-aware timestamp and a stable event ID unique within the integration. A successful append marks the worker healthy, even for an empty batch. Supply a cursor to advance the worker's checkpoint in the same transaction. Omitting it preserves the previous checkpoint.
- Session plugins can expose tools or skills. MCP is optional. Cara decides which events merit a conversation notice.

See [Huerise](../integrations/huerise/integration.py) for a provider with both capabilities and [Spotify](../integrations/spotify/integration.py) for a worker alone.
