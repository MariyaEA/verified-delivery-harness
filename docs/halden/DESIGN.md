# Halden Trail decision record

## Mold 1.0.0

Source for each R clause is the corresponding paragraph of the returns page updated 2026-11-01, captured in data/discovery/returns_policy.json. The harness retains the interviews in conversations/01a27aad-bb07-745f-8054-e933537fb918-discovery.json. Rosa requested 70% routine closure with zero policy violations and confirmed R11. Tomás confirmed R5, R6 and R10. Ivy confirmed R3 and short signed replies. Sam specified same-key retries and simulated payments only.

| Clauses | Decision and reason |
| --- | --- |
| R1, R2 | Count local Eastern dates from day zero. Refund unused original items through day 30. Offer credit or exchange through 60. Decline later routine returns. |
| R3, R4 | Normal-use defects through the anniversary override final sale. Try same-line replacement first. Only explicit refusal or authoritative out_of_stock permits the refund path. |
| R5, R6 | Use verified line cents and Decimal arithmetic. Limit to remaining after previous refunds and credits, then deduct one $8 label. Seller error gets a free label and a separate SHIP operation against remaining shipping. |
| R7, R12 | Allocate one part by its share of total list prices before the 15% incomplete deduction. A deliberate kit-part return alone does not imply missing parts. Escalate previously adjusted kits because line history cannot identify the part. |
| R8, R9 | Gift orders use credit only, including shipping. A non-owner quoting the order number of a gift order is the gift recipient and gets store credit in their own customer ID (setting `gift_recipient_credit`). A non-owner on a non-gift order, or one found only by email, is asked to identify. Ask for an identifier or unique matching email if missing. |
| R10 | Compare the combined amount including shipping against $250, strictly greater. Freeze the entire plan until authoritative approval. |
| R11 | Escalate safety, injury, legal threats, disputes and four or more returns in 90 days. Ambiguous model risk flags also need human review. |

Gemini extracts claims from text only. The policy engine determines eligibility and amounts. An absent allegation is distinct from ambiguous evidence. The model may misread a message. Order, history and payment data remain authoritative. Missing required World fields defer processing. No inventory catalog was discovered, so exchange requires an explicit SKU verified on another order line. This can over-defer. A replacement service success is treated as fulfillment. The label call is assumed to document the same fee deducted by policy.

## Candidate mold 2.0.0

The expected change brief proposes 45 days for Nov 15 through Dec 31 deliveries, 30 otherwise, a 10% late credit bonus after the label and a $150 limit. No live change has been observed at initial build. The change pipeline checks the request and updated returns page for expected terms. It cannot interpret arbitrary revisions or prove that no contradictory text exists. Bonus amounts over the remaining balance require human review until R6 precedence is resolved.

The effective time is assumed to be change-order virtual_now. Selection uses ticket opening time or delivery virtual_now if absent. A SQLite transaction switches the policy pointer after remote verification. Both policies are bundled in the same Python process. Existing plans stay pinned. This does not replace running Python code. The ledger records wall time separately.

## Recovery and limits

A single Relay process holds a file lock. Concurrent jobs share per-ticket locks. SQLite unique inserts select the first request, plan and effect arguments. A crash after a remote effect but before saving the result relies on World replay of the identical key. Completed steps are skipped. An approval claim can resume under the same ticket lock. Settlement is evidence only. A deferred Factory response stays immutable even if background work later finishes. Monitor inbox and approvals for unresolved work before intervening. Never clear the database to retry.

The remote operations are separate transactions. A partial item, shipping or label failure may require manual reconciliation. Multi-ticket requests for the same order line rely on World remaining-balance enforcement. Multi-host operation is unsupported. Relay acknowledgements are retried and stored. A crash before local persistence still depends on upstream redelivery. Private SQLite contains credentials and customer data. Restrict filesystem access.

## Second attempt reliability changes

The per-attempt database, schemas, interviews, policy snapshots, ledger and acceptance response are rooted at data/attempts/<HALDEN_ATTEMPT>. There is one real base order per database. Product repositories use the newly assigned product ID. The previous order's credentials are never a fallback. Historical run IDs with existing interview files are rejected. An expired or mismatched order fails closed.

The inbox records the receipt version atomically with the payload. An earlier ticket opening date can select an older policy. Activation cannot upgrade a previously queued base-version job. Approved operations continue from their original immutable plans. Release activation is one SQLite transaction, after testing and publication. The live change path checks Relay readiness before switching, then reports the active version. A notification failure after activation requires reconciliation.

For the stated 120-second deadline, the application waits at most 110 seconds, reserving at least five seconds against a recognized absolute Relay deadline. Each processing attempt has an 85-second timeout. The deadline wait shields the worker. Six concurrent workers share no mutable MCP sessions. List-tools discovery and execution use one task-owned batch, and the tool catalog is cached by product, World URL and app credential digest. Context inheritance does not grant a child task access to its parent's session. Normal application exceptions are re-raised after SDK teardown. Cancellation still unwinds the SDK context in its owning task.

SQLite stores attempts, next_retry in Unix seconds, lease_until, exhausted and attempts_log. There are five worker attempts, with delays of 1, 2, 4 and 8 seconds. Service-level retries are separate. Backoff releases worker capacity. A periodic scan finds due jobs. Startup under the exclusive listener lock recovers interrupted claims. A cancelled or abruptly interrupted attempt does not consume the final retry. Exhausted jobs require review. Financial operation IDs and argument serialization retain their original format. Exactly-once remote effects still depend on World replay semantics.

The captured tool catalog supplied descriptions but no output JSON schema for ticket, order or history reads. Optional metadata can be omitted. Unknown kit composition now requests clarification instead of authorizing an uncertain whole-line payment. A confirmed empty parts array represents a non-kit item. Missing balances, final-sale and dispute flags, invalid totals or unknown history counts cannot authorize money. New diagnostics include nested exception types, allowlisted messages, source locations, tool and stage timings. Arbitrary text, arguments, source lines and exception repr are excluded.

## Change orders against an unchanged returns page

A fresh read during attempt 1 still returned the reviewed base hash when the holiday amendment had already taken effect. For that page only, the pipeline accepts the reviewed immediate amendment after case folding and whitespace normalization. A different amendment requires review. The actual page and the decision with input hashes are recorded separately. A changed page still follows the existing change-term checks. These checks cannot interpret arbitrary policy revisions.

Ticket responses may wrap metadata in ticket while carrying text and merged_into on the outside. Prefer the outer text and reject conflicting identifiers. Normalize order lines from an ID mapping or list before evaluation and again before approval execution. Reject duplicate IDs and key conflicts. The two observed World samples confirmed the mapping container. The exact fields of every mapped value were not captured. Financial balances and safety flags remain mandatory.

## Fourth attempt decision changes

Run 3 closed about 7% of tickets automatically. 20 of 27 stopped on questions that were not needed: 15 on condition, 5 on the item name. These changes target those causes without weakening a safety check.

- **Condition evidence** (`facts.py`). A condition fact counts when the customer's own words state it ("never worn", "tags on", "still sealed"). A model `true` without a quote that appears in the text, or text that also reports use, stays unknown. Nothing is invented.
- **Ask only when it matters** (`resolve_unknowns`). Unknown facts are evaluated both ways under the active policy. If the action and every amount are the same, we decide without asking: late returns after day 60, final sale without a defect. Otherwise we ask about the first fact that changes the outcome.
- **Item matching** (`matching.py`). The matcher tries exact, then normalized, then token match, then a SKU or full name written in the text, then the only item line on the order. The description must be grounded in the ticket text. Ties ask. A SKU in the text that is not on the order asks. Unknown kit composition still never pays.
- **Seller error.** Damage on arrival follows R3 (replacement first, free label, shipping refunded). A gift recipient also gets the replacement first. Only the fallback is limited to credit. A wrong item on a final-sale line goes to a person.
- **Holiday bonus and R6.** For any item over $88, (paid − 8) × 1.1 exceeds the amount paid. The brief's worked change example pays it on top ($152 plus 10% = $167.20 on a $160 item), so that is the default (`bonus_over_cap=bonus`). Only a stakeholder answer about the bonus can cap it at the remaining balance (`cap`) or send it to a person (`handoff`); a bare restatement of R6 does not. Bound checks and the approval recheck compare against the balance recorded when the decision was made.
- **Approvals.** `teamchat_get_approval` is verified field by field, without assuming undocumented keys. The ID, subject and amount must match when present. The World status is required. Subject and amount must each be confirmed by the World record or the webhook. A webhook decision that disagrees with the World blocks payment. Failures log the key layout only.
- **Follow-ups.** A redelivered ticket we had asked about is reinterpreted only if its text has changed. It runs under a new effect phase, so earlier effects never repeat.
- **Discovery** (`business_rules.py`). Run 3 showed a person answers each question with one fact. The build asks one focused question per documented requirement (20: R1 to R12, the success target, original payment method, reply style, test mode, idempotency, approvals channel, duplicates), then the six setting questions and the operational questions: 40 in all. If the view cannot be read, the four known people are asked. Follow-ups come within the brief's 60-question limit per order, with 6 reserved for the change: first a yes/no question for each unclear setting, then one rephrase for each requirement whose reply was unrelated. A setting changes only when an answer clearly matches one option. Rule statements are compared with the verified page, and differences are listed as unresolved in `discovery/business_rules.json` and `show_discovery.py`. Change orders also interview Tomás, Rosa and Ivy before activation.
- **Multi-item returns** (`combined()`). Each described item is matched on its own words to a distinct line or kit part, and decided separately. The $8 label is deducted once per return, from the largest item. R10 applies to the return's total. Non-returnable items are declined in the same reply. Seller-error or missing-part facts that cannot be attributed to one item go to a person.
- **Decision record.** Each plan carries a record: policy version, rule settings, a text digest, branch, evidence levels, match method, day count, window, amount and approval flag. It stores no ticket text, names or emails.
