# Halden Trail returns desk – second attempt candidate

Python 3.12, uv, Sim Hours Factory v1 and Relay. This branch is for an independent attempt. It does not create a run. Never run two listeners for the same Relay registration.

## Verify locally

```sh
uv sync --locked
uv run pytest -q
uv run ruff check src tests
```

Tests use temporary data, mocked external calls and in-memory MCP sessions. No live acceptance traffic is needed.

## After the previous acceptance ends

Stop the previous listener first. Start from the new harness worktree. Use a private environment or its own ignored .env containing SIMHOURS_REGISTRATION_SECRET, SIMHOURS_RELAY_URL, SIMHOURS_RELAY_KEY, GEMINI_API_KEY and HARNESS_REPO_URL. Configure GitHub CLI and Git push access for MariyaEA. Do not copy the old database, World credentials or discovery data. World credentials come exclusively from the newly delivered order.

First startup only, from the repository root in a dedicated terminal:

```sh
umask 077
export HALDEN_ATTEMPT=second
export ENABLE_ORDER_PROCESSING=true
export HALDEN_CREATE_REPO=1
gh auth status >/dev/null 2>&1 && test ! -e "data/attempts/$HALDEN_ATTEMPT" && uv run python -m verified_delivery_harness.relay
```

HALDEN_CREATE_REPO=1 opts into public product repository and issue creation when the new build reaches publication. The listener must be running when Sim Hours sends the new order. The first real Halden order binds this attempt. The background worker fetches the schemas, checks the base returns page against the reviewed policy fingerprint, interviews the four representatives, tests the copied product, publishes and selects the release. It stops before acceptance. A changed base policy requires review. The build collects fresh stakeholder answers but cannot reconcile conflicting answers automatically.

In another terminal in the same worktree, after order submission:

```sh
export HALDEN_ATTEMPT=second
uv run python scripts/monitor_halden.py
uv run python scripts/start_halden_acceptance.py
```

Before acceptance, review discovery offline (no World calls): every question and reply, unanswered questions, the derived decision settings with their source, and what the Relay will load:

```sh
uv run python scripts/show_discovery.py
```

Only after checking the new order, run, release and successful preflight, explicitly start the timed shift:

```sh
uv run python scripts/start_halden_acceptance.py --confirm
```

For an interrupted listener, use the same attempt name and environment, omit the first-start directory check and run `uv run python -m verified_delivery_harness.relay` once. For a failed initial build in the frozen phase, inspect the error first. Use `uv run python scripts/build_halden.py` only after correcting it. Never delete local evidence to force a retry.

## Monitoring

The read-only monitor reports Relay heartbeat, active version, pending approvals, inbox completion, exhausted retries and recent attempt traces. A deferred Factory reply is immutable. Check inbox.done and the effect journal before drawing conclusions about eventual processing. In-flight timings overlap, so do not sum nested durations. Local state under data/attempts/<name>/ contains secrets and customer data. Keep it private.
