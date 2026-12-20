# Interview guide

Line references use **implementation `03e2653`** (`4f957a0`'s checks plus the interview-rule fix `2d001d1`). Verify the source and tests with `git diff 03e2653 HEAD -- src tests`. The resubmission also updates reports, evidence and the scripts that generate them. [Traceability](TRACEABILITY.md) distinguishes the graded revision `c7c1f67` from the Larkspur builder `229e39a`.

## 1. The pipeline in one pass

`GenericPipeline.process` (`src/verified_delivery_harness/generic/pipeline.py:213`) runs one order through these stages. Every stage writes a ledger row (`ledger.py`) with model, harness revision, times, tokens, cost or "unavailable", outcome and commit.

1. **Discovery.** `generic/discovery.py:674` asks the World's people. The budget is 60 questions; replies to topic questions are classified by `unclear` (`:319`), and replies to policy-confirmation questions by `classify_confirmation` (`:429`).
   - Show: [DECISION_TRACE.md](DECISION_TRACE.md), attempt three. 4 of 33 questions were answered during the World outage, so most decisions are marked defaults, with the questions that failed to settle them.
2. **Analysis.** `analysis.py:142` builds the baseline requirements and decisions from policy pages and replies; the model refines them; `interview_rules` (`:764`) and `uncarried_rules` (`:791`) require every clear rule a person stated to be some requirement's evidence, with at most two bounded analysis rounds (`pipeline.py:316`) before the build stops. `check_mapping` (`:1002`) then requires every requirement to have an executable example.
   - Show: `window_3`. Its source is policy page `changes`, read by `policy_read`. The trace lists the four questions that quoted that page and how each reply was read (in attempt three: one deflection, three unanswered). No interview exchange is credited to it.
3. **Planning.** The model writes rules, and `productkit/spec.py:307` `validate` checks them against the live tool catalog. `realism.py:91` `plan_findings` refuses unverified channels and event fields that live deliveries don't carry. Money may only come from trusted reads or decisions.
4. **Implementation.** This stage renders the mold into a repository that runs the generic engine; no model writes code here. Commits go out under the GitHub App bot, with trailers `Refs/Order/Run/Mold-Version/Harness` (`forge.py:257`, `builder.py:204`). `builder.py:233` `trace` checks every commit.
5. **Product tests**, in a subprocess, then **evaluation**: the examiner, then the mutants (`mutation.py:130`), then the advisory cross-check ([CHECKS.md](CHECKS.md)).
6. **Activation and release.** Only a fully verified build is activated. A change keeps the old release serving until the new one passes.

## 2. Each check: implementation, purpose, observed behavior, limitation

Read [CHECKS.md](CHECKS.md) for the full table. In short:

- **Isolation** (`pipeline.py:78`).
  - Purpose: a builder that saw the checks could game them.
  - Observed: each record's `isolation` section shows builder prompts and examined files scanned, no markers found, and the private folder at `0o700`. Planted leaks fail it (`tests/generic/test_final3_checks.py`).
  - Limitation: the examiner's code is public in this repository, and prompts are kept only in memory for the running order.
- **Repeated money checks** (`examiner.py:529-600`): repeat, redelivery under a new delivery id, simultaneous delivery, approved continuation, threshold variants, and money absence.
  - Observed: the rehearsal re-exams pass every kind. The Larkspur gate record had **0**, because its plan moved no money. The new `money_absent` checks pass 5/5 on that release.
  - Limitation: simultaneous delivery is tested in one process and relies on the World deduplicating the shared key.
- **Behavior and assertions** (`examiner.py:518`, `:355`): oracles frozen before planning, against a strict World.
  - Observed: re-examined with this revision, Larkspur 1.0.0 **fails** two behavior checks with `channel_unknown`, the exact live failure. Today's gate would have blocked it.
  - Limitation: requirements that analysis never extracted are invisible (CLAIMS L1).
- **Mutants** (`mutation.py:118`): eight planted defects plus `omit_change_effect` for change orders.
  - Observed: 3/3 applicable on Larkspur, 7/7 and 8/8 on the rehearsal.

## 3. Questions to expect, with the artifact that answers them

| Question | Answer and artifact |
| --- | --- |
| Where did `window_3 = 7` come from? | From policy page `changes` ("contact us within 7 days"). Nobody confirmed it in an interview. [DECISION_TRACE.md](DECISION_TRACE.md#larkspur-final-3) |
| Why did the submitted mold say `approvals`, when Tomas said `#office-orders`? | Attempt three never got Tomas's rule: its approval-channel questions were deflected or unanswered during the World outage, so the channel defaulted. Tomas said `#office-orders` in attempts 2b and 4, which never released. Attempt four recorded the channel but routed no approval there; `78ba415` added per-rule approver channels. Trace section "Stated in interviews but not carried by this mold". |
| Which commit was released, and by which harness? | `6e4b606` (built from `a54f62d`), harness `229e39a`, run `01a28f1d-…`, issues #1 and #8–#14. [TRACEABILITY.md](TRACEABILITY.md) reconciles each commit with its ledger rows. |
| Can a duplicate request pay twice? | Effect keys are derived from the rule and business subject, never from the request id (`productkit/engine.py:98`). The journal is checked before sending (`:600`). Proven by `redelivery` and `concurrent` and by the change-under-load test. Live: exactly once 100. |
| What did it cost? | $2.0782 reported across 42 calls, with 23 calls' costs unavailable rather than zero. Attempt three cost $0.5630 for 7 calls. [COSTS.md](COSTS.md) |
| Why 0/42 outcomes? | The release handed every case to a person. Hand-offs posted to a defaulted channel (51 `channel_unknown`). Rules read event fields live tickets don't carry (29 `missing_data:handoff`). Interview-only rules were never requirements. RESULTS.md, CLAIMS L1. |
| What's proven live versus offline? | Live: the build, the gates, publishing, acceptance, traffic and exactly once. Offline only: every fix after attempt three, change activation, and the new checks. CLAIMS.md "Kind" column. |

## 4. Reproduce

```sh
uv sync --locked
uv run pytest -q                                           # 815 passed at 03e2653
uv run python scripts/decision_trace.py                    # rebuilds docs/DECISION_TRACE.md from committed records
uv run python scripts/traceability.py                      # rebuilds docs/TRACEABILITY.md from saved GitHub records
uv run python scripts/cost_report.py                       # rebuilds docs/COSTS.md and ledger/summary.json
uv run pytest -q tests/generic/test_final3_checks.py       # new checks and their planted failures
```

`scripts/reexamine_release.py RELEASE_DIR OUT.json` re-examines a release folder offline. The Larkspur release folder is private attempt data and is not committed; its result is committed as `verification/larkspur/larkspur-final-3/reexamination-1.0.0.json`.
