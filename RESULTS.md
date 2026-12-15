# Verification record

The original suite passed 106 tests in 0.71 seconds. The expanded local suite passed 147 tests in 5.64 seconds with the project interpreter. Ruff reported no issues in src and tests. The tests use synthetic tickets, fake service envelopes, mock model outputs and temporary databases. Git traceability uses a real temporary commit with simulated network access.

Read-only Sim Hours queries confirmed the order phase and a frozen clock at 23:00. Before deployment the selected product had no deliveries or approvals. The operator reported nine earlier Factory checks passing. This session did not run official checks.

The coding harness was Codex. Exact coding model usage, token totals and cost are unavailable. Gemini is configured for structured extraction. No ticket was sent to Gemini during local verification. Future successful interpretations can store returned usage metadata in measurements. Costs are unavailable. Delivery responses, pending work, effects, approval plans and Relay receipts stay in the private database. The monitor summarizes counts without disclosing request bodies.

The final `uv run pytest -q` run passed 147 tests in 5.63 seconds. `uv run ruff check src tests` passed. The copied product ran 22 policy tests in 0.01 seconds and 121 additional tests in 2.62 seconds before publication. Four repository-manager tests are omitted from the nested verification to avoid recursive copying. See VERIFICATION.txt in the release. The main SHA was independently checked with git ls-remote.

An initial unconfirmed preflight encountered a World timeout. A follow-up comparison showed that the app could enumerate tools but its policy_read returned an MCP phase error. The Factory policy_read succeeded. The harness operator script now checks the app tool catalog and reads the policy with the Factory credential during the frozen phase. The product snapshot predates this operator-only fix. Run the acceptance command from the harness workspace. Live app service execution remains unverified.

The corrected unconfirmed preflight passed on 2026-12-15 around 18:32 UTC for halden-order-1 and the published SHA. A separate local check validated the serialized order_status.release against the discovered Factory Release definition. The listener heartbeat was six seconds old and matched both application source and release SHA. The read-only monitor reported no deliveries, approvals or unfinished inbox entries. No acceptance call was made. The selected credentials expire at 19:08:55 UTC, and preflight requires over 25 minutes remaining.

## Second attempt preparation

The first-attempt records above are historical. The new worktree baseline passed 147 tests. Local reproductions showed the installed MCP ClientSession wrapping a synthetic application TypeError in ExceptionGroup, and the old shared WorldClient.batch losing its outer binding under overlapping tasks. Neither finding identifies a live root cause. No evidence demonstrated a cross-task cancellation-scope violation on the original per-ticket path. The first attempt did not retain nested traceback evidence.

The expanded suite passed 168 tests in 6.63 seconds and Ruff passed. Regression tests use in-memory MCP streams, mocked World and Gemini responses, local SQLite, a mocked publication and change notification, and temporary local Git commits. No new live World or acceptance results are claimed.

Final rerun passed 168 tests in 6.61 seconds. Ruff passed for src, tests and the build, monitoring and acceptance scripts. The copied application matched the source digest and passed 22 policy tests plus 142 other tests in 0.01 and 3.16 seconds respectively. Four recursive repository-copy checks were excluded in the nested run.
