# Fourth-attempt readiness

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
