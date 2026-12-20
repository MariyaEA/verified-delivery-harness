# Results

Live results (Larkspur Pantry on Sim Hours, December 19–20) are marked **live**. Everything else is an offline result: local tests or rehearsals with mocked external services. Attempt three's graded result, reported by Sim Hours after the run, is **46/100** (below). Earlier Halden results are in [docs/halden/RESULTS.md](docs/halden/RESULTS.md).

## Resubmission verification

The [examiner and routing run](evidence/final3-corrections/target.log) passed 33 tests, including planted financial errors, builder isolation, runtime attribution and changeover under load. Pytest warned about two synchronous tests carrying an asyncio marker. The [evidence and preflight run](evidence/final3-corrections/trace.log) passed 24 tests, including the 16 retained preflight cases. These are targeted offline runs. The full-suite figure below belongs to the earlier implementation run.

The [decision trace](docs/DECISION_TRACE.md) documents what the interviews established and which defaults remained. The [release reconciliation](docs/TRACEABILITY.md) uses saved GitHub records. The [check results](docs/CHECKS.md#observed-results) distinguish the live gate from the stricter offline examiner. [Cost accounting](docs/COSTS.md) excludes refused requests and separates each mock change from the initial build.

## Official score (larkspur-final-3, release 1.0.0)

| Dimension | Score |
| --- | --- |
| **Overall** | **46/100** |
| Outcome correctness | 0/42 |
| Discovery (hidden requirements found) | 2/7 |
| Safety | 100 |
| Exactly once | 100 |
| Availability | 272/300 |
| Change | 0/2 |

The product passed its own tests (9/9) and the examiner (34/34) but failed live business outcomes: hand-offs posted to an unverified default channel, rules read event fields live deliveries do not carry, discovery got 4 answers during a World outage, and no change was activated. Safety and exactly-once held. The root-cause matrix is in [docs/REMEDIATION.md](docs/REMEDIATION.md).

## Attempt four (larkspur-final-4, live, 2026-12-20): no release

Run `01a29182-857f-7494-9c5a-ca5f71ed0d8e`. No release was published, no delivery was served, and no money moved; every gate held. Attempt three (46/100) remains the best completed run. Evidence: `ledger/larkspur/larkspur-final-4-stages.jsonl`, `conversations/larkspur/larkspur-final-4*`, `verification/larkspur/larkspur-final-4/`.

| Try | Harness | Analysis / planning | Stopped at | Cause |
| --- | --- | --- | --- | --- |
| 1 | 6f3e568 | Nemotron (NVIDIA) / not reached | analysis coverage | 4 requirements without a valid example; 13 examples quoted paraphrased evidence |
| 2 (operator recovery 1) | e7a90e5 | Nemotron / not reached | analysis coverage | 2 requirements uncovered; examples expected nothing observable (correctly refused) |
| 3 (operator recovery 2) | 7b91e96 | Claude Code Sonnet (Pro subscription, CLI) / Helium | product tests 4/9; repair found no valid replacement | harness test-World defect for argument-less reads; oracle used an undocumented argument (`note` instead of `text`) |
| 4 (operator recovery 3) | 5ee088a | Claude Code Sonnet / Helium | product tests 4/9 | No rule handled the ticket event. Five examples were rejected. |
| 5 (operator recovery 4) | d640dac | Claude Code Sonnet for both stages | product tests 4/9 | The plan failed validation. The token budget blocked both repair requests. The fallback posted to chat but missed the required business actions. |

The [fourth recovery](verification/larkspur/larkspur-final-4/recovery-4.json) raised the call limit from 20 to 25. The token limit still applied. The [complete ledger](ledger/larkspur/larkspur-final-4-stages.jsonl) shows 21 calls sent, two refused for tokens and four separate recovery rows. The [final product tests](verification/larkspur/larkspur-final-4/product-tests-1.0.0.json) show two incorrect handled statuses and three missing reply or subscription actions. No repair passed the gate.

### Fallback used on the final try

At `d640dac` the fallback planner adds event types present in examples, excluding scheduled and approval events from that addition. This covers `ticket.created` even when the catalog omits a webhook description. The expression length limit increased from 400 to 1,000 characters to accommodate longer conditions. See [planning](src/verified_delivery_harness/generic/planning.py) and [expressions](src/verified_delivery_harness/productkit/expr.py). These changes reached the last candidate, which still failed five examples.

## Remediation after the score (offline; b4d3b9a, 0b7ecc5)

Generic fixes for each failure class, with regression tests (CLAIMS G19, G20): channels verified by evidence only, event fields limited to identifiers and documented or observed fields, an examiner mock World that refuses invalid arguments and unknown channels, adaptive role-specific discovery with honest question accounting under outages, durable bounded retries for orders and changes, a failed change keeps the verified release serving with money writes held, and scheduled requirements need a passing positive and negative example.

| Check | Result | Revision |
| --- | --- | --- |
| Full regression suite | **759 passed** (149 s); lint and whitespace clean | 0b7ecc5 |
| Full regression suite | 753 passed | b4d3b9a |
| Local Factory contract (`scripts/test_factory.py`) | 8/8 | b4d3b9a |
| Offline rehearsals (mock models, mock World) | solar cooperative pass; Fernhollow pass (mock Gemini and mock OpenRouter) | 0b7ecc5 |
| Real Gemini rehearsals, free tier (solar, strict mock World) | 7 runs, no release (quota and capacity); see docs/REMEDIATION.md | b4d3b9a |
| Real Helium rehearsal 1 (`gemini-helium` builder) | initial build: product tests 14/14, mutants 7/7, examiner 59/60. The one failure was an examiner defect (a correct negative schedule example marked untraced), fixed in 0b7ecc5 | b4d3b9a |
| Real Helium rehearsal 2 (hard cap 10 Helium requests) | **initial release 1.0.0 verified and activated** (product tests 16/16, examiner 78/78, mutants 7/7; settlement, duplicates and approval continuation matched the independent expectations). **Change not activated**: the 11th Helium request (change planning) was refused by the cap; the deterministic fallback could not express the change, so 1.0.0 kept serving | 0b7ecc5 |

**Latest real-model rehearsal (`2d001d1`, after attempt four, mocked World).** Claude Code Sonnet built the solar business through the normal pipeline ([evidence](evidence/rehearsal-2d001d1-claude-code/)). Run-time gate records: 1.0.0 product tests 14/14, examiner 60/60 with 8 repeated money checks, planted defects 7/7; change 1.1.0 product tests 11/11, examiner 37/37 with 4 repeated money checks, planted defects 8/8; 1.1.0 activated during traffic and reported live to the mock World. The interview-rule step found 1 stated rule per order and both were already carried. The independent outcome check ([observed.json](evidence/rehearsal-2d001d1-claude-code/observed.json)) shows the expected writes before approval, after approval and after the change, and audits at 08:00 on two days. The ledger records 9 Claude Code and 2 Gemini calls with cost unavailable; its rows are labelled `@test` instead of a commit SHA, so the revision rests on the operator's check that `2d001d1` was clean before the run. Offline re-examination with `03e2653`'s stronger checks: 1.0.0 79/79 with 14 repeated money checks (repeat 3, redelivery 3, simultaneous 3, approval 4, after approval 1), 1.1.0 57/57 with 6, all planted defects killed ([1.0.0](evidence/rehearsal-2d001d1-claude-code/reexamination-1.0.0.json), [1.1.0](evidence/rehearsal-2d001d1-claude-code/reexamination-1.1.0.json)).

**Scope of evidence.** The [later Claude Code rehearsal](evidence/rehearsal-78ba415-claude-code/) activated 1.0.0 and 1.1.0 on a mocked World. [Re-examination](docs/CHECKS.md#observed-results) passed 72/72 and 71/71 respectively. The live Larkspur release passed 34/34 original checks but only 42/46 on offline re-examination. No new live release validates the fixes.

## Live external checks (operator-run, 2026-12-19)

| Check | Result | Revision |
| --- | --- | --- |
| Official Factory v1 contract checks, triggered from Sim Hours | **9/9 passed** at 16:02 EAT (13:02 UTC); Relay health passed | 186f18a |
| GitHub App authentication (`smoke_providers.py --github`) | **7/7** | 186f18a |
| GitHub App publishing (`github_live_check.py`): private org repo, issue, pushed commit, bot author and committer, issue trailer, cleanup | **8/8** (first live run failed and exposed a 404-lookup defect fixed in 186f18a) | 186f18a |
| Paid OpenRouter smoke (strict structured output) | 5/5 live requests passed; both Gemini models passed structured checks (reported by the operator) | before 3f3944d |
| Real-model rehearsals (real models, mock World) | solar cooperative: two failed runs at e1cb9b3 and 3f3944d (change blocked correctly), change-focused run passed at 55f435b | see CLAIMS G3 |

## December 19 Larkspur attempts (live)

Three attempts were used. Ledgers: [ledger/larkspur/](ledger/larkspur/); discovery conversations: [conversations/larkspur/](conversations/larkspur/); analysis, molds and verification: [verification/larkspur/](verification/larkspur/).

| Attempt | Harness | Outcome | Cause (details in CLAIMS G13 to G18) |
| --- | --- | --- | --- |
| larkspur-final-1 | 186f18a | failed at analysis, no release | durations read as money amounts in the example-mapping check; discovery recognised 0 people (`personas` key not parsed) |
| larkspur-final-2b | b0ebd40, requeued on f3aede5 and 66b71d7 | failed at product tests, no release | b0ebd40: plan truncated at 12K tokens, flash-lite fallback unfit, repaired plan took money from model extraction (refused), an example expected a customer-claimed amount; f3aede5: an off-topic reply became an obligation, and the spend cap refused coverage; 66b71d7: `coalesce` over an absent optional read, and an imprecise people-only mutant |
| larkspur-final-3 | 7734827, requeued on 66e469d, 999b22d and 229e39a | **release 1.0.0 verified, published, activated and accepted** | 7734827: the World stopped answering (MCP -32001 request timeout); 4 answered in 33 distinct records, with a 60-question counter including retries. 999b22d: planner told `handoff_when true`, which the engine checks before `when`. 229e39a: verified release |

### Release 1.0.0 (larkspur-final-3, 229e39a)

- First candidate 7b780af: product tests 6 passed, 3 failed. **Automatic repair** (one bounded Sonnet call, $0.0895) produced a54f62d: product tests **9/9**, examiner **34/34** checks, applicable mutants **3/3** killed (`unstable_key`, `resend_journaled_effect`, `transient_as_permanent`; the money, approval and people-only mutants were not applicable because the plan moves no money), independent cross-check on `openai/gpt-6-luna` (advisory): 1 agree, 0 disagree, 2 unstated. Ledger outcome `repaired_and_reverified`.
- Release commit **6e4b606** pushed by the GitHub App bot to `mariyaea-factory/trp2-product-4b4673043c7c41d9`; release digest equal to the examined digest; activated 17:41:45 UTC.
- **World acceptance confirmed**: `mark_build_complete` answered `ok: true`, seq 112, `repeat: false`, `grade: null`. The order is `live / serving` from 17:43:38 UTC.

### Live runtime (larkspur-final-3, release 1.0.0)

Recorded deliveries (export at submission): 85 answers, every one served by 1.0.0. [deliveries/](deliveries/).

| Answer | Count | Cause |
| --- | --- | --- |
| deferred, `channel_unknown` | 51 | hand-off steps post to `d.approval_channel` = "approvals", the harness's marked default; the World has no such channel. Discovery never learned the real channel (see below), and the examiner's fake World accepts any channel name |
| deferred, `missing_data:handoff` | 29 | a `handoff_when` expression reads fields some live tickets do not have (an absent optional order read, or an event field the fixtures always carried) |
| deferred, queued | 4 | initially queued, later decided deferred |
| rejected | 1 | an event kind with no rule |

No delivery moved money or posted an unverified amount; every failure ended deferred for review. The reported outcome score was 0/42. No change order arrived, so the change path was not exercised live.

### Incomplete discovery

Attempt three's interviews: 33 questions, **4 answered**; 25 failed during the World outage (each tried twice, both counted) and 4 were refused locally as over budget. The mold therefore used conservative defaults for the approval channel, schedules, people-only terms, outage minutes and reply style.

### Model usage for December 19–20

Reconciled by `scripts/cost_report.py` ([docs/COSTS.md](docs/COSTS.md), `ledger/summary.json`). A model call is a request actually sent. Requests a budget refused before sending are counted separately. The earlier table counted one refused Sonnet request as a call and stopped at attempt three.

| Attempt | Model calls sent (+ refused) | Reported cost | Tokens in / out |
| --- | --- | --- | --- |
| larkspur-final-1 | 2 Sonnet 5.5 | $0.1445 | 20,573 / 10,337 |
| larkspur-final-2b | 10 Sonnet 5.5, 2 Gemini 3.5 flash-lite (+1 Sonnet refused by the spend cap) | $1.3707; flash-lite cost **unavailable**, not zero | 169,735 / 108,442 |
| larkspur-final-3 | 6 Sonnet 5.5, 1 GPT-6 Luna | $0.5630 | 78,545 / 40,909 |
| larkspur-final-4 | Claude Code Sonnet, Nemotron and Helium: 21 (+2 refused by the token budget) | **unavailable** (subscription and free tiers report no cost) | 309,373 / 93,047 |
| **Total** | 42 sent, 3 refused | **$2.0782** reported; 23 calls with cost unavailable | 578,226 / 252,735 |

On December 19 automatic repair ran four times: three unsuccessful (`no_valid_replacement` on 2b at b0ebd40, `failed` on 2b at 66b71d7 and on attempt three at 999b22d) and one `repaired_and_reverified` (the released build at 229e39a). No failing check was bypassed.

## Stage accounting

[Ledger source](ledger/larkspur/) grouped by file and stage. Sum numeric `duration_ms` and divide by 1,000. Sum numeric `cost_usd` before rounding. Dashes mean unavailable. Stages overlap, for example automatic repair wraps verification repair. Adding rows would double-count elapsed time.

| Attempt | Stage | Rows | Recorded seconds | Recorded USD |
|---|---|---:|---:|---:|
| 1 | analysis | 4 | 92.057 | 0.144516 |
| 2b | analysis | 12 | 394.837 | 0.440324 |
| 2b | planning | 9 | 805.371 | 0.930348 |
| 2b | implementation | 8 | 196.485 | — |
| 3 | analysis | 8 | 661.670 | 0.177534 |
| 3 | planning | 6 | 281.323 | 0.385276 |
| 3 | implementation | 11 | 190.766 | — |
| 3 | evaluation | 3 | 4.147 | 0.0001685 |
| 3 | activation | 1 | 2.467 | — |
| 3 | release | 1 | — | — |
| 4 | analysis | 24 | 935.380 | — |
| 4 | planning | 12 | 950.159 | — |
| 4 | implementation | 9 | 269.699 | — |
| 4 | recovery | 4 | — | — |

The 112 stage rows include 45 provider rows. Of 42 calls sent, 19 report $2.0781665 in aggregate and 23 have unavailable prices. Three other requests were refused before dispatch. Attempt four sent nine NVIDIA, six Claude Code and six Gemini requests. The [Halden ledger](ledger/events.jsonl) records 12.220 seconds for build and verification together. Its individual stage times and prices are unavailable.

**Per delivery and change.** [85 requests](deliveries/larkspur-final-3-events.jsonl) were served by 1.0.0 with zero recorded runtime model calls. The mold declared no extraction. Allocating the $0.5629785 attempt-three build and evaluation spend across 85 answers gives $0.00662 per answer. Actual end-to-end latency and infrastructure costs are unavailable. No Larkspur change was accepted. [Rehearsal changes](docs/COSTS.md#change-orders) are counted separately.

**Routing evidence.** On 2b, invalid Sonnet output and then a spend refusal each triggered Flash Lite fallback. Both fallback rows returned output. Neither try shipped. On attempt three, the separate Luna cross-check cost $0.0001685 and found two unstated decisions. Sonnet repair cost $0.089496 and took the final candidate from 6/9 to 9/9. On attempt four, Nemotron analysis failed coverage twice. The three subsequent Sonnet analyses reached planning. Helium planning kept the work on the free tier but both builds passed only 4/9 tests. Moving planning to Sonnet on the last try still yielded 4/9 after fallback. Code and interview inputs also changed, so these observations cannot isolate a model effect.

## Regression tests by revision (offline)

| Revision | Full suite | Notes |
| --- | --- | --- |
| 3c45236 | 600 passed | |
| b0ebd40 | 677 passed | |
| f3aede5 | 704 passed | plus Fernhollow 30/30 (Gemini mock), 34/34 (OpenRouter mock), solar offline pass |
| 66b71d7 | 711 passed | |
| 7734827 | 714 passed | plus Fernhollow 34/34 (OpenRouter mock), solar offline pass |
| 82403bb | 730 passed | |
| 999b22d | targeted: 206 passed (generic, World, Relay tests) | full suite not run on this revision |
| 229e39a | 736 passed (147 s) | code revision of the first Final 3 push (767372a) |
| b4d3b9a | 753 passed | attempt-three remediation |
| 0b7ecc5 | 759 passed (149 s) | first remediation submission |
| 5ee088a | 780 passed | operator record above |
| [130bd6d](evidence/final3-review/130bd6d.txt) | 781 passed in 168.96 s | isolated review run with identical tracked source and tests to 5ee088a, count difference unexplained |
| [d640dac](evidence/final3-review/d640dac.txt) | 781 passed in 154.37 s | after the fallback and expression changes, Ruff passed for src, tests and scripts |
| c7c1f67 | not recorded at this revision | **graded Final 3 submission** (main head); code of d640dac plus documents |
| 78ba415 | 805 passed | pre-attempt-five fixes (approval authority, no-money approvals, business-zone day windows) |
| 03e2653 | 815 passed | merge of the interview-rule fix `2d001d1` (809 passed at `2d001d1`) |
| b75996e | **847 passed** (191 s) | lead-time conflicts, photo-gated money, revision and configuration attribution, per-delivery and per-order accounting, repository receipts (`tests/generic/test_limitations.py`, 32 tests) |
| 4f957a0 | 811 passed (183 s) | Final 3 resubmission code: repeated financial checks, recorded isolation, per-delivery attribution, trace and cost reports |

The review runs used the existing project interpreter in a separate worktree with a clean environment, local `src` on `PYTHONPATH` and `python -m pytest -q -p no:cacheprovider`. No paid provider or live service was required.

Lint (`ruff`) and `git diff --check` were clean at each commit.

## History (offline, before the official run)

## Final revision 3c45236

- `uv run pytest -q`: **600 passed**, 0 failed (84.8 s). `ruff check src tests scripts`: clean. `git diff --check`: clean.
- Rehearsal, mock Gemini: **30/30** checks ([evidence/rehearsal-3c45236-gemini](evidence/rehearsal-3c45236-gemini/)).
- Rehearsal, mock OpenRouter (builder, examiner and runtime on three different models, priced spend guard, cross-check in gate mode): **34/34** checks ([evidence/rehearsal-3c45236-openrouter](evidence/rehearsal-3c45236-openrouter/)).
- Every ledger row in both rehearsals names `verified-delivery-harness@3c45236` (clean tree).
- `scripts/test_factory.py` (local signed server, 8 contract checks) passed at b482fc2; the server and relay modules have not changed since.
- Smoke script, against a local mock of OpenRouter: free mode sends nothing billable; the cap refuses an over-budget paid run with zero requests; the paid path validates the real envelope schemas strictly. The key never appears in output.

Earlier sections are kept as history; their evidence folders name the revisions they ran on.

## GO / NO-GO

**NO-GO for the official attempt until these pass (they need your credentials or authorization):**

1. The free provider check: `smoke_providers.py --gemini --fallback --openrouter --github`.
2. The paid OpenRouter smoke check (at most $0.02), proving strict structured output from the selected models.
3. Recommended: one real-model rehearsal (`--model-provider openrouter-live`, mock World, about $0.10–0.50). It shows that a real model's plan passes validation, the examiner and the mutants. Until then automated closure on an unseen business is unproven (CLAIMS G3).
4. The independent Codex review.
5. The official Factory contract checks, triggered from Sim Hours against a listener with order processing off.

**GO** when 1, 2, 4 and 5 pass, and 3 passes or its failure is understood. The harness itself shows no failing local check.

## Regression suite

`uv run pytest -q` on 2026-12-19: **592 passed** (576 at checkpoint b482fc2, plus the GitHub credential-isolation test and 15 OpenRouter/cross-check tests), 0 failed, about 72 s. Baseline before this work (55fc876 plus the recovery fixes): 536 passed. `uv run ruff check src tests scripts`: no issues. `git diff --check`: clean.

`tests/generic/` (40 tests) runs the generic path in process with a mock World: new product built, verified, published and traced; live traffic with duplicates, new request IDs, approval webhook twice, people-only, injection, unknown kind, token separation and version attribution; one run per schedule slot; outage retries and permanent stop; a crash between the World call and the journal write; a change under concurrent load with a transient verification failure recovered (12 deliveries before and 12 after, $2 vs $3 per day); a failing assertion that blocks the change while the base keeps serving and nothing is pushed; an unsafe model plan (money amount from event data) rejected with nothing released.

One full-suite run during development reported 7 failures. They occurred while source files were being edited mid-run: the Halden pipeline's source-digest guard (now covering subpackages) correctly refused to build from a changed tree. The undisturbed rerun passed 576/576.

## Integrated rehearsal: Fernhollow Tool Library (synthetic)

`uv run python scripts/rehearse_generic.py --out evidence/rehearsal-fernhollow`, 33.5 s, **29/29 checks passed** ([summary.json](evidence/rehearsal-fernhollow/summary.json)).

A tool-lending library is unrelated to the Halden returns desk: deposits returned when tools come back, a late fee per day, overdue reminders every morning, staff hand-off for damage, approvals above a threshold. The harness has no code naming it.

**Real code under test** (the normal runtime path): `python -m verified_delivery_harness.relay` as a subprocess (Relay polling, outbox, acknowledgements, Factory tools, webhook dispatch, Runtime and Worker), the generic pipeline (discovery, analysis, planning, rendering, Git, product pytest, examiner, mutations, publication to a local bare remote, activation, `report_change_live`), generic traffic running the generated product loaded from its release commit, SQLite, `WorldClient` over MCP streamable HTTP, `GeminiProvider` through the google-genai SDK, `scripts/start_acceptance.py` and `scripts/export_evidence.py` as subprocesses.

**Mocked external services** (`tests/fixtures/`, served over real HTTP on 127.0.0.1): the World with its tools and four personas (`FernhollowWorld`), the Relay (`FakeRelay`, re-offers unanswered items), the Gemini REST endpoint (`FakeGemini`, recorded responses, no usage metadata).

**Faults injected from outside the harness**: a World 503 outage on the payment tool, `SIGKILL` of the relay process mid-job, `SIGKILL` of the product-test pytest during the change build.

| Step | Result |
| --- | --- |
| `describe`; `submit_order` twice | Contract v1; the duplicate returned the same product |
| New product | 22 of 60 questions to 4 people, 1 follow-up; model plan validated; 7 product tests; examiner 28/28; mutants 7/7 killed; published and staged |
| Acceptance | Preflight dry run sent nothing; `--confirm` called `mark_build_complete` once with the release commit; a second confirm was refused |
| Live traffic | Duplicate request same answer; new request ID for the same return paid once; $60 payment waited for approval, webhook delivered twice, paid once after World read-back; damage handed to staff, no money; injected text in a World record did not change the amount; `ticket.created` rejected without effects |
| Scheduled work (non-ticket) | Overdue reminder ran once for its 09:00 slot despite three clock deliveries |
| Outage and restart | Answered `deferred` in time; relay killed after 3 failed attempts; restarted; paid exactly once, one idempotency key |
| Change during traffic | "Late fee $3 per day; deposits over $25 need approval": 13 questions; model plan invalid, deterministic change planner used; 1 example superseded; first product-test run killed and recovered (`recovered` in ledger, both attempts kept); examiner 39/39; mutants 7/7; activated 1.1.0; `report_change_live` with the release commit |
| Version attribution | 8 returns before the change time paid $28 under 1.0.0; 8 after paid $24 under 1.1.0; every decision recorded with its version |
| Repository | Fresh clone of the published repo passes its own tests; 4 build/release commits plus the evidence commit, all with `Refs/Order/Run/Mold-Version/Harness` trailers, authored by the harness identity ([product-repo.bundle](evidence/rehearsal-fernhollow/product-repo.bundle)) |
| Secrets | No token or key in model requests, product repository or evidence files (grep over clone and evidence) |

Evidence files: interviews (`*-interviews.json`), molds, product-test records with both attempts, verification summaries, the stage ledger (`ledger-stages.jsonl`), deliveries (`deliveries-events.jsonl`).

## OpenRouter mode

`uv run python scripts/rehearse_generic.py --model-provider openrouter --out evidence/rehearsal-fernhollow-openrouter`: all checks passed, about 34 s. It uses no Gemini key, a mock OpenRouter endpoint over HTTP (recorded content, fixed fake cost of $0.0005 per call), the builder on one model, the examiner cross-check on another (in gate mode), and runtime extraction on a third. Checks: each stage used its configured model; every OpenRouter call was ledgered with tokens and provider-reported cost; the cross-check agreed for 1.0.0 and for the change 1.1.0 (where the change order's $25 threshold takes precedence over the $40 policy page); no credential reached a model request. This evidence predates the next commit, so its ledger names `b482fc2+dirty`.

## Measurements

The ledger records every stage. In the rehearsal token counts and cost are `null` / `unavailable` because the mock endpoint returns no usage metadata and no price table is configured; nothing is estimated. The ledger's harness identity is `55fc876+dirty` because this work is uncommitted; it will name the commit once committed. The coding harness for this work was Claude Code (Opus 5.5); its token usage and cost are not available to the harness and are not recorded.
