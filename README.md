# Halden Trail returns desk

Python 3.12 application for the Sim Hours Factory v1 Relay. Only the assigned World MCP test payment tools are used. The runtime is specific to the existing Halden order.

## Local verification

From the repository root, run the following commands.

```sh
uv sync --locked
uv run pytest -q
uv run ruff check src tests
```

The tests use temporary SQLite files and mocked services. They do not start acceptance.

## Operating the existing installation

Keep the original private workspace and SQLite database. A standalone clone can run the tests but needs the authorized order database and recorded discovery files to serve the assigned run. Configure SIMHOURS_REGISTRATION_SECRET, SIMHOURS_RELAY_URL, SIMHOURS_RELAY_KEY, GEMINI_API_KEY and HARNESS_REPO_URL in a private environment. DATABASE_PATH defaults to data/harness.sqlite3. GitHub CLI and Git push access are required for releases. Keep the machine awake and online.

For an unpublished initial build only, run `uv run python scripts/build_halden.py` from the original harness. It checks the existing order, reads World schemas and policy, verifies the copied application, publishes main and selects the release locally. Release versions are immutable.

Stop the previous foreground listener with Ctrl-C before starting one listener.

```sh
ENABLE_ORDER_PROCESSING=true uv run python -m verified_delivery_harness.relay
```

In a second terminal run the monitor and preflight. Wait at least one completed Relay poll.

```sh
uv run python scripts/monitor_halden.py
uv run python scripts/start_halden_acceptance.py
```

Only when ready to begin the timed shift, run `uv run python scripts/start_halden_acceptance.py --confirm`. This calls mark_build_complete with the Factory credential and stores the response privately under data/. Never commit runtime state, credentials, or World payloads. A fresh heartbeat confirms connectivity at the last poll. It cannot guarantee model availability, future latency or successful acceptance.
