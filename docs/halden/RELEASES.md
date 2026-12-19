# Release history

The harness started at 2b46889. Order halden-order-1 belongs to run 01a27aad-bb07-745f-8054-e933537fb918 and product product-87120507059843b8. The original checkpoint was schema_inspection.

[Issue 1](https://github.com/MariyaEA/trp2-product-87120507059843b8/issues/1) covers financial execution and recovery. [Issue 2](https://github.com/MariyaEA/trp2-product-87120507059843b8/issues/2) covers Relay and versioned delivery.

The candidate 2.0.0 policy has no received change order or published change release. Publication requires the actual order and updated page to match the expected change.

## 1.0.0

[Published product commit 36d3c8057b9271f993232aee15c7c52040723b2a](https://github.com/MariyaEA/trp2-product-87120507059843b8/commit/36d3c8057b9271f993232aee15c7c52040723b2a) was verified against remote main. The build ledger recorded publication at 2026-12-15T18:21:13.007238Z and 12,220 ms in the pipeline. The SQLite effective timestamp is 2026-12-13T23:00:00Z on the simulated clock. Local order status is deploying / awaiting_world_notification. Acceptance has not been started.

The foreground Relay was restarted after publication. Its database heartbeat matched the published commit and showed background processing enabled. A previous detached launch and a session job did not persist. The session job was removed. Keep the foreground terminal running. The harness preflight script was subsequently corrected for the frozen-phase credential restriction. The released application source digest is unchanged.

## Second attempt candidate

Prepared separately from 6344dc2 on halden-reliability. No new deployment, public release, World mutation, Relay restart or acceptance run was performed during preparation. The second attempt needs a fresh submitted order and preflight in its own workspace.
