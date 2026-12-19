> Superseded for Week 2 Final by README.md (generic harness). Kept as the Halden handoff record.

# Halden second acceptance handoff

**Second acceptance is active** for product `product-8a8fdc9133f84e19`. Durable retries are active. One unused graded attempt remains. Leave Relay running. Do not start another listener, restart Relay, make World calls or use the remaining attempt.

Commit `719d052` passed 196 tests, Ruff and all 9 official Factory contract checks. The acceptance outcome is still pending.

## Second run findings

- Confirmed failure at `traffic.py:386` with `ValueError("Missing shipping line")`.
- World MCP raised `ReadTimeout` during `helpdesk_get_ticket`. Observed latency reached 42 seconds. The relationship between the timeout and the shipping failure is unknown.

## Next steps

1. Wait for the active run to finish. Record its final status, the failing case identifiers and whether durable retries recovered each error. Use existing local logs and records in `data/attempts/second/`. Preserve that directory and the private worktree `.env`. Never copy previous World credentials.
2. After the run, locate the relevant source and tests from the repository root with `git ls-files '*traffic.py' '*relay.py'` and `git grep -nE 'Missing shipping line|helpdesk_get_ticket|ReadTimeout|relay\.timing' -- src tests`. Match the traceback path and revision before interpreting line 386.
3. Read the guard at `traffic.py:386` and trace where the shipping line should originate. Compare the failing order with a successful case using saved evidence. Check whether the line was absent at the source, dropped during mapping or unavailable when read. Reproduce offline with a sanitized fixture before proposing a fix.
4. Trace `helpdesk_get_ticket` through the World MCP client and durable retry code. Correlate timestamps and case IDs with Relay timing logs. Separate World read time from queue, handler and reply transport time. Compare the observed 42 seconds with configured read timeouts and deadlines. Verify retry counts, backoff, final state and any duplicate effects. Test delayed responses offline with a mock transport.
5. For any proposed fix, add regression coverage and run the offline checks below with Python 3.12 and uv. Review the final acceptance evidence and test results before requesting explicit authorization for another graded attempt.

```sh
cd "/Users/mariya/Documents/TRP2/Week 2/halden-reliability"
git status --short
uv sync --locked
uv run pytest -q
uv run ruff check src tests
```

## Earlier Relay history

- f99e6d2 and fba9d42 used one session sequentially, replying before polling again. The operator reported nine passing checks on the earlier implementation.
- a9f0d7a added isolated attempts and retries. b239656 fixed change validation and mapped lines. 74f76aa isolated contract submissions and passed 194 tests.
- At 74f76aa polling and concurrent replies shared a session. Operator evidence includes order_status expired in 12.86 s, deliver accepted in 14.72 s and 6.65 s, synthetic submissions recognized and official HTTP 504. Those are total times.
- The latency fix gives one inbox consumer and all durable replies separate persistent MCP sessions. relay.timing records queue, handler, outbox, reply transport and elapsed milliseconds, without payloads. Safety checks, retries, concurrency limits and deadlines are unchanged.
- Offline installed SDK with HTTP mock transport, 250 ms poll and actual order_status dispatch against a temporary DB. Shared concurrent endpoint measured 2.11 ms handler and 2.75 ms reply. Per-session serialization measured 1.88 ms and 252.45 ms shared, 3.37 ms and 2.81 ms split. These are single local samples. Live serialization, cross-session reply acceptance and the 504 cause remain unverified.
- Local verification of 584617a passed all 196 tests in 12.16 s, including two new Relay regressions. Ruff passed for src and tests.
