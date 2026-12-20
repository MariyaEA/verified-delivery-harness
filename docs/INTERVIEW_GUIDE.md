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

## Study guide: the code, step by step

All paths are under `src/verified_delivery_harness/`, with line numbers at `03e2653`. Each part says what the code does, why, where to see it working, and what it doesn't do.

### A. Discovery: asking people, and deciding what an answer means
- **Question budget.** `generic/discovery.py:525` `QuestionBudget` counts every question sent, retries included, against the World's 60-question limit. The count is never reset. Attempt three used up the budget on failed retries during the World outage ([DECISION_TRACE.md](DECISION_TRACE.md#larkspur-final-3)).
- **Who to ask.** `GenericDiscovery` (`:548`) asks each person about the harness's topics (`Topic`, `:57`). It also asks about any area a person says they cover, found by the `AREAS` pattern ("I look after our office customers"). `ask` (`:674`) skips a question if it duplicates one already asked.
- **Reading a reply.** `unclear` (`:319`) gives the reason a reply can't be used: no reply, deflected, hedged, off topic, or a missing number or time. Such a reply gets a follow-up and is never used as evidence. The hedge pattern `HEDGE` (`:43`) now treats "ask for a photo" as an instruction rather than a hedge; before `2d001d1` it didn't (CLAIMS L1). `classify_confirmation` (`:429`) handles replies to "we read this: … is that right?". It checks the numbers in context, so restating the number isn't enough to confirm it.
- **What it doesn't do.** It can't make a person answer. A topic with no usable reply becomes a **marked default** ([RELEASE_TRACE.md](RELEASE_TRACE.md): attempt three had 7 marked defaults).

### B. Analysis: turning evidence into requirements and decisions
- **Evidence must be exact.** `generic/analysis.py:413` `evidence_index` maps each source (an interview, a policy page, the order text) to its full text. `grounded` (`:423`) accepts a quote only if it appears word for word in that text. `merge_model` (`:642`) rejects any model requirement, decision or example whose quote isn't exact. It also rejects a quote taken from an unclear reply.
- **Defaults are only replaced by safe answers.** `replace_default` (`:603`) lets a grounded answer replace a marked default only if the result is at least as safe. For example, a lower approval threshold may replace a higher one, but never the reverse.
- **Money must come from trusted sources.** `drop_untrusted_money` (`:570`) removes examples whose expected amounts can't be traced to a World read or a grounded figure. The customer's own text never counts. `drop_unrealistic` (`:549`) and `drop_undocumented_args` (`:1075`) remove examples that use event fields or tool arguments the live system wouldn't have.
- **Stated rules must become requirements** (new in `2d001d1`). `interview_rules` (`:764`) finds clear rule sentences: a rule word plus something the business's tools act on. It ignores remarks, worked examples, goals and comments about documents. `uncarried_rules` (`:791`) lists the ones that no requirement, and no enforced grounded decision, quotes. The pipeline (`generic/pipeline.py:316`) gives analysis at most 2 rounds to add them. If any are still missing, the build stops.
  - Evidence: [interview-rules.json](../verification/larkspur/interview-rules.json) (attempt four carried 1 of the 6 rules people stated).
  - Tests: `tests/generic/test_interview_rules.py`.
- **Coverage before generation.** `check_mapping` (`:1002`), `maps_to` (`:998`) and `uncovered_obligations` (`:1061`) require every material obligation of every requirement to have an executable example that both quotes the obligation and shows it in action. `schedule_pairs` (`:1047`) requires every scheduled rule to have an example where it must run and one where it must not. Missing coverage goes back to analysis (`pipeline.py`, the `coverage` step), never to planning.

### C. Planning: rules the engine can run
- **Shape.** The plan is a `Mold` (`productkit/spec.py:227`) made of `Rule` objects (`:125`): a trigger, reads, a condition, an amount, an approval threshold, a hand-off condition and steps.
- **Validation against the live catalog.** `validate` (`:307`) checks every tool and argument against the live tool catalog. It requires a monetary argument to be a validated whole-number amount expression (`monetary_fields`, `:273`) and parses every expression with the restricted language (`productkit/expr.py:213`). That language has no function calls except a fixed safe list such as `days_between` (`:43`, using the business's time zone) and `hours_between` (`:106`).
- **Realism.** `generic/realism.py:91` `plan_findings` refuses a plan that posts to a channel no person or page named (`verified_channels`, `:44`), or that reads event fields live deliveries don't carry. Attempt three's live failure (`channel_unknown`) is exactly what this now blocks.
- **When a plan is refused.** A refused plan gets one bounded repair. If that fails too, the harness falls back to its own conservative plan, which still has to pass every gate.

### D. Implementation and traceability
- **Repository and issues.** `generic/builder.py:114` `ProductBuilder` renders the mold, the runtime and the tests (`render`, `:151`), opens one issue per rule (`issues`, `:135`) and commits with trailers (`commit`, `:204`; trailer format in `generic/forge.py:254`).
- **Identity.** `GitHubForge` (`forge.py:135`) creates repositories (`ensure_repo`, `:200`) and issues (`:220`) with a GitHub App installation token. `generic/github_app.py:108` `token()` renews that token before it expires, and `bot_identity` (`:138`) confirms the token belongs to the App's bot before anything is published.
- **Checks on what gets published.** `trace` (`builder.py:233`) checks every commit's trailers. A secret scan runs before every push. See [TRACEABILITY.md](TRACEABILITY.md) and the build section of [RELEASE_TRACE.md](RELEASE_TRACE.md#build-routing-and-release-ledger-rows-for-the-released-build).

### E. Verification gate
- **Order of checks.** `generic/pipeline.py:537` `_verify_candidate` runs, in order:
  - the product tests (`generic/verify.py:137` `Runner`, in a subprocess);
  - the examiner (`generic/examiner.py:210`), against `ExaminerWorld` (`:54`), which refuses unknown channels and invalid arguments;
  - the planted defects (`generic/mutation.py:130`: approval bypass `:33`, amount inflation `:44`, people-only `:55`, unstable key `:80`, re-sending a journaled effect `:89`, transient treated as permanent `:94`, trusting model output `:99`, duplicate schedule `:107`);
  - isolation (`pipeline.py:78`);
  - the cross-check.
- **Any failure stops publication.** A failure raises `CandidateFailed` (`pipeline.py:57`), which allows one bounded automatic repair. A product is published only if everything passes.
- **What each check does.** See section 2 below and [CHECKS.md](CHECKS.md).

### F. Runtime: money, duplicates, failures and deadlines
- **Fast answer, durable work.** `generic/traffic.py:245` `deliver` records the request durably, then answers within the early-answer limit. Work still running gets "Queued for processing", and the final answer is saved for the same request id.
- **Exactly once.** `productkit/engine.py:98` `effect_key` is derived from the product, rule, business subject, step group, index and tool, never from the request id. `effect` (`:600`) records the intent (`SqliteStore.intent`, `:129`) before sending. A stored result is returned without sending again, and the same key with different content raises `conflicting_effect`.
- **Money and approvals.**
  - `decide` (`:455`) evaluates the amount only from the rule's validated expression and refuses anything that isn't a non-negative whole number (`invalid_amount`).
  - An amount above the threshold calls `request_approval` (`:542`) and waits. `approval_decided` (`:565`) runs the pinned plan once.
  - Rules that move no money but have an approval threshold also wait (since `78ba415`).
  - `MoneyHeldPort` (`generic/traffic.py:67`) blocks money moves while a change order is still pending.
- **Failures.** `classify` (`engine.py:65`) separates transient from permanent errors. `DurableJobs.run` (`jobs.py:69`) retries a transient failure with backoff of at most 30 s and 5 attempts (`attempts_limit`, `generic/traffic.py:116`). After a World outage it gives the attempt back rather than spending it. A permanent error defers the request for review with its reason (for example `channel_unknown`). It never retries forever, and one failing request doesn't block the others.
- **Restart recovery.** `jobs.py:44` `recover` releases expired leases, and the journal stops anything already sent from being sent again.

### G. Change and version attribution
- **Building a change.** A change order runs the same pipeline from the previous mold (`planning.py` `deterministic_change` and the model planner).
- **Activation.** `health` (`pipeline.py:689`) checks the digest, the live catalog and the probe. `ready_for_change` (`:701`) requires a recent traffic heartbeat.
- **Version attribution.** `served_version` (`generic/traffic.py:413`) records which version served each request. Earlier events keep their version, and events at or after the effective time are held until activation.
- **Evidence.** The rehearsal [traffic.json](../evidence/rehearsal-2d001d1-claude-code/traffic.json) shows 1.0.0 serving every request before activation and 1.1.0 after it, every request answered on its first processing attempt, and each duplicate pair producing one effect. **No live Larkspur change happened.**

### H. Routing and cost accounting
- **Stage routes.** `generic/models.py:770` `StageRouter` routes each stage along its chain (`chain`, `:800`), and `call` (`:829`) writes one ledger row per call.
- **Limits.**
  - `SpendGuard` (`:74`) reserves the worst-case cost before a call, `reserve` (`:136`), and settles the actual charge afterwards, `settle` (`:148`).
  - `admit` (`:914`) enforces the per-order limits on calls and tokens.
  - `ClaudeCodeProvider` (`:682`) refuses to run if an API key is set and is never used for live traffic (`runtime_route`, `:925`).
- **Unknown costs stay unknown.** A provider that reports no cost is recorded as `unavailable`, never as zero. [COSTS.md](COSTS.md) reconciles the totals.

### I. Limitations to state plainly
- No live Larkspur change.
- No live run of any fix made after attempt three.
- The 48-hour window against the cutoff table is now detected (`generic/conflicts.py`, `b75996e`): discovery asks once, and without a clear choice the build stops. It fires on attempt four's real evidence. Not run live, and only lead-time and weekday-table shapes are recognized.
- Photo-gated money: a paying rule must require the photo from data and never assume it (`realism.evidence_gate_findings`); an absent field means no money. The live ticket tool documents no response fields, so the field name is still unconfirmed live.
- Rehearsal rows now carry the real revision and a configuration fingerprint; the `2d001d1` rehearsal rows keep `@test` (history isn't rewritten).
- Repository receipts exist from `b75996e`. Earlier repositories are traced through GitHub's metadata, which doesn't name the creating account.
- The examiner's source code is readable in this repository. Isolation covers what the builder model is given and what it produces.

See CLAIMS.md "Open limitations".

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
uv run pytest -q                                           # 847 passed at b75996e
uv run python scripts/decision_trace.py                    # rebuilds docs/DECISION_TRACE.md from committed records
uv run python scripts/traceability.py                      # rebuilds docs/TRACEABILITY.md from saved GitHub records
uv run python scripts/cost_report.py                       # rebuilds docs/COSTS.md and ledger/summary.json
uv run pytest -q tests/generic/test_final3_checks.py       # new checks and their planted failures
```

`scripts/reexamine_release.py RELEASE_DIR OUT.json` re-examines a release folder offline. The Larkspur release folder is private attempt data and is not committed; its result is committed as `verification/larkspur/larkspur-final-3/reexamination-1.0.0.json`.
