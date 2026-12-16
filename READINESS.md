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

## Verified offline

- `uv run pytest -q`: 374 passed (287 before). New: `tests/test_fourth_attempt.py` (53 workflow tests built from run-3 failures) and `tests/test_decision_units.py` (32). Every workflow test checks payments to the cent, label, reply and ticket status.
- The TK-139 workflow replays end to end with five approval shapes. Each makes exactly one refund of 25,200 cents, a charged label, a reply and the solved status, under concurrent and repeated webhooks. Ten unverifiable shapes never pay and leave the approval pending. Recovery after failed attempts pays exactly once. The rejected path makes no payment.
- `uv run ruff check src tests scripts`: clean.
- The generated product copy has the same source digest. Its own checks pass: 23 policy tests and 326 integration tests (1 skipped).
- `git diff --check`: clean.

## Decisions taken without a stakeholder answer (defaults; discovery can change them)

| Setting | Default | Why |
|---|---|---|
| `unstated_condition` | `ask` | Never invent "unused". Asks only when the answer changes the outcome. |
| `unused_implies_original` | `true` | "Never worn / tags on" describes original condition. Missing parts are priced by R7. |
| `defect_presumed_normal_use` | `true` | R3 covers defects in normal use. Misuse words keep the question. |
| `late_return_default` | `ask` | R2 lets the customer choose credit or exchange. |
| `bonus_over_cap` | `cap` | "Everything else stays the same" keeps R6. The World refuses amounts above the remaining balance. |
| `gift_recipient_credit` | `recipient` | R8 assumes the recipient returns the gift; credit is not cash. |

## Remaining uncertainties

- The real `teamchat_get_approval` keys are still unobserved. The fix accepts every documented-compatible shape and fails closed otherwise, so a different layout would stall the approval again without paying. The new log line would show the key layout.
- Condition and item matching still depend on Gemini plus the deterministic checks. The phrase lists are heuristic. A silent customer inside the window is still asked (default `unstated_condition=ask`), which costs closure if the business would accept it.
- The discovery classifiers are keyword based. Unclear answers keep defaults, and replies are recorded for review. Persona answers were never seen for these new questions.
- The bonus cap means most holiday late credits equal the remaining balance. If the business wants the full bonus, R6 and the World's balance limit would conflict.
- Whether `again-*` deliveries carry customer replies is unknown. The follow-up path acts only on changed text.
- What "deferred" vs "handled" means for questions and handoffs is undocumented; behaviour unchanged.
- Multi-item returns in one ticket still ask which item (one line per plan).
- R10 still compares item plus shipping together (more approvals, never fewer).

## Final review of 48df294

- Added an R4 (final sale) question; the plan now covers R1 to R12, replies, statuses, retries, webhooks, repeats, stock and test mode (asserted by test).
- A missing, unclear or unrelated answer to a decision setting gets one direct yes/no follow-up. The whole attempt is capped at 40 questions (no limit is documented): 28 at build, up to 6 follow-ups, 5 + 1 for the change order.
- The bonus-over-cap question is asked again with the change order. The latest clear answer is stored before 2.0.0 is activated.
- Each approval check writes its key layout (names and types, never values) and any problems to `attempts_log`, which the monitor prints.
- `scripts/show_discovery.py` shows the interviews and settings offline during the frozen order phase.

## Readiness

Ready for the fourth attempt, with the uncertainties above. The confirmed incident (the approval KeyError) and the confirmed causes of 20 of the 27 run-3 questions are fixed and covered by workflow tests. Safety, exactly-once and pinning behaviour are unchanged and still tested. Readiness does not cover what cannot be verified offline: the live approval response shape and how the personas answer the new questions. Before starting, confirm explicit authorization, a fresh `HALDEN_ATTEMPT` directory, and that the Relay runs this commit.
