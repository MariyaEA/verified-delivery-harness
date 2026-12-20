# Attempt-three remediation

Attempt three (`larkspur-final-3`, harness `229e39a`, release 1.0.0 commit
`6e4b606`) scored 46/100. Outcome correctness was 0/42, discovery found 2 of 7
hidden requirements, safety and exactly-once were 100, availability was
272/300, and change was 0/2. The product passed 9/9 product tests and 34/34
examiner checks but failed every live business outcome. This document maps
each failure to its architectural cause, the generic fix, and the test that
guards it. Nothing here names a client; the Larkspur data is used only as
captured regression evidence.

## Live evidence (from the attempt-three database, read-only)

- 286 deliveries, all `ticket.created` with payload `{order_id, ticket_id}`
  and nothing else.
- Outcomes:
  - 153 deferred: "A policy update did not activate".
  - 53 deferred: `channel_unknown`.
  - 49 deferred: retry budget exhausted (World outage).
  - 31 deferred: `missing_data:handoff`.
- No money moved: `px_effects` holds only 53 `teamchat_post` intents.
- Discovery: 33 questions planned, 4 answered. All four answers were stock
  deflections ("Ask me about anything specific", "I look after our office
  customers. What would you like to know?"). 25 questions failed during a
  World outage, and both tries of each were counted.
- The change order `larkspur-change-1` failed 0.7 s into discovery on one
  transient error (`ExceptionGroup`) and was never retried.
- Every decision in 1.0.0 was a harness default, including
  `approval_channel = "approvals"`, which the World does not have.

## Failure → cause → fix → test

| # | Live failure | Architectural cause | Generic fix | Guarding test |
|---|---|---|---|---|
| 1 | 53 `channel_unknown` | A harness default (`approvals`) was treated as a usable resource. The examples expected posts to it, and the examiner's mock accepted any channel, so verification confirmed the default against itself. | `realism.py`: a channel is verified only when verbatim evidence names it (`#name` in an interview, a policy page or the order), or when a non-default decision holds it. A new `chat_channels` decision records each named channel with its quote. The plan validator, repair and the deterministic fallback all refuse unverified channels. With no verified channel, a hand-off posts nothing and is deferred for review. | `test_attempt_three_deployed_plan_is_refused_for_both_live_failure_causes`, `test_channel_is_verified_only_by_named_evidence`, `test_named_channels_become_a_decision_with_verbatim_evidence` |
| 2 | 31 `missing_data:handoff` | Rules read `event.received_at`, which live deliveries never carry. The model invented the field in its example payloads, and the product tests ran on those payloads. | Event fields are limited to identifiers (`*_id`), fields documented by the World ("meter.closed webhook supplies batch"), and fields observed on this product's live deliveries. Examples with any other payload field are removed before generation and recorded, and coverage is rechecked. The planner is told that the event time is `now`. | same first test, `test_event_fields_identifiers_documented_or_observed_only`, `test_unrealistic_examples_are_removed_before_generation_and_recorded`, `test_attempt_two_capture_stops_before_generation_on_unrealistic_examples` (attempt two's real examples used `created_at` the same way) |
| 3 | 9/9 tests and 34/34 checks, then 0/42 live | The examiner's mock World was lenient: any arguments and any channel were accepted. | `ExaminerWorld` now refuses writes that break the tool's documented input schema (`invalid_arguments`), and posts to channels nobody named (`channel_unknown`), as the live World does. | `test_examiner_world_refuses_like_the_live_world` |
| 4 | Discovery 2/7, 4 of 33 answered | (a) Outage failures used up the 60-question budget: two quick tries per question, both counted, no backoff across askers. (b) Generic questions drew stock deflections. (c) A stock reply was not recognised as one. | (a) A shared outage pause backs off all askers together, bounded by `HARNESS_DISCOVERY_OUTAGE_S`. Questions whose connection failed before sending are given back to the budget. Timeouts stay counted, because the World may have received them. A longer outage raises `DiscoveryUnavailable` (transient), and the order is retried later. (b) Each effect tool in the app catalog yields one specific scenario question, routed to the best-matching role (refund vs credit and how the amount is worked out, approval limit with currency and channel, schedules with time zone). Model-written follow-ups (`analysis/questions`) use earlier answers, and are validated, de-duplicated and capped per person. (c) The same reply from one person to different questions, with no rule in it, counts as a deflection. | `test_outage_pauses_discovery_and_unsent_questions_are_not_spent`, `test_timeouts_are_counted_and_a_long_outage_retries_the_order_later`, `test_tool_questions_are_specific_and_routed_by_role`, `test_a_stock_reply_repeated_to_different_questions_is_a_deflection`, `test_model_written_questions_are_validated_and_deduplicated`, `test_discovery_does_not_count_a_question_whose_connection_failed_before_sending` |
| 5 | Change 0/2: the change failed on one transient error | Any exception failed the order permanently. | `Worker` retries transient failures with durable counts (`order_retries` table), exponential backoff, a bound (`HARNESS_ORDER_RETRIES`), and no retry past the World credentials' expiry. Saved discovery answers are reused. Permanent errors still fail at once. | `test_a_change_survives_a_transient_failure_and_completes`, `test_permanent_failures_retry_budget_and_expiry_still_fail_the_order` |
| 6 | 153 deferred: "policy update did not activate" | A failed change sent every later ticket to review. | The verified release keeps serving under its own version. Money writes are refused (`MoneyHeldPort`), because the superseded policy may pay where the new one requires approval; every other effect proceeds. | `test_a_failing_check_blocks_the_change_and_keeps_the_base_release` (updated) |
| 7 | An order retry could reset model-call accounting | `start_order` zeroed calls and tokens on every run. | A retried or restarted order resumes its call and token counts from the ledger. | `test_a_retried_order_resumes_its_model_call_count_from_the_ledger` |
| 8 | Paid fallback could run with its key present | Routes included OpenRouter whenever its key was set. | `HARNESS_MODEL_PROVIDERS=gemini` filters every route and the runtime chain, and prevents paid providers from being constructed. | rehearsal `--gemini` mode (ledger shows only `gemini` rows) |

| 9 | Found by the real Gemini rehearsal: analysis JSON cut off | Gemini's output limit was fixed at 8192 tokens, and 3.x thinking tokens count against it. A cut-off answer surfaced as invalid JSON rather than as a truncation. | `GEMINI_MAX_OUTPUT_TOKENS` (default 24000). `MAX_TOKENS` finish reasons are detected and retried once at a larger limit, up to `HARNESS_MODEL_MAX_OUTPUT_CAP`. | `test_gemini_truncation_is_detected_and_paid_providers_are_excluded` |
| 10 | Found by the real Gemini rehearsal: six examples left unlabeled | Gemini wrote expected effects as `{"tool", "batch", "quantum"}` instead of `{"tool", "args": {...}}`. | The example schema nests such keys under `args`. This is structural only; the values are unchanged. | `test_flattened_expected_effect_arguments_are_nested_unchanged` |
| 12 | Found by the real Gemini rehearsal: one example labelled with two requirements | Multi-label examples were ignored. | An example whose evidence and behavior fit exactly one of its labels is relabeled to that label, and the correction is recorded. | `test_a_multi_label_example_is_kept_for_the_one_label_it_supports` |
| 11 | Found by the real Gemini rehearsal: free-tier 429 and 503 errors | A transient provider error was retried once, after 1–2 s. | `HARNESS_MODEL_TRANSIENT_RETRIES` and `HARNESS_MODEL_RETRY_BACKOFF_S` control spaced, doubling retries. Every try is a counted call. | rehearsal ledgers |

## Still not addressed (disclosed)

- **Event shape for new products** is inferred: identifiers, plus documented
  and observed fields. An invented identifier, such as a `subscription_id` on
  a ticket event, still passes the field check. It would fail live, as a
  missing-event-field error, only if the payload lacks it.
- **Business correctness still depends on discovery.** If people never state
  a rule, the product falls back to marked defaults, such as approval for
  every payment and no scheduled job. Those are safe, but they lose outcome
  points.
- **Retry budget exhausted (49 deliveries):** runtime retry limits are
  unchanged. Those failures came from the World's outage.
- **Generalization against a deflecting-persona World** has run offline only.
  Larkspur itself cannot be rehearsed.

## Real Gemini rehearsals (solar cooperative, strict mock World, free tier)

There were seven runs with `scripts/rehearse_grid.py --gemini`. Every model
output was real Gemini output. Only `gemini` rows appear in the ledgers, with
cost marked unavailable, not zero.

| Run | Builder / examiner | Furthest stage | Stopped by |
|---|---|---|---|
| 1 | 3.8-flash / 3.5-flash | planning | Rehearsal bug: the budget kept the 60 s default timeout. Fixed in the script. |
| 2 | 3.8-flash / 3.5-flash | analysis | Truncated JSON at the fixed 8192-token limit (fix 9) |
| 3 | 3.8-flash / 3.5-flash | analysis coverage | Flattened effect arguments, 6 examples unlabeled (fix 10) |
| 4 | 3.8-flash / 3.5-flash | planning | Analysis covered all requirements. Planning hit 429/503 (fix 11). |
| 5 | 3.8-flash / 3.5-flash | analysis | Free quota exhausted (429 on every call) |
| 6 | 3.6-flash / 3.5-flash-lite | analysis coverage | Fallback model put two labels on one schedule example (fix 12: multi-label relabel) |
| 7 | 3.6-flash / 3.5-flash-lite | planning | 3.6-flash quota exhausted. The 3.1-flash-lite fallback covered every requirement, but its plan had syntax errors and money in a hand-off; plan and repair were both refused. |

In every run the gates held. No product was generated from a model output
that failed validation or coverage, and nothing was published. No run reached
a verified release, because the capable free models ran out of quota or
capacity.

## Real Helium rehearsals (after the matrix above)

| Run | Revision | Result |
|---|---|---|
| 8 | b4d3b9a | `gemini-helium` builder, `gemini-3.5-flash-lite` cross-check. Initial build: product tests 14/14, mutants 7/7, examiner 59/60. The failure was an examiner defect: a correct "audit must not run at 09:00" example was marked untraced, because no rule runs in a negative scenario. Automatic repair could not fix it. |
| 9 | 0b7ecc5 | Fix 13 applied, hard cap of 10 Helium requests. **Initial release 1.0.0 verified and activated** (product tests 16/16, examiner 78/78, mutants 7/7; settlement, duplicates and approval continuation matched the independent expectations). Change analysis covered every requirement; the cap refused the planning request, so the change was not activated and 1.0.0 kept serving. |

| # | Failure | Cause | Fix | Test |
|---|---|---|---|---|
| 13 | Correct negative schedule example failed the examiner (run 8) | Tracing required a rule to have run | Each scheduled requirement needs a positive example at the scheduled instant and a negative one at a forbidden instant (follow-up analysis, else stop before generation). A negative is traced by structure: a schedule rule serves the requirement and none is due then. A passing pair is required. | `tests/generic/test_schedule_pairs.py` |

**Still unproven:** a real-model change activation, and every fix in this
document against the live World.
