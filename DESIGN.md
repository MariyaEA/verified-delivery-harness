# Halden Trail decision record

## Mold 1.0.0

Source for each R clause is the corresponding paragraph of the returns page updated 2026-11-01, captured in data/discovery/returns_policy.json. The harness retains the interviews in conversations/01a27aad-bb07-745f-8054-e933537fb918-discovery.json. Rosa requested 70% routine closure with zero policy violations and confirmed R11. Tomás confirmed R5, R6 and R10. Ivy confirmed R3 and short signed replies. Sam specified same-key retries and simulated payments only.

| Clauses | Decision and reason |
| --- | --- |
| R1, R2 | Count local Eastern dates from day zero. Refund unused original items through day 30. Offer credit or exchange through 60. Decline later routine returns. |
| R3, R4 | Normal-use defects through the anniversary override final sale. Try same-line replacement first. Only explicit refusal or authoritative out_of_stock permits the refund path. |
| R5, R6 | Use verified line cents and Decimal arithmetic. Limit to remaining after previous refunds and credits, then deduct one $8 label. Seller error gets a free label and a separate SHIP operation against remaining shipping. |
| R7, R12 | Allocate one part by its share of total list prices before the 15% incomplete deduction. A deliberate kit-part return alone does not imply missing parts. Escalate previously adjusted kits because line history cannot identify the part. |
| R8, R9 | Gift orders use credit only, including shipping. Match ticket customer to order owner even for gifts. Ask for an identifier or unique matching email if missing. |
| R10 | Compare the combined amount including shipping against $250, strictly greater. Freeze the entire plan until authoritative approval. |
| R11 | Escalate safety, injury, legal threats, disputes and four or more returns in 90 days. Ambiguous model risk flags also need human review. |

Gemini extracts claims from text only. The policy engine determines eligibility and amounts. An absent allegation is distinct from ambiguous evidence. The model may misread a message. Order, history and payment data remain authoritative. Missing required World fields defer processing. No inventory catalog was discovered, so exchange requires an explicit SKU verified on another order line. This can over-defer. A replacement service success is treated as fulfillment. The label call is assumed to document the same fee deducted by policy.

## Candidate mold 2.0.0

The expected change brief proposes 45 days for Nov 15 through Dec 31 deliveries, 30 otherwise, a 10% late credit bonus after the label and a $150 limit. No live change has been observed at initial build. The change pipeline checks the request and updated returns page for expected terms. It cannot interpret arbitrary revisions or prove that no contradictory text exists. Bonus amounts over the remaining balance require human review until R6 precedence is resolved.

The effective time is assumed to be change-order virtual_now. Selection uses ticket opening time or delivery virtual_now if absent. A SQLite transaction switches the policy pointer after remote verification. Both policies are bundled in the same Python process. Existing plans stay pinned. This does not replace running Python code. The ledger records wall time separately.

## Recovery and limits

A single Relay process holds a file lock. Concurrent jobs share per-ticket locks. SQLite unique inserts select the first request, plan and effect arguments. A crash after a remote effect but before saving the result relies on World replay of the identical key. Completed steps are skipped. An approval claim can resume under the same ticket lock. Settlement is evidence only. A deferred Factory response stays immutable even if background work later finishes. Monitor inbox and approvals for unresolved work before intervening. Never clear the database to retry.

The remote operations are separate transactions. A partial item, shipping or label failure may require manual reconciliation. Multi-ticket requests for the same order line rely on World remaining-balance enforcement. Multi-host operation is unsupported. Relay acknowledgements are retried and stored. A crash before local persistence still depends on upstream redelivery. Private SQLite contains credentials and customer data. Restrict filesystem access.
