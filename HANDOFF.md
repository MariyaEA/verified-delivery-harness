# Halden Relay latency handoff

Work only in halden-reliability. The candidate is local. No Relay restart, graded run, World call or deployment was performed for this investigation. Do not run a second listener.

## History and evidence

- f99e6d2 and fba9d42 used one session sequentially, replying before polling again. The operator reported nine passing checks on the earlier implementation.
- a9f0d7a added isolated attempts and retries. b239656 fixed change validation and mapped lines. 74f76aa isolated contract submissions and passed 194 tests.
- At 74f76aa polling and concurrent replies shared a session. Operator evidence includes order_status expired in 12.86 s, deliver accepted in 14.72 s and 6.65 s, synthetic submissions recognized and official HTTP 504. Those are total times.
- The latency fix gives one inbox consumer and all durable replies separate persistent MCP sessions. relay.timing records queue, handler, outbox, reply transport and elapsed milliseconds, without payloads. Safety checks, retries, concurrency limits and deadlines are unchanged.
- Offline installed SDK with HTTP mock transport, 250 ms poll and actual order_status dispatch against a temporary DB. Shared concurrent endpoint measured 2.11 ms handler and 2.75 ms reply. Per-session serialization measured 1.88 ms and 252.45 ms shared, 3.37 ms and 2.81 ms split. These are single local samples. Live serialization, cross-session reply acceptance and the 504 cause remain unverified.

## Environment and next steps

Use Python 3.12 and uv. Keep the private worktree .env and data/attempts/second intact. Relay registration, Gemini and repository settings come from that environment. Never copy previous World credentials. Run offline checks first.

```sh
cd "/Users/mariya/Documents/TRP2/Week 2/halden-reliability"
git log -2 --oneline
git status --short
uv sync --locked
uv run pytest -q
uv run ruff check src tests
```

Only after explicit authorization to switch, stop the old foreground listener with Ctrl-C and confirm it exited. Resume the existing attempt in this worktree with its existing build settings.

```sh
umask 077
export HALDEN_ATTEMPT=second ENABLE_ORDER_PROCESSING=true HALDEN_CREATE_REPO=1
uv run python -m verified_delivery_harness.relay
```

Rerun only the official Factory contract check through its existing UI. Compare handler_ms with transport_ms and reply status. If replies remain slow, investigate server-wide contention and network latency before further changes. Do not start acceptance.

Local verification of 584617a passed all 196 tests in 12.16 s, including two new Relay regressions. Ruff passed for src and tests.
