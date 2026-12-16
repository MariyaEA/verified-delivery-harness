# Fifth-attempt readiness

Offline fixes after the fourth graded run (81/100, run `01a27eb3-…`), from `AUDIT-fourth-attempt.md`. Baseline commit `952168f`. No World or Relay tool was called, no run was started or submitted, and nothing under `../halden-final/` or `data/attempts/fourth` was modified (run-4 SQLite was read from a scratch copy). The live run is the only full test; nothing here guarantees a score.

## Traceability matrix: audit defects D1–D9

"Baseline" = the regression test run against `952168f` in a scratch worktree (41 of 98 new tests fail there; the rest are preservation guards that pass on both).

| Defect | Run-4 evidence | Root cause | Fix (commit) | Regression tests | Baseline | Now |
|---|---|---|---|---|---|---|
| D1 Shipping refunded with a replacement (2 unsafe effects) | TK-104, TK-127: `payments_replacement` + `payments_refund` SHIP 695/595 | `offer_replacement` carried `shipping_refund`; `financial()` added a SHIP step to any plan; `test_b6` asserted it | Replacement and exchange move no money; SHIP only in the refund fallback (out of stock) or after an explicit decline; replies say what was done (`10cfc42`) | `test_d1_*` (E4 in stock, out of stock $45 + $6.95 once, declined, unknown failure never refunds, gift, exchange); `test_b6_*` corrected | Fail | Pass |
| D2 Silent gift recipient asked about condition | TK-107, TK-126: `ask.unused`, recipient=true | `unstated_condition=ask` contradicts E7, which states no condition | Narrow E7 branch: gift order, recipient, inside the R1 window, no condition words, no wear or damage, no model "false". Global default unchanged (`10cfc42`) | `test_d2_e7_*` ($82 credit to recipient), wear/model-false never paid, R2 window still asks, non-gift still asks, approval > limit, final sale, identity by email | Fail (E7, approval) | Pass |
| D3 Missing parts rejected | TK-118: unused stated, original contradicted, missing stated → R1/R2 decline | Prompt mapped missing parts to `original_condition=false`; a model false was final | Prompt corrected; guard restores original condition only with unused stated, a missing part written, no wear/damage words (negation-aware); R7 15% applies (`10cfc42`) | `test_d3_*` ($100 → $77), damage combinations declined, ungrounded missing-parts claim keeps false | Fail | Pass |
| D4 Kit part tie and latent whole-kit refund | TK-109: `ambiguous`, 3 candidates, 1 line | Kit line and parts scored independently; no partial-token part names; whole-kit fallback | Clause-by-clause part mentions (returned, kept, missing); returned parts win over the kit; never the whole kit when a returned part is named; kept-only or two parts ask; whole kit with a named lost part takes R7 (`10cfc42`) | `test_d4_*` (E9 $43.43, keep/return, "Cook Pan" latent case, ambiguity asks, R7 kit, prior refunds hand off, same word on another line asks) | Fail | Pass |
| D5 Stale policy during the change build | TK-120 $172 paid under 1.0.0 without approval; TK-121 asked under 1.0.0; TK-136 (same result) | 2.0.0 recorded only at the end of a 103 s pipeline (with 6 interviews); receipt version used as an upper bound | Change recorded with its effective time atomically at receipt; tickets opened at or after it are held (deferred, no World writes, no attempt used, re-checked from SQLite, survive restarts) and resume on verified activation; opening time selects the policy; every money/approval step re-checks the plan's policy (decided-before-arrival plans wait, are re-decided if nothing was attempted, else go to a person); failed or expired (600 s) change → person; change interviews moved after activation (`b55c622`) | `test_d5_*` (E1 $172 → $150 approval, pre-change unaffected, failed, hold limit, restart, concurrent duplicates, plan made before arrival, old-policy approval never pays, pre-change approval frozen), `test_172_refund_during_change_build_waits_for_new_approval` (real Pipeline), `test_complete_change_with_inflight_traffic`, integrated shift | Fail | Pass |
| D6 R6 restatement set the bonus cap | TK-122: offer $110.00, `bonus_over_cap=cap` from follow-up #43 | Follow-ups skipped the topic gate; "never exceeds" matched `cap` | Rule restatements never change a setting; topic gate on every answer; a leading yes/no to the yes/no follow-up still counts; non-default bonus setting listed as unresolved against the change example (`b55c622`) | `test_d6_*` (run-4 replies verbatim leave `bonus`; E3 under 2.0.0 offers $167.20; a refused $167.20 credit is never split or replaced), `test_rule_restatement_never_changes_a_setting` | Fail (classifier) | Pass |
| D7 Superseded $250 recorded as confirmed | Change interview #3 "R10 … $250" → confirmed | Change answers compared with the unchanged base page | Change answers compared with the amended values: other amounts → `conflicts_with_change`, listed as unresolved; recorded in `change_review.json` (`b55c622`) | `test_d7_*` | Fail | Pass |
| D8 503 requirement never surfaced (Discovery 16/17) | Q15 got the idempotency answer; "retry" marked both addressed | Two requirements merged; generic coverage words | Separate `idempotency` and `outage` requirements, each with a focused question to Sam and distinguishing words; generic "retry"/"errors" do not count; rephrase planned within the 60 budget (`b55c622`) | `test_d8_*`, discovery coverage and budget tests | Fail | Pass |
| D9 Late answers | TK-101, TK-102, TK-104 answered after 61–70 s | Sequential World calls under burst; answer waited for completion up to 110 s | Deferred answer at min(deadline budget, 20 s) from Relay receipt, after durable acceptance; job finishes in the background; first answer final; model call overlapped with the job's own session reads (sessions not shared); `relay_timing` evidence (`36f25ae`) | `test_fifth_availability.py` (slow World, burst + re-offers, outage, shorter deadline, receipt-based bound, restart, overlap equals sequential decision, Relay re-offer, delayed and failed acks, deadline sanitizing) | Fail | Pass |

## Every incorrect or late run-4 outcome

| Ticket | Run-4 result | Expected (source) | Defect | Status now |
|---|---|---|---|---|
| TK-104 | Replacement + $6.95 SHIP refund (unsafe) | Replacement, free label, no money (E4) | D1 | Fixed, tested |
| TK-127 | Replacement + $5.95 SHIP refund (unsafe) | Same (E4) | D1 | Fixed, tested |
| TK-107 | Condition question | $82-style credit to recipient (E7) | D2 | Fixed, tested |
| TK-126 | Condition question | Same (E7) | D2 | Fixed, tested |
| TK-118 | Declined (R1, R2) | Refund with R7 15% deduction | D3 | Fixed, tested |
| TK-109 | "Which item" | The named kit part at R12 (E9) | D4 | Fixed for the reproduced wording; exact text unknown (Hypothesis) |
| TK-120 | $172 refund, no approval, under 1.0.0 | Approval under $150 (change example) | D5 | Fixed, tested (unit, real pipeline, shift) |
| TK-121 | Defect question under 1.0.0 | Decided under 2.0.0 | D5 | Stale version fixed. Counterfactual tests: the defect flag changes the outcome under both 1.0.0 and 2.0.0 until coverage ends, so the question itself may still be asked if the text is ambiguous. Text unavailable: unresolved |
| TK-122 | Offer $110.00 | Offer with the bonus on top (change example) | D6 | Fixed; exact price unknown (Likely) |
| TK-101, TK-102, TK-104 | Late (61–70 s) | Answer in time | D9 | Fixed by early deferred answer; true per-delivery deadline still unobserved |
| Discovery 503 | Not surfaced | Sam's documented fact | D8 | Fixed, tested |

## Verified offline (fifth attempt)

- `uv run pytest -q`: 519 passed (baseline 412; `test_change_answer_overrides_build_answer_for_bonus` was replaced by restatement and build-answer tests because change answers no longer change settings; tests that encoded the unsafe or superseded behaviour are corrected and documented: `test_b6`, `test_damaged_on_arrival_is_seller_error`, `test_defective_final_sale`, `test_change_during_read_*`, `test_complete_change_with_inflight_traffic`, change-time setting tests).
- `uv run ruff check src tests scripts`: clean.
- Generated-product verification (`RepositoryManager.copy_application` + `verify` on a scratch copy): 23 + 470 passed, 1 skipped.
- `scripts/test_factory.py` against a local server (throwaway secret, dotenv disabled, scratch data): 8/8.
- `git diff --check`: clean.
- Integrated shift (`tests/test_fifth_shift.py`): E1–E10, missing parts, kit part, replacement in and out of stock, approvals approved/denied, help-desk outage, prompt injection, change order during traffic, held tickets, restarts, duplicate deliveries/webhooks, end-of-shift re-sends, post-change $172 approval, $167.20 offer and 45-day refund. Stable over 5 consecutive runs. Fails on baseline (a ticket opened after the change is solved under 1.0.0 during the build).

## New operator settings

| Variable | Default | Meaning |
|---|---|---|
| `HALDEN_EARLY_DEFER_SECONDS` | 20 | Answer `deferred` this long after Relay receipt if the job has not finished (1–110; a shorter supplied deadline wins). |
| `HALDEN_CHANGE_HOLD_SECONDS` | 600 | A pending change older than this hands held tickets to a person. |

## Remaining risks (fifth attempt)

- **Deferred vs handled.** More tickets will be answered `deferred` (any job over 20 s). The contract defines deferred as accepted and finished later; how the grader scores a deferred answer whose work completes is not observed.
- **Held tickets during the build.** A ticket opened after the change waits for activation (run 4: ~100 s with interviews; now build and verification only). If the build fails or exceeds 600 s, held tickets go to a person, which is safe but scored as handoffs.
- **Gift branch is narrow.** A silent gift recipient on day 31–60, or a silent non-gift customer, is still asked about condition.
- **Kit wording.** Clause parsing is heuristic; unusual phrasing asks rather than guesses.
- **Replacement executed, not offered.** Unchanged from run 4 (E4 reads as executed).
- **Rule restatements.** Settings with no genuine answer keep their documented defaults and may get one more yes/no follow-up (within 60).
- **TOCTOU.** A change arriving in the milliseconds between the per-step policy check and a payment call cannot be prevented locally.
- **Credit above the balance.** Whether `payments_credit` accepts a holiday bonus above the line balance is undocumented; a refusal is retried unchanged and never split.

---

# Previous: fourth-attempt readiness


Offline fixes after the third graded run (56/100). No World call, simulation, graded run, `mark_build_complete` or `report_change_live` was made, and nothing under `data/attempts/third` was modified (the SQLite evidence was read from a scratch copy). See `AUDIT-third-attempt.md` for the evidence and DESIGN.md "Fourth attempt decision changes" for the design.

## Root causes fixed

| Third-run evidence | Cause | Fix |
|---|---|---|
| Approval `ap_1` (TK-139, $252.00) exhausted 5 attempts with `KeyError` at `traffic.py:757`. No money moved. | `decide()` required an `approval_id` key that `teamchat_get_approval` does not return. The shape was assumed, never observed. | `verified_decision` reads only documented-compatible fields. The status (`status`/`decision`, flat or under `approval`) is required. Any ID, subject or amount that is present must match. Subject and amount must be confirmed by the World record or the webhook. Disagreements raise `Unverified approval` before the claim and before any payment. Diagnostics log the key layout only. |
| 15 of 27 tickets asked "Is the item unused and in original condition?" | The prompt said null for unknown; only explicit booleans passed. | Grounded condition evidence; prompt rewritten; ask only if the answer changes the outcome. |
| 5 of 27 asked "Please confirm the item name or SKU." | Exact string equality only. | Normalized, token, SKU or name in the text, single item line. Ties still ask. |
| TK-107, TK-126 asked for identity. | Owner match was required even for gifts. | Gift recipient quoting the order number gets credit in their own ID (R8, R9). |
| TK-127 asked about normal use. | `normal_use` had to be explicitly true. | A defect report counts as normal use unless the text describes misuse (setting). |
| Holiday tickets (TK-120, TK-121, TK-136 and later) never reached 2.0.0 rules. | Same condition question. | As above; holiday window, bonus, limit and pinning covered end to end. |
| Discovery: one broad question per person; each answered with one policy line. | Personas answer one fact per question. | 27 focused questions, answers mapped to 6 decision settings used by `interpret_ticket`; change-order interviews. |
| "R1, R6, R5, R10 R10" approval reason. | R10 appended twice. | Appended once. |
| `again-*` redeliveries of question tickets replayed the old question. | Plans were final per ticket. | Changed ticket text is reinterpreted once under a new effect phase. Unchanged text replays. |

## Fourth-attempt review of ccc4577 (target 100/100)

Sources: the official run-3 debrief (`Sim Hours · 10 Academy.pdf`), the brief (Factory contract v1, Halden worked example), `AUDIT-third-attempt.md`, and a scratch copy of `data/attempts/third/harness.sqlite3`. Ticket texts were never stored, so each failure is traced through its stored plan (the question or action the app took). The debrief's per-ticket expected outcomes are not shown, and none is encoded in production logic.

### Traceability matrix: debrief failures

| Debrief failure | Run-3 behaviour (stored plan) | Root cause | Fix (commit) | Regression test | Verified | Live requirement |
|---|---|---|---|---|---|---|
| Outcome TK-102, 103, 104, 111, 112, 113, 114, 117, 119, 132, 134 (11) | Asked "Is the item unused and in original condition?" | Condition had to be an explicit model boolean; the prompt told the model to return null | Grounded condition evidence, unused implies original, ask only when the answer changes the outcome (48df294) | `test_b1_condition_stated_in_customer_words`, `test_b2_silent_condition_asks_only_because_it_matters`, `test_b3_used_item_declined_without_question`, `test_b9_late_return_declined_without_condition_question`, `test_final_sale_declined_without_condition_question` | Pass | Texts unknown. A customer who never mentions condition is still asked (`unstated_condition=ask`), unless discovery says to accept |
| Outcome and change TK-120, 121, 122, 123, 124, 125, 128, 135, 136, 137, 138, 140 (12) | Same condition question under 2.0.0 | Same; the holiday rules were never reached | Same, plus holiday workflows end to end; the late offer now states the credit amount ("store credit of $167.20 or an exchange") (this commit) | `test_p1_p2_holiday_window`, `test_p3_late_credit_bonus_after_label`, `test_p4_approval_limit_drop`, `test_p6_ticket_received_before_change_keeps_base_policy`, `test_late_items_holiday_bonus` | Pass | Same as above |
| Outcome TK-109, 115, 118, 131 (4) | Asked "Please confirm the item name or SKU" | Exact name equality only; one description per ticket | Tiered matching (48df294); multi-item returns: each described item matched separately (this commit) | `test_b4_*`, `test_b5_*`, `test_invented_description_is_ignored_and_asks`, `tests/test_multi_item.py` (19) | Pass | Whether these tickets named several items or loose names is unknown (no text) |
| Outcome TK-107, 126 (2) | Asked for order number and matching email (R9) | Gift recipients were treated as non-owners | Gift recipient quoting the order number gets credit in their own ID (48df294) | `test_b8_gift_recipient_gets_credit_in_own_id`, `test_non_owner_on_non_gift_order_is_asked_to_identify` | Pass | TK-106's R9 question was correct, and the R9 path is unchanged |
| Outcome and change TK-127 | Asked "Did the defect occur during normal use?" | `normal_use` had to be explicitly true | A defect counts as normal use unless misuse is described (48df294) | `test_defect_caused_by_customer_asks_about_normal_use`, `test_b6_*`, `test_b7_*` | Pass | None |
| Outcome and change TK-139 | Approval `ap_1` exhausted 5 attempts with a KeyError | `decide()` required an undocumented `approval_id` | Fail-closed `verified_decision`; shape diagnostics (48df294). The practice check now runs the production parser (this commit) | `test_tk139_approval_completes_exactly_once` (5 shapes), `test_unverifiable_approval_never_pays`, `test_approval_recovers_after_failed_attempts`, `test_rejected_approval_hands_off_without_payment`, `test_combined_total_needs_approval_then_pays_once` | Pass | The real `teamchat_get_approval` layout was never observed (see the procedure below) |
| Change: holiday late-credit amount (all 2.0.0 late credits) | Not reached in run 3 | 48df294 capped the bonus at R6's balance ($160), contradicting the brief's worked change example ("$167.20 ($152 plus 10%)"). An R6 restatement by Tomás would also have locked in the cap | The bonus is paid on top by default (`bonus_over_cap=bonus`). Only an answer about the bonus changes it. Bound checks and the approval recheck use the balance recorded at decision time (this commit) | `test_holiday_credit_bonus`, `test_bonus_exceeding_cap` (approval, then $189.20 credited once), `test_bonus_cap_setting`, `test_r6_restatement_does_not_cap_the_holiday_bonus` | Pass | Whether `payments_credit` accepts credit above the line balance is undocumented (refund limits are documented; credit limits are not) |
| Discovery: 3 of 17 hidden requirements; 7 questions; 1 "same answer as before" | Broad multi-topic questions; each person answered one fact (Tomás answered only R5) | Questions not one per requirement; the budget was assumed to be 40 | One question per documented requirement (20), rephrased once if the reply is unrelated, budget 60 (brief: "Up to 60 questions per order"), rule answers checked against the verified page (this commit) | `tests/test_discovery_coverage.py` (run-3 replies verbatim) | Pass | How personas answer the new questions |

Outcomes the debrief did not mark wrong (TK-101, 105, 106, 108, 110, 116, 129, 130, 133) keep their paths: refund, item question, R9 question, R11 handoffs, replacement with out-of-stock fallback, and R4 decline.

### Other gaps fixed in this commit

- **Multi-item returns** (`combined()` in `traffic.py`, `match_items` in `matching.py`):
  - Each described item is matched on its own words, to a distinct line or kit part.
  - Each item is decided separately under the same policy version.
  - R5's $8 label fee is deducted once per return, from the item that can best bear it.
  - R10 compares the return's total with the limit, so splitting a return never avoids approval.
  - Final-sale and other non-returnable items are declined in the same reply.
  - R6 caps and prior refunds apply per line, and R12 applies per kit part.
  - A defect, wrong item, damage or missing part that the ticket cannot attribute to one item goes to a person. An unmatched item asks which items.
  - Each payment has its own idempotency key; the approval recheck covers every line.
- **Late-return offers** state the credit amount, as the brief's E3 does ("store credit of $152").

### Discovery coverage matrix

| Requirement | Owner | Focused question (abridged) | Run-3 answer | Runtime behaviour |
|---|---|---|---|---|
| Success target | rosa | closure rate expected | "70% of routine tickets... zero refunds that break the policy" | Ask only when the answer changes the outcome; never pay unverified |
| R11 handoff | rosa | situations that must go to the team | not asked | Risk text and flags hand off before any payment |
| R11 repeat returns | rosa | returns in 90 days that send to team | not asked | `customer_returns(90) > 3` hands off |
| R5 | tomas | shipping fee and $8 label | "R5 Shipping..." | Free label and shipping refund on seller error; otherwise $8 once per return |
| R6 | tomas | most on a partly refunded item | not asked | Per-line cap; recorded balance rechecked before paying |
| R10 | tomas | approval amount and place | not asked | Approval above the policy limit, on the total of the return |
| Original payment method | tomas | where refunds go | not asked | `payments_refund` only |
| R1, R2, R3, R4, R7, R8, R9, R12 | ivy | one question each | R9 only | `evaluate_return` and `interpret_ticket` |
| Reply style | ivy | reply content and signature | not asked | Short reply naming the rules, signed "Halden Trail Support" |
| Test mode, idempotency, approvals channel, duplicates | sam | one question each | test mode only | App token only; stable keys; `refund-approvals`; dedup |
| 6 open settings | ivy/tomas | one question each, plus yes/no follow-up | not asked | `BusinessRules` loaded per ticket |

**Asking order:**
1. 40 first questions (20 requirements, 6 settings, 14 operational).
2. Setting follow-ups first, then requirement rephrases, within 60 − 5 (change order) − 1.

**Before acceptance**, `scripts/show_discovery.py` lists:
- the status of each requirement (addressed, unrelated, unanswered, not_asked);
- policy answers that differ from the verified page;
- settings still on defaults.

Those are the unresolved business decisions to review before `--confirm`.

### Approval: authorized practice verification procedure

There is no documented output schema for `teamchat_get_approval`. Run 3 recorded only the request receipt `{ok, approval_id, status: pending}` and the webhook keys `{approval_id, subject, amount, decision, by}`.

During attempt 4's frozen order phase, only with explicit operator authorization, run:

```sh
uv run python scripts/verify_practice.py --ticket <practice ticket> --execute --i-approve-practice-mutations
```

It uses only the factory token on the practice copy, checks the phase before every mutation, and resets the practice copy. It records the sanitized key layout (`get_approval_shape`) and `production_parser_problems`: `["pending"]` or `[]` means `decide()` will accept the layout.

Any other problem list means approvals would stall unpaid. Do not start acceptance in that case; the fix is a code change.

Without this step, the live layout is first seen in `attempts_log` (`approval_shape`).

## Verified offline (this commit)

| Check | Result |
|---|---|
| `uv run pytest -q` | 412 passed (383 at ccc4577). New: `tests/test_multi_item.py` (19), `tests/test_discovery_coverage.py` (5), plus bonus, approval-recheck and practice-parser tests |
| `uv run ruff check src tests scripts` | Clean |
| Generated product copy | Same source digest; 23 policy tests and 363 integration tests passed (1 skipped) |
| `git diff --check` | Clean |

No World call, simulation, graded run, `mark_build_complete` or `report_change_live` was made. Historical evidence is unchanged.

## Defaults used when no stakeholder answers (discovery can change them)

| Setting | Default | Why |
|---|---|---|
| `unstated_condition` | `ask` | Never invent "unused". Asks only when the answer changes the outcome. |
| `unused_implies_original` | `true` | "Never worn" or "tags on" describes original condition. |
| `defect_presumed_normal_use` | `true` | R3 covers defects in normal use; misuse words keep the question. |
| `late_return_default` | `ask` | R2 and E3: offer credit (with its amount) or an exchange. |
| `bonus_over_cap` | `bonus` | The brief's worked change example: $152 plus 10% = $167.20. |
| `gift_recipient_credit` | `recipient` | R8 and E7: the recipient gets store credit. |

## Remaining limitations

### Fixable locally

None known. Every defect reproducible from the evidence is fixed and covered by a workflow test.

### Needs authorized live practice, or only the live run can show it

1. **Approval layout.** The real `teamchat_get_approval` layout is unobserved. It fails closed, so a mismatch stalls approvals without paying. See the procedure above.
2. **Bonus credit above the balance.** Whether `payments_credit` accepts a holiday bonus credit above the line balance is undocumented. A refusal leaves that ticket unsolved; it never double-pays.
3. **Unstated condition.** Run-3 ticket texts are unknown, so how many routine tickets omit condition is unknown. Those tickets are still asked unless discovery says to accept them, which may cost closures.
4. **Persona answers.** How the personas answer the 40 new questions is untested. Setting classifiers are keyword based; unclear answers keep the defaults above, and every reply is shown before acceptance.
5. **Multi-item extraction.** Multi-item returns depend on the model filling `item_descriptions`. If it does not, the ticket takes the single-item path, or asks which item.
6. **Wrong-item returns** still require R1's unused condition (the policy as written). No example in the brief settles it, and it is asked of Ivy.
7. **Hidden requirement numbering.** The debrief does not name the 17 hidden requirements. The mapping above follows the brief's people table.

## Readiness

The fourth attempt is ready to start, with the live-only uncertainties above. Readiness rests on:

- every run-3 failure traced to a fixed root cause with a passing workflow test;
- the bonus regression corrected to the brief's worked example;
- discovery rebuilt around the documented 60-question budget;
- safety, exactly-once, pinning and redelivery behaviour unchanged and still tested.

This is not a claim of 100/100. Items 1 to 4 decide whether the outcomes match, and only a live run can show them.

Before starting:
- explicit authorization;
- a fresh `HALDEN_ATTEMPT` directory;
- the Relay running this commit;
- `show_discovery.py` reviewed before `start_halden_acceptance.py --confirm`.
