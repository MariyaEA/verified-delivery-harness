# Final 3 evidence audit

*This audit was written for the graded revision `c7c1f67`. The resubmission answers its open points with generated records: [DECISION_TRACE.md](DECISION_TRACE.md), [TRACEABILITY.md](TRACEABILITY.md), [CHECKS.md](CHECKS.md), [COSTS.md](COSTS.md) (per-delivery and per-change accounting, routing compared on one order) and [INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md). Where a statement below conflicts with those, they are current.*

The last accepted Larkspur build came from attempt three. [Attempt four](../verification/larkspur/larkspur-final-4/) stopped after two failed analysis gates and three failed product suites. Its four recovery records show failed-to-queued transitions under operator authorization. Neither a replacement release nor a new grade appears in the export. The earlier 2b and 3 requeues are also interventions. Only the repair within a build was automatic.

## Discovery and molds

[Halden interviews](../conversations/01a27aad-bb07-745f-8054-e933537fb918-discovery.json) contain 13 entries. The [published policy](https://github.com/MariyaEA/trp2-product-87120507059843b8/blob/36d3c8057b9271f993232aee15c7c52040723b2a/src/verified_delivery_harness/mold.py) expresses defaults in Python without a decision-by-decision rationale trail.

[Larkspur interviews](../conversations/larkspur/) and summaries have different denominators. Attempt three has 33 question records, four answers and a counter of 60 including retries. Attempt four has 60 answers but its summary still says `complete=false`. The [released mold](../verification/larkspur/larkspur-final-3/mold-1.0.0.json) matches the [product JSON](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9/blob/6e4b606d7443d3bee9ffa0e2c416cff6716494c9/product/mold.json). Seven of eight decisions are marked defaults with rationales. The remaining decision, `window_3`, cites the seven-day policy on `page:changes` but leaves its rationale empty.

## Build and traceability

Both [listed releases](../RELEASES.md) matched GitHub main at review. Halden names issues 1 and 2 and the run in its commit. [The ledger](../ledger/events.jsonl) matches the SHA. Its issues use a personal account, so authorship alone cannot establish automation. The five Larkspur product commits are dated December 19 UTC, after the Friday 06:00 UTC cutoff. Their SHAs appear in the [attempt-three ledger](../ledger/larkspur/larkspur-final-3-stages.jsonl). Follow the failed 7b780af tests to the repaired a54f62d build and then 6e4b606 publication. [Acceptance](../verification/larkspur/larkspur-final-3/release-and-acceptance.json) confirms sequence 112. The bot linked [issue 1](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9/issues/1) and issues 8–14 to the release.

## Checks and gate

The [examiner](../src/verified_delivery_harness/generic/examiner.py) loads committed code. The [pipeline](../src/verified_delivery_harness/generic/pipeline.py) limits failure feedback and blocks failed candidates. [Builder isolation and change tests](../tests/generic/test_e2e.py) exercise these boundaries. Checks are in the harness. No separate checks repository is required. Prompt isolation does not prevent a developer reading the checkout.

[Recorded coverage](../verification/larkspur/larkspur-final-3/verification-1.0.0.json) links the following rule groups to requirement assertions. Example IDs here come from the assertions by requirement. They do not establish which individual branch each example took.

| Product issues | Rules | Requirements | Assertions |
|---|---|---|---|
| 8 | risk_to_person | 1, 2, 3 | EX-1 through EX-5 |
| 9 | changes_to_team | 1, 2 | EX-1 through EX-3 |
| 10–12 | skip_in_time, skip_too_late, skip_to_team | 2 | EX-2, EX-3 |
| 13–14 | refund_in_window, refund_too_late | 3 | EX-4, EX-5 |

Each rule has 20 passing check associations. Counts overlap across 34 checks. The examiner groups worked examples by event. A passing trace does not prove channel validity or fixture realism. The gate caught unstable keys, resending journaled effects and treating transient errors as permanent. Five other mutants were inapplicable. Money repeats were zero for this non-paying plan. [Fernhollow](../evidence/rehearsal-fernhollow/fern-order-1-verification-1.0.0.json) records four money repeats and seven killed mutants offline.

## Deployment and traffic

Join [responses](../deliveries/larkspur-final-3-responses.jsonl) to [events](../deliveries/larkspur-final-3-events.jsonl) by request ID. All 85 unique responses match a timestamped status and version 1.0.0. The 89 events contain 84 decisions and five answer events. LK-5, LK-16, LR-34 and LR-35 have both. The rejection has only an answer. Timestamps describe the recorded event, which can occur after the initial response.

[Generic traffic](../src/verified_delivery_harness/generic/traffic.py) preserves the first answer on replay. During a pending change earlier events continue on the old version. Later events can receive a deferred answer while awaiting the [activation transaction](../src/verified_delivery_harness/deployment.py). A failed gate leaves the prior release active. [Fernhollow events](../evidence/rehearsal-fernhollow/deliveries-events.jsonl) demonstrate the switch offline. Larkspur served one version only.

## Routing and cost

[Stage sums, routing changes and denominators](../RESULTS.md#stage-accounting) separate refused requests, unpriced calls and recorded spend. Recovery and release markers lack durations. No live change denominator, per-request latency, complete invoice or controlled model comparison is available for Larkspur.

## Claims

[Client guidance and exceptions](../CLAIMS.md) distinguish acceptance from correctness. The score is reported separately from the acceptance response. The live failures outweigh the offline checks for a decision about unattended operation.

## Additional Halden history

GitHub also contains these release commits naming issues 1 and 2. Times are Git committer times in UTC on December 15–16, 2026. The submitted Halden ledger, discovery file and delivery exports cannot establish these runs' execution, acceptance or grading. No records were reconstructed from private state.

| Run | 1.0.0 | 2.0.0 |
|---|---|---|
| 01a28029-2945-726f-91d5-ae09d35cb339 | [16 18:47:32 · 27624d2](https://github.com/MariyaEA/trp2-product-e0e07865f28c4059/commit/27624d273b2b7a1317fe2b9c298a9ad11075fc39) | — |
| 01a27eb3-74c7-75c8-be54-b2a60e9bae60 | [16 12:01:20 · 5b62e33](https://github.com/MariyaEA/trp2-product-5b701c3335ae4309/commit/5b62e337d27db3d798dea36fa82ec54305357ee8) | [16 12:12:49 · bb20778](https://github.com/MariyaEA/trp2-product-5b701c3335ae4309/commit/bb207784a0e5c53ebfe47e3b8d43d83c113cedb6) |
| 01a27bb3-0fc3-7529-970c-04704cc81bae | [15 21:55:00 · 558e2b0](https://github.com/MariyaEA/trp2-product-7effd714bfd544e1/commit/558e2b045a67eb37bf03439ea2f0640214367d64) | [15 22:04:21 · 398686a](https://github.com/MariyaEA/trp2-product-7effd714bfd544e1/commit/398686a85bfe856a508e3025337f424fdcd8b07e) |
| 01a27b55-fcab-7481-8c87-43aec8651098 | [15 20:13:19 · 33ae25f](https://github.com/MariyaEA/trp2-product-8a8fdc9133f84e19/commit/33ae25f57aba048561e3fa74a2557c28a441fc3b) | [15 20:22:54 · 822d69d](https://github.com/MariyaEA/trp2-product-8a8fdc9133f84e19/commit/822d69df6d740ec43647a1183d00d945bbfb1c9f) |
