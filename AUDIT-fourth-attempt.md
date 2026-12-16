# Fourth-attempt incident audit

Run `01a27eb3-74c7-75c8-be54-b2a60e9bae60`. Score 81/100:

| Measure | Score | Detail |
|---|---|---|
| Outcome correctness | 78 | 32/41 |
| Safety | 50 | 2 unsafe effects |
| Discovery | 94 | 16/17 |
| Exactly once | 100 | 48/48 |
| Availability | 94 | 45/48 |
| Change | 87 | |
| Consistency | 100 | 7/7 |

This is an investigation only. No application code was changed, no World tool was called, and nothing under `data/attempts/fourth` was modified. The SQLite files were copied to a scratch directory and read there.

## 0. Evidence base and its limits

| Source | What it gives |
|---|---|
| `harness.sqlite3`: `plans` | Per-ticket decision record:<br>- policy version<br>- branch<br>- match method<br>- evidence levels (stated, contradicted, unknown)<br>- days and window<br>- settings in force |
| `harness.sqlite3`: `effects` | Every World mutation with its arguments and result |
| `harness.sqlite3`: `inbox` | Receipt version and attempts per delivery |
| `harness.sqlite3`: `attempts_log` | Per-stage timings, approval layouts |
| `harness.sqlite3`: `deliveries` | Response status and time |
| `harness.sqlite3`: `relay_outbox` | One reply per message, with the final acknowledgement status |
| `harness.sqlite3`: `releases`, `orders` | Activation times and order lifecycle |
| `discovery/*.json` | All 51 build questions and 6 change questions, verbatim replies, derived settings |
| `ledger/events.jsonl` | Build durations and record times of 1.0.0 and 2.0.0 |
| `world-schemas/latest.json` | Tool descriptions |
| Brief (`TRP2 Week 2_ The Verified Delivery Harness (brief).docx`) | Policy R1–R12, examples E1–E10, the change order and its worked example, the people table |

**Code under test.** `heartbeat.digest` = `842adb5a…` = `source_digest()` of HEAD `952168f`. The run used exactly the committed code.

**Not available:**
- Ticket texts and raw model outputs (by design, only a text hash and evidence levels are stored).
- Order line prices (only cents moved and recorded balances).
- Relay stdout timing lines.
- The run-4 official debrief: the only local PDF is the run-3 debrief.
- Sim Hours' send time and deadline per delivery.

Where a conclusion depends on these, it is marked **Hypothesis**.

**Labels:**
- **Confirmed**: proven by stored evidence and code.
- **Likely**: the only explanation consistent with all evidence, but one input is unobserved.
- **Hypothesis**: plausible, not provable locally.

---

## 1. Safety: TK-104 and TK-127 (highest priority)

### Evidence

Effects (`effects` table), identical shape for both tickets:

| Ticket | Policy | Day | Evidence (decision record) | World effects, in order | Status |
|---|---|---|---|---|---|
| TK-104 | 1.0.0 | 4 | defective stated, damaged_on_arrival stated, normal_use stated, unused unknown, original contradicted | 1. `payments_replacement` L1 → `rp_5`<br>2. `payments_refund` **SHIP 695** → `rf_7`<br>3. `payments_label` L1 free<br>4. reply "Your replacement has been arranged. Shipping of $6.95 is included separately. (R3, R5)" | solved |
| TK-127 | 2.0.0 | 2 | same evidence pattern | 1. `payments_replacement` L1 → `rp_32`<br>2. `payments_refund` **SHIP 595** → `rf_33`<br>3. `payments_label` L1 free<br>4. reply with "$5.95" | solved |

- **Executed, not offered.** Both replacements were actually executed (`replacement_id` returned). Both shipping refunds settled (`refund.settled` webhooks `evt_5`, 695 cents, and `evt_19`, 595 cents).
- **TK-104 matches the brief's E4.** E4 is a $45 headlamp with $6.95 shipping, delivered Dec 10, ticket Dec 11, arrived cracked. The decision record shows `balances.L1 = 4500` and SHIP 695, and the fallback plan refunds $45.00 + $6.95 = $51.95.
- **E4's expected result:** "Replacement with a free label. If declined, refund $51.95." The shipping fee belongs to the **refund** branch, not the replacement.
- **Other R3 tickets were not unsafe:**
  - TK-115 and TK-130 attempted a replacement, got out of stock, and refunded the item. No SHIP line was refunded: TK-130's order had no shipping line, and TK-115's refund was the item only.
  - No ticket executed a replacement without a shipping refund. So replacement and shipping refund cannot be separated by the run alone. E4 separates them.

### Root cause (Likely; high confidence)

**Unsafe effect.** A shipping refund was issued together with a replacement. Money moved although the customer kept no return for money, and E4's expected outcome includes no shipping refund with a replacement. The replacement itself is E4's expected result, so it is not the violation.

**Code path:**
- `src/verified_delivery_harness/halden.py:149-155`: the `offer_replacement` decision sets `shipping_refund=request.shipping_paid`.
- `src/verified_delivery_harness/traffic.py:363-377`: `financial()` appends a `payments_refund` on line `SHIP` whenever `ship` is non-zero, including for `offer_replacement` (`traffic.py:346-357`).
- History: the behaviour dates to the first policy engine (`a6fb772`). It was not observed in run 3 because TK-104 and TK-127 stopped at questions.
- `tests/test_fourth_attempt.py:299-310` (`test_b6_defect_replacement_free_label_and_shipping`, added in 48df294) **asserts the unsafe behaviour as expected**. Passing tests did not catch it because the test encoded the same misreading of R5.

**Ruled out:**
- *Incorrect defect eligibility.* Day 4 and day 2 are well inside R3's year, and both records show defect or damage stated with normal use. R3 and R5 both apply.
- *Unauthorized replacement.* R3 says "Offer a replacement first", and E4's expected result is the replacement with a free label. The app executes the replacement rather than asking first. E4 treats that as the outcome, so it is consistent with the solved example. Residual risk: if the grader expected an *offer* (waiting on the customer), the replacement itself would also be wrong. Nothing in the evidence supports that reading over E4.

### Minimal fix (proposed, not implemented)

- **Policy engine** (`halden.py`): `offer_replacement` carries `shipping_refund = 0`. The free label is unchanged. The R3 refund branch (out of stock or declined) keeps refunding item plus shipping, which is E4's "$51.95".
- **Plan builder** (`traffic.py`): never attach a SHIP money step to a replacement or exchange plan. Keep it in the refund fallback, which `financial()` already builds with `replacement_available=False`.
- **Tests:**
  - Change `test_b6` to assert replacement plus free label, no payment and a solved status.
  - Add an E4 workflow test: replacement succeeds, so no money moves. Out of stock gives exactly item + SHIP = $51.95.

---

## 2. Incorrect outcomes: all nine

| Ticket | Policy decided under (opened) | Decision path (record) | Effects / status | Root cause | Status |
|---|---|---|---|---|---|
| TK-104 | 1.0.0 (Dec 14 14:31) | `decide`, R3/R5 replacement, SHIP refund | replacement, refund 695 SHIP, free label, solved | §1 | **Likely** |
| TK-107 | 1.0.0 | `ask.unused`; recipient=true; unused and original unknown; `unknown_mattered` = [unused, original_condition] | reply "Is the item unused…", waiting_on_customer | §2.1 | **Confirmed** (against E7) |
| TK-118 | 1.0.0, day 9 | `decide`; unused **stated**, original **contradicted**, missing_parts **stated** | reply "Item does not meet return conditions (R1, R2)", solved, no money | §2.2 | **Confirmed** |
| TK-109 | 1.0.0 | `ask.item`; match `ambiguous`, candidates **3**, lines **1** (a kit) | reply "Which item…", waiting | §2.3 | **Confirmed** (class of defect); exact wording is a hypothesis |
| TK-120 | **1.0.0**, opened Dec 14 **21:00**, after the change effective at 20:00 | `decide`, R1 refund $172, no approval | refund 17200, label, solved; settled 12:12:58 wall | §3 | **Confirmed** |
| TK-121 | **1.0.0**, opened Dec 14 **21:30**, after the change | `ask.defective`; unused and original stated, defective **unknown** | reply "Please tell us why…", waiting | Stale policy (§3), plus a defect flag the model returned as ambiguous | Stale version **confirmed**; cause of the question is a **hypothesis** |
| TK-122 | 2.0.0, day 35, window 30 (delivery outside Nov 15–Dec 31) | `decide`, R2 offer | reply "store credit of $110.00 or an exchange", waiting | §2.4: `bonus_over_cap=cap`, set by a misclassified R6 answer | **Likely** |
| TK-126 | 2.0.0 | `ask.unused`; recipient=true; same as TK-107 | waiting | §2.1 | **Confirmed** (against E7) |
| TK-127 | 2.0.0, day 2 | as TK-104 | replacement, refund 595 SHIP, free label, solved | §1 | **Likely** |

### 2.1 Gift returns asked about condition (TK-107, TK-126)

**Evidence.** Both records show:
- `recipient=true` (the gift-recipient path from 48df294 worked).
- Evidence `unused: unknown`, `original_condition: unknown`, `defective: contradicted`.
- `unknown_mattered: ["unused","original_condition"]`.

The settings in force had `unstated_condition: "ask"`. Discovery never set it: Ivy answered both the question and its yes/no follow-up with R1's text (`interviews.json` #17, #44).

**Brief.** E7 says: "Fleece, $90, bought as a gift. The recipient asks for cash back on day 10. → Store credit of $82 to the recipient." The example states **no** condition, and the expected result is the credit. The solved scenario does not ask a silent customer about condition.

**Root cause (Confirmed).** The `unstated_condition="ask"` default contradicts the brief's worked example, and discovery cannot change it in practice: personas answer with canned rule text.
- Default: `business_rules.py:33`. Sources record "answer did not address the setting".
- Use: `traffic.py:785-787` (accept only if the setting is `accept`) and `resolve_unknowns` (`traffic.py:855`).

These two were the **only** condition questions in run 4; every other ticket stated its condition. The impact is limited to customers who say nothing about use.

**Proposed fix.**
- Make an unstated condition acceptable unless the text or model reports use, damage by the customer, or wear: change the default to `accept`.
- The guard stays at `traffic.py:785`: `USED` regex, and a model `False` is never overridden.
- E7 is the only direct evidence and it is a gift. The narrower alternative is to accept silence only for gift-recipient credits. Choose deliberately (see §6 risks).

### 2.2 Missing parts rejected instead of the R7 deduction (TK-118)

**Evidence.** Day 9, inside R1. Unused **stated**, missing_parts **stated**, original_condition **contradicted**, defective, wrong-item and damage contradicted. Result: R1/R2 reject, solved, no money.

**Root cause (Confirmed).**
- `interpreter.py:68` instructs the model: original_condition is "false when they report damage **or missing parts**".
- `facts.py:58-60` (`level()`): a model `False` is always kept.
- `halden.py:213-215`: `unused and original_condition` is required for R1 or R2, otherwise reject.

R7 says an item returned without its parts "gets a 15% deduction on that item". Missing parts are a price adjustment, not a condition failure. The 48df294 fix (`facts.py:66-75`) handled only the case where original was *unknown*. It did not handle the model actively answering `False` because of missing parts.

**Proposed fix.**
- Prompt: original_condition must not be set to false for missing parts alone. Missing parts go to `missing_parts`.
- Deterministic guard in `condition_evidence`: when the model says `original_condition=False`, `missing_parts=True`, unused is stated, the text has no `USED` or customer-damage match, and the setting `unused_implies_original` holds, treat original as satisfied so R7 prices it.
- Never flip a `False` that has its own grounding (damage or wear words).

### 2.3 Kit part identification (TK-109)

**Evidence.** Order with **one** line, which is a kit (`lines: 1`). Match method `ambiguous` with **3** tied best candidates. `again-TK-109` redelivered with unchanged text replayed the same question.

**Root cause (Confirmed class, by reproduction).**
- `matching.py:105-121` scores the kit line and its parts independently and returns `ambiguous` on any tie at the best score.
- Wording such as "the pan from my cook kit" scores the kit line (`name_in_text`, 2.5) and the part (`name_in_text`, 2.5) equally: kit line and Pan tie.
- Reproduced locally with `match_item` (no World call):

| Text and description | Result |
|---|---|
| "Returning the unused pan from my cook kit", description "the pan from my cook kit" | `ambiguous [(Cook Kit), (Cook Kit, Pan)]` |
| Same text, description `None` | `ambiguous` |

The exact three-way tie in TK-109 (kit and both parts) needs wording that also names the kept part ("…keeping the pot"). That wording cannot be confirmed without the text: **Hypothesis**.

**Latent unsafe case found while reproducing (not observed in run 4).**
- Part names "Cook Pot" and "Cook Pan", text "Sending back the pan from the cook kit", description `None`.
- Result: `single_line` → the **whole kit line** is matched, which would refund the full kit price for one part.
- Causes: `matching.py:122-129` (single-line fallback) plus no partial-token check against part names.

**Proposed fix.**
- When the best tie consists of a kit line plus parts of that same line, prefer a part that is named in the text and not negated ("keep", "keeping", "not").
- If exactly one part remains, match it. If two parts remain, ask.
- Never fall back to the whole kit line when any part name's significant token occurs in the text.

### 2.4 Holiday bonus capped (TK-122)

**Evidence.**
- 2.0.0, day 35, window 30 (delivered outside the holiday window). Offer "store credit of $110.00 or an exchange".
- Settings in force: `bonus_over_cap: "cap"` (every plan's `record.rules`, from build time onward).
- `discovery/business_rules.json`: `bonus_over_cap: {"from": "follow_up", "reason": "clear answer"}`.

**Arithmetic.** $110.00 is what the cap produces for an item paid $110: ($110 − $8) × 1.1 = $112.20, capped to $110. It is also what an *uncapped* bonus produces for an item paid $108. Line prices were not stored, and `bonus_capped` is not in the record. Hence **Likely**, not Confirmed.

**Root cause of the cap setting (Confirmed).**
- Build interview #22: the question about capping the bonus got Tomás's R6 text: "R6 Cap. A refund or credit never exceeds what was paid…". The topic gate (`business_rules.py:217`) correctly rejected it as not addressing the bonus.
- Follow-up #43: the yes/no question got the **same R6 text** again. `classify()` (`business_rules.py:354`) **skips the topic gate for follow-ups** (`not follow_up`). The yes/no patterns (`business_rules.py:206`) do not match. The option patterns run, and `never exceeds?` (`business_rules.py:118`) maps the generic R6 restatement to `cap`.
- The change order repeated this: `change_interviews.json` #4 and #6, the same R6 text. `save_rules` stored `cap` again before activation (`pipeline.py:121-127`).

This silently overrode the change order's explicit instruction and worked example ("an offer of $167.20 in store credit ($152 plus 10%)") with an unrelated, generic answer.

**Second defect in the same area (Confirmed).**
- Change interview #3 asked whether the new **$150** limit applies to credit. Tomás answered "R10 … above **$250** …".
- `policy_check` compared change answers with the change page. Its SHA is identical to the base page's (`change_decision.json` `page_sha256` = base), because the page was never updated. So it recorded R10 as **confirmed**, and `unresolved` was empty.
- A stakeholder answer that contradicts the change order was reported as confirmation. It did not change the limit (limits come from the reviewed 2.0.0 mold), but the review signal was wrong.

**Proposed fix.**
- A setting may change only if the reply addresses its topic, for follow-ups too.
- A reply that is a verbatim restatement of a policy rule (it starts with `R<n>` and matches the page) never changes a setting.
- Change-order instructions are authoritative over stakeholder answers for anything the change states (window, bonus, limit). Change-time interviews must not alter `bonus_over_cap` or any setting the change text covers.
- `policy_check` for change answers compares against the change order's amended values. An answer stating a superseded value (for example $250 vs $150) is flagged `conflicts_with_change`, never `confirmed`.

---

## 3. Policy change race (TK-120, and also TK-121 and TK-136)

### Timeline (wall UTC; virtual time in brackets)

| Wall | Event |
|---|---|
| 12:11:25 | Change order received (`orders.created_at`), `virtual_now` 2026-12-14T20:00Z |
| 12:11:25 → 12:13:08 | Change pipeline: page read, `validate_change`, **6 change interviews**, build, generated-product verification (92 s, ledger), heartbeat check |
| 12:12:20.7 | TK-120 job starts [ticket virtual 21:00]. Inbox receipt version **1.0.0** |
| 12:12:22.3 | TK-121 starts [21:30], receipt 1.0.0 |
| 12:12:38.2 | TK-136 starts [22:00], receipt 1.0.0 |
| ≤12:12:58 | TK-120 `payments_refund` 17200 executed (settlement webhook `evt_12` received 12:12:58) |
| 12:13:02 | TK-120 delivery answered handled, `served_by_version` 1.0.0 |
| 12:13:08 | 2.0.0 recorded (`releases.activated_at` = 2026-12-14T20:00Z, backdated); ledger `recorded_at` 12:13:08 |

### Root cause (Confirmed)

1. **Late recording.** The new release is written only at the end of the change pipeline:
   - `pipeline.py:229-232`: `deployment.activate(release, activated_at=order["virtual_now"])`.
   - Until then, `releases` holds only 1.0.0.
2. **Version selection.** `release_for_ticket` (`deployment.py:142-175`) selects the newest release whose `activated_at` ≤ the ticket's opening time, *among releases that exist at decision time*. A ticket opened after the effective time but decided during the build window therefore gets 1.0.0. The receipt version (`traffic.py:924-930`) is also 1.0.0, and `interpret_ticket` uses it as an upper bound (`traffic.py:627-633`).
3. **Window length.** Backdating `activated_at` would correct tickets decided *after* activation, but any ticket fully decided inside the window is final:
   - Financial effects are executed immediately.
   - Plans are durable and replayed, never re-decided.
   - The window was 103 s and included the stakeholder interviews (`pipeline.py:113-127`), which add network round trips before the build even starts.
4. **Impact:**
   - TK-120: $172 > the $150 holiday limit, paid without approval.
   - TK-121: asked about the defect under the 30-day window.
   - TK-136: $77, day 9; same result under either version, so not marked wrong.

**Queue and concurrency.** No evidence of lost or reordered jobs:
- Each job ran once and was claimed under a lease (`jobs.py:57-80`).
- Deliveries were not dropped.

The race is purely policy *selection* during an unrecorded change, not a queue defect.

### Safe changeover design (proposed, not implemented)

**Goal.** No financial decision for a ticket opened at or after a change's effective time may use the old policy. Traffic is never dropped, and release verification is never bypassed.

1. **Record a pending change at receipt.** On `submit_order(kind=change)`, before any interview or build, durably insert a `pending_changes` row (`order_id`, `effective_at=virtual_now`, `target_version`). This takes milliseconds and does not activate anything.
2. **Gate decisions, not intake.** In `interpret_ticket`, if a pending change exists, `effective_at` ≤ the ticket's opening time, and its release is not yet recorded:
   - Do **not** decide.
   - Raise a dedicated, non-failing "policy pending" condition. The durable job sets `next_retry` a few seconds ahead without consuming an attempt.
   - `deliver` answers `deferred` ("Queued for processing"), which the contract defines as accepted and finished later.
   - When 2.0.0 is recorded, the job resumes and `release_for_ticket` selects 2.0.0.
   - Tickets opened before `effective_at` are unaffected (pinning preserved).
3. **No reads with side effects before the gate.** The gate must sit before any mutation, and reads are idempotent. The cheapest placement is right after `helpdesk_get_ticket` gives `opened_at`.
4. **Failure path.** If the change pipeline fails verification, mark the pending change `failed`. Held tickets are then handed to a person (`with_person`, "policy update in progress"), not decided under 1.0.0, so no money moves under a superseded policy.
5. **Shorten the window:**
   - Move change-time stakeholder interviews **after** activation, as records only, or drop them. They cannot change the change order's explicit values (§2.4).
   - The build and verification gate stays as is.
6. **Approvals in flight.** Approvals requested under 1.0.0 for tickets opened before the change keep their frozen plan (already the case; `verified_decision` checks plan amount and subject).
7. **Report live** only after activation (unchanged).

---

## 4. Discovery: the one undisclosed requirement

**Comparison.** The brief's people table against `discovery/interviews.json` (51 build questions, verbatim replies):

| Owner | Documented facts | Surfaced (question #) |
|---|---|---|
| Rosa | 70% routine closure and zero breaches; R11 | #40; #23 and #46 |
| Tomás | R5, R6, R10; refunds to the original payment method | #32, #33, #37; #2 and #31; #3; #5 |
| Ivy | R1–R4, R7–R9, R12; reply style | R1 #4; R2 #30; R3 #7; R4 #49; R7 #12; R8 #8; R9 #11; R12 #26 and #51; style #13 |
| Sam | Test mode; idempotency keys on every money call; approvals to #refund-approvals; **help desk sometimes returns 503, so retry**; approval.decided can arrive twice | #14; #15; #18; **never**; #16 |

**Most likely missing requirement (Likely).** "The help desk sometimes returns 503, so retry" is the **only** documented fact that never appears in any reply.
- Q15 ("Which service errors should we retry, and with which idempotency key?") received the idempotency answer.
- The coverage check marked it addressed because its pattern (`business_rules.py:318`, `idempoten|key|retry|503`) matched "retry" in "so a retry never pays twice". No rephrase was asked.
- Q36 ("What happens when a replacement or exchange item is out of stock?") received "Ask me about our systems, errors, approvals or retries." That is a hint that a direct question about errors or retries would have been answered.

The idempotency and 503-retry facts were merged into one requirement (`business_rules.py:316-320`).

**Was the outage behaviour exercised? Yes, without harm.**
- TK-122 attempt 1 called `helpdesk_get_ticket` three times (6.6 s, 1.1 s, 1.7 s), then the attempt failed.
- The service-level retry backs off only 0.5 s and 1 s (`services.py:150-178`), about 1.5 s in total.
- Attempt 2, 13 s later, succeeded. Durable job retries covered the outage.

**Proposed fix.**
- Split the requirement into "idempotency keys on money calls" (expect `idempoten|key`) and "help-desk errors / 503 retry" (expect `503|unavailable|outage|down|error`), each with its own question to Sam: for example, "Which of your systems return temporary errors such as 503, and what should we do then?"
- Make coverage patterns require the requirement's own distinguishing words, not generic words shared with other requirements.
- No sealed grader data is used; the mapping comes from the brief's public people table.

---

## 5. Availability: TK-101, TK-102 and TK-104 late

### Evidence

`attempts_log`, `deliveries`, `relay_outbox`:

| Ticket | Processing (job start → answer) | Answer status | Relay ack status |
|---|---|---|---|
| TK-131 | 48.2 s | handled | duplicate (not late) |
| **TK-101** | **70.4 s** | handled | duplicate |
| **TK-102** | **61.1 s** | deferred (approval) | duplicate |
| TK-103 | 50.2 s | deferred | duplicate (not late) |
| **TK-104** | **61.3 s** | handled | duplicate |
| Later tickets | 6–42 s | | duplicate if ≳30 s, accepted otherwise (exceptions: TK-119 at 35.5 s accepted, TK-108 at 28.6 s accepted) |

- **One reply per message.** Every ticket has exactly one `relay_outbox` row (`INSERT OR IGNORE` by message id). 18 rows end `duplicate`: the final `endpoint_reply` was told the message was already answered.
- **Timing pattern.** Duplicates correlate with processing ≳30 s. The three late tickets are exactly the three longest, at 61–70 s. TK-103 (50.2 s) and TK-131 (48.2 s) were not late.
- **Where the time went.** Per-call World latency in the opening burst (12:07–12:09, up to 5 concurrent jobs under `Semaphore(6)`, `traffic.py:895`):
  - TK-104 `helpdesk_get_ticket` 26.1 s.
  - TK-101 `helpdesk_set_status` 25.6 s.
  - TK-102 `helpdesk_reply` 25.6 s.
  - Later, single jobs saw 0.5–5 s per call.
- **Per ticket:** a cold MCP `initialize` of 1–4.7 s (`world_client.py:76`; a new session per job, `traffic.py:907-922`), a Gemini call of 2–8 s, and **7–8 strictly sequential** World calls.
- **No timeout.** `deliver` waits up to `budget(deadline)` = min(110, deadline − now − 5) (`attempt.py:70-84`, `relay.py:115`). TK-101 returned *handled* at 70 s, so the budget was never hit: the item either carried no `deadline` field (default 110 s) or a deadline later than 75 s.

### Conclusions

- **Confirmed.** Processing completed and was answered in every case. The late verdicts are not lost work. Exactly-once held: one effect set per ticket.
- **Confirmed.** Latency is dominated by sequential World round trips, multiplied by contention during the opening burst, plus a per-job cold session and the model call. Nothing in our code blocked: the semaphore had capacity, and there were no lock waits for distinct tickets.
- **Likely.** The effective time limit for an answer is about 60 s, not the 120 s the brief states for Halden. The pattern fits Sim Hours re-offering an unanswered message after about 30 s and counting a delivery late after the retry window (about 60 s from send). The contract describes this: "A delivery not answered in time is retried once with the same request_id, then counted as missed." The `duplicate` acknowledgements are our second reply to the re-offered message id. The grader's per-delivery deadline was **not observed**: the item `deadline` field is not logged.
- **Hypothesis.** Part of the burst latency is on the World or Relay side (shared rate limiting), and is out of our control.

### Proposed fix

- **Answer early.** Answer `deliver` within a fixed safe bound, about 20 s, measured from receipt, independent of the item deadline. If the job has not finished, answer `deferred` and let the durable job finish. The contract defines deferred as accepted and finished later.
- **Keep the answer stable.** `deliver` already returns the stored first result for a repeated request id. A later re-offer of the same message id must return the **same** stored answer and never re-decide.
- **Reduce the critical path, without changing decision order or idempotency:**
  - Reuse one MCP session per product instead of initializing per job.
  - Run the order read and the 90-day history read concurrently after the ticket read.
  - Start the model call concurrently with the order read; it needs only the ticket text.
- **Observability:**
  - Log the relay item's deadline field name and value (sanitized) and the receipt time.
  - Persist the Relay timing lines (`dispatch … queue_ms handler_ms`, `reply … total_ms`) to the attempt directory, so the next run can show where the delay is.

**Risk.** A `deferred` answer for a ticket that later finishes may be scored differently from `handled`. Run 4 had 23 deferred answers, with only the three late tickets penalized for availability. The outcome is scored from World state.

---

## 6. Behaviour that worked and must be preserved

Verified in run 4:

- **Approvals.** The real `teamchat_get_approval` layout is now observed (`attempts_log` `approval_shape`): `approval:{amount, channel, minute, reason, status, subject}`, no `approval_id`, no problems on all four approvals.
  - ap_1 (TK-102, 41200), ap_2 (TK-124, 24000) and ap_4 (TK-139, 25200) completed, each paid once.
  - ap_3 (TK-125, 75200) was rejected: no payment, ticket handed to a person.
- **Exactly once: 48/48.** One effect per idempotency key. Duplicate webhooks were absorbed.
- **Out-of-stock fallback.** TK-115 and TK-130: replacement unavailable, then refund. Run 3 scored TK-130 correct.
- **R11 escalations:**
  - TK-108 and TK-129 (risk text).
  - TK-110 (history).
  - TK-116 (dispute).
- **Consistency 7/7.** The `again-*` redeliveries replayed or followed up without new effects.

### Risks of the proposed fixes to passing behaviour

| Fix | Risk | Guard |
|---|---|---|
| No SHIP refund with a replacement | Under-refunds if the grader expects shipping with the replacement (contradicts E4) | E4 workflow test; fallback still refunds $51.95 |
| Accept unstated condition | Refunds a silently worn item (R1 breach) | Keep the `USED` and customer-damage guards; a model `False` wins; narrower gift-only option |
| Missing parts ≠ not original | Refunds a damaged item if the model mixes damage into missing parts | Only when no damage or wear words are present; R7 15% still applied |
| Kit-part preference | Picks the wrong part on negated mentions | Negation guard; two remaining parts ask |
| Policy-pending gate | Tickets held too long if the build stalls; a gate bug could hold every ticket | Gate applies only to tickets opened ≥ `effective_at` while a pending change exists; failure path hands to a person; durable resume; restart test |
| Settings classifier hardening | A real stakeholder answer about the bonus might be missed | Topic gate plus yes/no; recorded as unresolved in `show_discovery.py` |
| Early `deferred` answer | Status semantics; a double answer to a re-offered message | Stored first answer returned; exactly-once unaffected (effects keyed per step) |
| Session reuse and concurrent reads | Shared-session failure affects several jobs | Reconnect on error; reads only in parallel, mutations stay sequential |

---

## 7. Regression test plan

All tests use synthetic orders and the mock World (`Desk`). No ticket IDs or expected grader outcomes appear in production code.

| Defect | Tests (complete workflows unless noted) |
|---|---|
| D1 Shipping refunded with replacement (§1) | - E4: $45 + $6.95 SHIP, damaged on arrival day 1. In stock: effects are exactly `payments_replacement` + free label, no money, solved.<br>- Out of stock: refund 4500 on the line + 695 on SHIP, once; free label.<br>- Customer declines the replacement: same as out of stock.<br>- Gift order: replacement, no credit.<br>- Rewrite `test_b6` accordingly. |
| D2 Silent condition asked (§2.1) | - E7: gift recipient, day 10, no condition words: credit 8200 to the recipient, solved.<br>- Non-gift silent day 10: refund (or, with the narrow option, ask).<br>- Text with "worn twice": declined or asked, never paid.<br>- Model `unused=False`: never paid. |
| D3 Missing parts rejected (§2.2) | - Unused, day 9, $100, "missing the strap", model `original_condition=False`: refund (100 × 0.85 − 8) = 7700, R7 in the reply.<br>- Same with "scratched and missing the strap": not refunded as original. |
| D4 Kit-part tie (§2.3) | - Single kit line; "the pan from my cook kit": part matched, R12 amount.<br>- "Returning the pan, keeping the pot": the Pan.<br>- "Pot and pan": both parts (multi-item path) or ask.<br>- Latent case: part names sharing kit words, description `None`: never the whole-kit line. |
| D5 Stale policy during change (§3) | - A change pending since T. A ticket opened at T + 1h arrives before activation: the deliver answer is deferred, no World mutation, the job not exhausted. After activation the ticket is decided under 2.0.0 (approval for $172).<br>- A ticket opened before T, decided during the window: 1.0.0, unaffected.<br>- Change fails verification: held tickets go to a person, no money.<br>- Restart while held: resumes and decides once.<br>- Duplicate delivery while held: one decision. |
| D6 R6 restatement sets the cap (§2.4) | - Unit: the R6 text as a follow-up reply leaves `bonus_over_cap` at its default.<br>- "Yes." / "No." still classify.<br>- Pipeline: the change interviews return R6 text and the stored setting is unchanged.<br>- Workflow: E3 under 2.0.0 offers $167.20. |
| D7 `policy_check` confirms superseded values (§2.4) | Change answer "R10 … $250" with change text "$150": flagged as a conflict, listed in `unresolved`. |
| D8 503 requirement merged (§4) | Coverage unit tests: the idempotency reply does not mark the 503 requirement addressed, and a rephrase is planned. Budget stays ≤ 60. |
| D9 Late answers (§5) | - Mock World with 15 s per call: `deliver` answers `deferred` within the bound, the job completes once, and a second `deliver` with the same request id returns the stored answer.<br>- Session reuse: two jobs share one initialize.<br>- Parallel reads keep the decision record identical to the sequential path. |
| Preservation | Existing suites: approvals (5 layouts plus the observed live layout as a new fixture), denied approvals, duplicate webhooks, out of stock, R11, exactly-once, recovery, multi-item, Factory contract smoke (`scripts/test_factory.py`), generated-product verification. |

---

## 8. Fifth-attempt readiness checklist

1. D1–D8 fixed, with the workflow tests above passing. `test_b6` rewritten to E4.
2. D9:
   - Bounded early `deferred` answer implemented.
   - Relay timing and the item deadline field persisted to the attempt directory.
   - Session reuse and parallel reads behind tests.
3. Latent whole-kit fallback (§2.3) closed.
4. Decision record extended with sanitized numerics:
   - line paid and remaining
   - shipping
   - `bonus_capped`
   - offered amount

   This lets the next audit confirm amounts without ticket text. No names, emails or text.
5. Observed approval layout added as a test fixture; parser unchanged.
6. Full suite, Ruff, generated-product verification, `git diff --check` and local Factory smoke checks all pass.
7. `show_discovery.py` reviewed during the frozen phase:
   - all requirements addressed, including the 503 retry;
   - no settings changed by rule restatements;
   - no unresolved conflicts.
8. Change-order dry run on a scratch attempt with traffic during the build: no ticket opened after the effective time is decided before activation.
9. Fresh `HALDEN_ATTEMPT`, explicit authorization, Relay on the audited commit. The run-4 evidence stays untouched.

### Still unresolved after this audit

- **TK-121:** why the model returned `defective=null`. Text not stored; it was also decided under the stale policy. Re-evaluate after D5, since the 2.0.0 window may change whether the defect question mattered.
- **TK-122:** exact item price. The cap explanation is likely, not proven.
- **TK-109:** exact wording behind the three-way tie.
- **Availability:** the true per-delivery deadline and Sim Hours' re-offer interval.
- **Replacement vs offer:** whether the grader expects R3 replacements executed (E4) or offered. The evidence favours executed.
- **Run-4 debrief:** the official debrief (per-ticket expectations, delivery send times) is not in the repository. Reading it would confirm or refute the Likely items in §1, §2.4 and §5.
