# Last-attempt readiness

**NO-GO pending integration evidence.** This is an offline audit. The final worktree had no staged product, captured tool catalog or second-run attempt logs. The historical interviews, RESULTS.md and DESIGN.md support the policy and some response shapes. The tests use simulated services. They cannot attribute the 30 exhausted tickets to a single cause or explain zero approvals.

## Before acceptance

1. Use only a separately authorized, ungraded practice environment if available. Verify its phase, role permissions, sample IDs, webhook delivery and reset rules from its own documentation. Test-mode money alone grants no permission. Never reuse prior credentials or mutate graded data for practice.
2. In a frozen order phase, historical evidence supports listing app tools and Factory reads such as view and policy_read. App policy_read previously returned a phase error. Do not assume app calls are permitted. Inspect both catalogs for explicit practice permissions. Preflight without confirmation checks the app argument names, required fields and mutation keys. Runtime also validates full payloads. Neither check establishes output compatibility.
3. In authorized practice only, record sanitized field names, types, result codes, timings and replay flags. Verify the MCP structured or JSON text result, outer ok, data.status, data.response, ticket metadata and text, order line mapping, integer balances, parts, gift and dispute flags, and 90-day count. Confirm successful payment receipts, label fee accounting and ticket closure against independent reads. Check actual model extraction.
4. Run the cases below on separate practice tickets. Replay each delivery and approval event. Verify one remote effect per intended step, including after a lost reply. Confirm same-key retries on a transient 503. Do not inject failures into a live graded environment.
5. Check actual queue, handler and reply times against the Relay deadline. Verify the published SHA, source digest, running Relay heartbeat and version before acceptance. Resolve unexplained retries, partial effects and approval failures first.

| Practice case | Expected result |
|---|---|
| Routine 18,000 cents, no SHIP, within 30 days | Refund 17,200, paid label, signed reply and solved status |
| Gift or elected late credit under base rules | Credit matching customer, same deduction, no cash |
| Eligible defect with verified shipping | Replacement first, separate shipping refund and free label. Explicit stock refusal permits fallback. Missing shipping requires review |
| Base paid 25,800 vs 25,801 cents, ordinary return | Exactly 25,000 proceeds. 25,001 waits for approval with no payment |
| Approval decision | Fetch authoritative ID, subject, cents and decision. Recheck owner, dispute, history and balance. Pay once on approval or hand off on rejection |
| Holiday amendment | Nov 15 through Dec 31 deliveries get 45 days, others 30. Late credit gains 10% after fee. Above 15,000 cents requires approval. Over-cap bonus goes to review. Old plans stay pinned |

## Remaining risks

- No live output schema proof. A successful envelope with an unfamiliar nonempty receipt can still pass without an echoed amount or transaction ID. Verify actual receipts before changing mandatory fields. The approval path assumes approval_id and approved or rejected status. An inner out_of_stock status currently fails closed, while an explicit service error code enables fallback.
- Six workers each reuse one task-owned session per attempt. Three service tries across five worker attempts can reach 15 calls for a repeatedly failing step. A 30-second transport timeout, 85-second worker limit and at most 110 seconds waiting for delivery leave limited recovery time. Background completion cannot change an immutable deferred response.
- Receipt version limits policy selection. Older opening dates may select an older policy while served_by_version reports the receipt release. Confirm that distinction with the contract. Updated policy pages are term-checked and need review for contradictions. The unchanged base page allows only the reviewed amendment.
- Separate tickets for the same line depend on World balance enforcement. A partial payment, label or reply failure needs reconciliation. Confirm remote idempotency across sessions and confirm that labels do not charge the deducted fee twice.
