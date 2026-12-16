# Third attempt: business decision audit

Local, read-only audit. Snapshot of `data/attempts/third/harness.sqlite3` at 22:09 UTC on 2026-12-15, during acceptance (27 tickets processed so far). Nothing was changed: no code, no database writes, no World calls, no Relay restart, no deployment. Release under test: `efd8083` (product `product-7effd714bfd544e1`, run `01a27bb3-0fc3-7529-970c-04704cc81bae`).

Evidence labels used below:

- **Confirmed**: shown directly by stored records or by deterministic code paths.
- **Inferred**: the most likely explanation, but the local evidence cannot prove it (ticket text and model output are not stored).
- **Hypothesis**: plausible, untested; needs evidence or a stakeholder answer.

## 1. Outcome summary (confirmed)

| Outcome | Tickets | Share |
|---|---|---|
| Solved: refund issued (TK-101, $172.00) | 1 | 4% |
| Solved: final sale declined, R4 (TK-133) | 1 | 4% |
| Asked: "Is the item unused and in original condition?" (R1, R2) | 15 | 56% |
| Asked: "Please confirm the item name or SKU." (R1, R12) | 5 | 19% |
| Asked: identity, R9 (TK-106, TK-107) | 2 | 7% |
| Handed to a person, R11 (TK-108, TK-110, TK-116) | 3 | 11% |

- Technical reliability was clean: 28 jobs, all succeeded on the first attempt, zero errors, 41 of 41 Relay replies accepted.
- Money: 1 refund (17,200 cents) and 1 charged label. No credits, replacements, exchanges or approval requests.
- Live response shapes now observed and accepted by the parsers: refund `{ok, refund_id, remaining, status: "pending"}`, label `{ok, label_id, free}`, `refund.settled` webhook `{amount, status, order_id, refund_id}`.
- Routine closure is about 7% against Rosa's target of at least 70%. No evidence of a policy-breaking refund.

## 2. Confirmed defects

### D1. Silence about condition always triggers a question

- **Code path (confirmed).** In `interpret_ticket`, a non-defective, non-final-sale return asks "Is the item unused and in original condition?" whenever the model returns null for `unused` or `original_condition` (`traffic.py`, the `None in (facts.unused, facts.original_condition)` branch). All 15 tickets in this group stopped at exactly that branch, after order and history reads succeeded.
- **Prompt asymmetry (confirmed).** The prompt tells the model "Return false for no mention, null for ambiguous evidence" only for the risk, defect, damage, missing-parts and replacement fields. For `unused` and `original_condition` it falls back to "Use null when a fact is unknown". So a customer who doesn't explicitly describe the item's condition always gets the question.
- **Not model-specific (confirmed).** 13 of the 15 came from the primary model and 2 from the fallback.
- **Cause in the customers' text (inferred).** Many of these messages probably implied the condition ("never worn", "still has tags", "wrong size, sending it back") or didn't mention it at all. Which applies can't be checked: ticket text and extracted facts are not stored.

### D2. Questions are effectively terminal in this scenario

- **Confirmed.** The Phase 2 brief lists only three event types: `ticket.created`, `approval.decided` and `refund.settled`. `deliver()` rejects any other kind, and nothing re-processes a ticket after the customer replies.
- **Effect.** Every "waiting on customer" outcome is final within the simulation. A question is only the right answer when the policy truly requires information the ticket cannot supply.

### D3. Questions are asked even when the answer cannot change the decision

- **Confirmed.** The condition question is asked before the policy evaluation runs. For a non-defective return after day 60, the outcome is the same rejection (R2) whether or not the item is unused, so the question adds nothing.
- **Whether it happened this run (unknown).** Delivery dates aren't stored with the plans.

### D4. Item matching requires exact equality

- **Confirmed.** `match_lines` accepts a line only if the model's `item_description` equals the line's name, SKU or line ID exactly (ignoring case). The description must also appear verbatim in the ticket text.
- **Single-line orders.** These match only when the model returned no description at all. A near-miss such as "jacket" against "Rain Jacket" produces "Please confirm the item name or SKU" even when only one item line exists.
- **This run (confirmed).** 5 tickets stopped there; 3 of the 5 came from the fallback model (small sample).

### D5. Gift recipients can never be served (confirmed code path; real-world impact is a hypothesis)

- **Confirmed.** When the ticket's customer differs from the order's customer, the ticket is asked to "confirm your order number and matching email". This rule comes from DESIGN.md: "Match ticket customer to order owner even for gifts."
- **Conflict.** R8 ("A gift recipient gets store credit only") implies the recipient is usually not the purchaser. R9 accepts an order number *or* a matching email, so a recipient quoting a valid order number may already be identified.
- **TK-107 hit this branch.** Whether it was a gift recipient is unknown.

### D6. Decisions are not explainable from local evidence

- **Confirmed.** The database keeps the plan (steps and summary) and model token usage, but not the extracted facts, the matched line, or the reason a branch was taken.
- **Effect.** The 15 condition questions and 5 item questions cannot be traced to a specific missing fact without World access.

## 3. Hypotheses (not established)

- **H1. Late-window tickets can't reach the holiday rules.** The three tickets received under 2.0.0 (TK-120, TK-121, TK-136) all stopped at the condition question, so the holiday window, bonus and $150 limit were never applied. High-value tickets are probably among the 20 asked questions, which would explain why there are no approval requests. Not provable without ticket text.
- **H2. The fallback model copies item names less faithfully.** Based on 3 of 5 item-confirmation tickets; too small a sample.
- **H3. The "deferred" delivery status may be scored differently from "handled".** All questions and handoffs report `deferred`. The contract's intended meaning isn't documented locally.

## 4. Improvement areas

Proposed only. None of this has been implemented.

### 4.1 Condition interpretation

Replace the null/true/false booleans for `unused` and `original_condition` with an explicit evidence level, plus a short verbatim quote span:

| Level | Example message | Proposed handling |
|---|---|---|
| `stated` | "never worn, tags still on" | Eligible under R1/R2 |
| `implied` | "ordered the wrong size, sending it back unopened" | Needs a business decision (see section 5) |
| `contradicted` | "wore it twice on a hike" | Not R1/R2 eligible; evaluate defect rules only |
| `unknown` | "I want to return my order" | Ask, but only if the answer could change the outcome |

- **Implied is not assumed.** Unknown eligibility facts are never treated as true. `implied` is a separate, auditable level whose acceptance is a business choice.
- **Ask only when it matters.** Evaluate the policy under both possible answers. If both give the same outcome (for example after day 60, or a defect claim), decide without asking.
- **Validate quotes.** Each quote must appear verbatim in the ticket text, otherwise the level drops to `unknown`. This guards against invented facts.

### 4.2 Item matching

Proposed order of match methods, each recorded in the decision record:

1. **Exact:** line ID, SKU or name, ignoring case (current behaviour).
2. **Normalized:** remove punctuation, collapse whitespace and treat singular and plural as the same, then compare names and SKUs.
3. **Contained or token match:** all significant words of the description appear in exactly one line name ("jacket" against "Rain Jacket").
4. **Single item line:** if the order has one non-SHIP item line and the customer's description doesn't contradict it, use that line.
5. **Semantic match:** only if exactly one line is a clear match and the match is recorded with its evidence. Needs business approval.

Ambiguity rules: two or more candidate lines means ask; a description naming an item not on the order means ask; kit parts must match a named part exactly or normalized. Aliases (for example "tent poles" for a SKU) should come from order data only, never from guesses.

### 4.3 Business-level test cases (expected customer outcomes)

Each case should assert the reply, the status and the exact payments, not just that the code ran without errors.

| # | Customer message (abridged) | Order facts | Expected outcome |
|---|---|---|---|
| B1 | "Wrong size, never worn, tags on. Refund please." | $180, day 12 | Refund 17,200; charged label; solved |
| B2 | "Doesn't fit, want my money back." | $180, day 12 | Depends on the business decision on implied condition: either refund or one question |
| B3 | "I wore it on two hikes and it's not for me." | $180, day 12 | Decline R1 (used); solved, no payment |
| B4 | "Returning the jacket" (order line "Rain Jacket") | single line | Matched without a question |
| B5 | "Returning the jacket" (two jackets on the order) | two lines | Ask which item |
| B6 | "Zipper broke on first use" | defect, day 100, SHIP 695 | Replacement first, free label, refund 695 shipping; solved |
| B7 | Same as B6, replacement out of stock | defect | Refund item and shipping, free label |
| B8 | "This was a gift, can I return it?" (recipient quotes order number) | gift order | Store credit to the agreed customer ID (see section 5) |
| B9 | "Unused, returning on day 75" | non-defect | Decline R2 without asking about condition |
| B10 | "I'll call my lawyer" | any | Hand to a person, no payment |
| B11 | "Never used" with an open dispute on the order | dispute | Hand to a person |
| B12 | "Unused, original box" (kit part "Tent poles") | kit | Kit-part refund per R12 formula |

### 4.4 Approval coverage (end to end)

| # | Scenario | Expected |
|---|---|---|
| A1 | Base policy, unused $258.00 refund, day 10 | Exactly $250.00 refund, no approval (limit is inclusive) |
| A2 | Base policy, unused $258.01, day 10 | Approval request for 25,001; no payment; ticket stays open |
| A3 | A2 then `approval.decided` approved, with a duplicate webhook | One refund of 25,001, label, reply, solved |
| A4 | A2 then rejected | No payment; handed to a person with an R10 reply |
| A5 | A2, then a dispute opens before approval | Hand to a person, no payment |
| A6 | Late credit above the limit (gift, day 45) | Approval for the credit amount, then credit to the agreed customer |
| A7 | Defect refund of $245 plus $6.95 SHIP | Approval for 25,195 under the current combined-amount rule (rule needs confirmation, section 5) |

### 4.5 Policy change coverage (base vs holiday on the same message)

| # | Message and facts | Base 1.0.0 | Holiday 2.0.0 |
|---|---|---|---|
| P1 | Unused, delivered Nov 20, opened day 40 | Offer credit or exchange (R2) | Refund (45-day window) |
| P2 | Unused, delivered Nov 10, opened day 40 | Offer credit or exchange | Offer credit or exchange (outside holiday dates) |
| P3 | Late credit $80, day 50 | Credit $72.00 | Credit $79.20 (10% after the label fee) |
| P4 | Unused $200 refund, day 10 | Refund $192.00 directly | Approval required (over $150) |
| P5 | Late credit where the bonus exceeds what was paid | Credit capped | Current code: hand to a person (rule needs confirmation) |
| P6 | Ticket opened before activation, processed after it | Base policy pinned | Base policy pinned |

### 4.6 Observability: privacy-conscious decision records

For each ticket, store one record containing:

- policy version, prompt version hash, model name;
- the branch taken (for example `ask.condition`, `match.none`, `handoff.dispute`);
- each fact's evidence level (`stated`, `implied`, `contradicted`, `unknown`) without quotes, plus a hash of the ticket text;
- the match method and the number of candidate lines;
- day count and window applied;
- the amounts computed and whether approval was required.

Exclude ticket text, names, emails and free-text model output. With this, every outcome in section 1 could have been explained from local data.

## 5. Stakeholder decisions needed (should have been asked before implementation)

| Question | Who | Why it matters |
|---|---|---|
| Does "unused and original condition" need to be stated explicitly, or may it be accepted when implied (e.g. "never worn", "doesn't fit, sending back")? | Ivy, Rosa | Drove 15 of 27 outcomes |
| When information is missing and customers can't reply in this flow, should we ask, decide conservatively, or hand to a person? | Rosa | Questions are effectively terminal (D2) |
| Can a gift recipient who quotes the order number receive store credit, and to which customer ID? | Tomás, Ivy | R8 vs current owner-match rule (D5) |
| Is R10 judged per single payment, or on item plus shipping combined? | Tomás | Changes approval triggers |
| When the holiday bonus pushes a credit above what was paid, cap it at the paid amount or hand to a person? | Tomás | Current code hands off |
| How close must an item description be to an order line before we act without asking? | Ivy | Drove 5 of 27 outcomes |
| Which reply wording and ticket status should each outcome use (decline, question, handoff)? | Ivy | Consistency and scoring |

## 6. What needs business authorization

**Needs explicit business sign-off before implementation:**

- accepting implied condition (4.1 `implied`);
- semantic or alias item matching (4.2 step 5);
- serving gift recipients who aren't the order owner (D5);
- any change to the R10 combined-amount rule or the bonus-over-cap handling.

**Technical changes that only need code review (no policy change):**

- recording evidence levels and decision records (4.6);
- skipping questions whose answer cannot change the decision (D3);
- normalized and single-line item matching where the policy outcome is unchanged (4.2 steps 2–4);
- the business-level, approval and policy-change test suites (4.3–4.5).

Any change made during an active graded run requires a new verified release. Every change must keep the existing safety rules: no payment without a matched line, verified balances and the approval threshold.

## 7. Incident: approval decision for TK-139 failed (22:17 UTC)

Read-only investigation; nothing was replayed, reset or changed. Running release `398686a` has source digest `b521fdee…`, identical to `src/` at `efd8083`, so the line numbers below apply.

**What happened (confirmed)**

- TK-139 (order HO-139, line L1) was evaluated under policy 2.0.0: a $252.00 refund, over the $150 holiday limit (also over $250). The app requested approval through `teamchat_request_approval`. Response: `{ok: true, approval_id: "ap_1", status: "pending"}`, parsed correctly. It then replied "awaiting approval" and set the ticket to `open`.
- Webhook `approval.decided` arrived with payload keys `approval_id` (`ap_1`), `subject`, `amount` (25200), `decision` (`approved`) and `by`.
- All 5 attempts (22:17:39–22:18:02) failed identically. `teamchat_get_approval` succeeded (1.1–1.4 s), then `KeyError` at `traffic.py:757` in `Traffic.decide`, the line `a["approval_id"] != aid`. The job is exhausted and won't retry; approval `ap_1` stays `pending`.
- **No money moved.** The error occurs before the approval is claimed and before any payment. None of the 4 approved-phase steps (refund 25,200, label, reply, solved) exists in the effects table. The customer's last message from us is "awaiting approval".

**Root cause**

- *Confirmed:* the object returned by `response(get_approval(...), "approval")` has no `approval_id` key. The tests mock `teamchat_get_approval` with a flat `approval_id` field; that shape was never observed live (READINESS listed it as an unverified assumption).
- *Not determinable locally:* the actual field names. The response body isn't stored, and `approval_id` is missing from the diagnostics KeyError allowlist, so the key name is inferred from the line number. Likely candidates: `id` instead of `approval_id`, or `decision` instead of `status` (as in the webhook payload).

**Proposed minimal fix (not implemented)**

1. In `decide()`:
   - read the ID as `approval_id`, falling back to `id`;
   - read the status as `status`, falling back to `decision`, and treat it as unverified if both are present and disagree;
   - turn any missing field into `ValueError("Unverified approval")` instead of `KeyError`.

   The safety checks stay exactly the same: ID, subject, amount and status must all match before any payment, and the owner, dispute, history and balance rechecks still run.
2. Record the sanitized key layout of the `get_approval` response on rejection, and add `approval_id`, `subject`, `amount` and `decision` to the diagnostics KeyError allowlist, so the next mismatch is self-explaining.
3. Optional cross-check: require the webhook's `approval_id`, `amount` and `decision` to agree with the World record.

**Regression tests (not implemented)**

- `get_approval` returning `{approval: {id, subject, amount, status: "approved"}}` and a flat `{id, ...}` with `decision: "approved"`: exactly one refund of the approved amount, then label, reply, solved, and the approval marked completed; a duplicate webhook pays nothing more.
- A response missing the ID, subject or amount, or with `status` and `decision` disagreeing: `ValueError`, no payment, approval stays pending.
- Webhook replay after a fixed deployment resumes from the saved plan with the original idempotency keys.

**Live-run recovery:** none possible within the current authorization. A fix needs a new verified release, and then either a re-delivered webhook or an authorized manual replay. Leave the evidence untouched for the final audit.
