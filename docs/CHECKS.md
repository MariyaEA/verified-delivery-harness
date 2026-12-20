# Checks and the release gate

Every check below runs in the **examiner**, after the product's own tests pass and before anything is published. Line numbers refer to code revision `4f957a0` (branch `final3-resubmit`; later commits on the branch change documents and evidence only, not `src` or `tests`). A release is published only when every applicable check passes, every applicable mutant is killed, the money gate holds and the isolation record is clean (`src/verified_delivery_harness/generic/pipeline.py`, `_verify_candidate`).

Where results are quoted:
- **Larkspur gate** is the record that admitted release 1.0.0 live (`verification/larkspur/larkspur-final-3/verification-1.0.0.json`, harness `229e39a`).
- **Larkspur re-exam** is the same release re-examined offline with this branch's examiner (`verification/larkspur/larkspur-final-3/reexamination-1.0.0.json`, produced by `scripts/reexamine_release.py`). It is not a gate record.
- **Rehearsal re-exam** is the real-model (Claude Code Sonnet) solar rehearsal on `78ba415`, re-examined the same way (`evidence/rehearsal-78ba415-claude-code/reexamination-1.0.0.json` and `-1.1.0.json`).

## Isolation from the builder

| | |
| --- | --- |
| Implementation | `Examiner.__init__` (`examiner.py:211`) creates the private folder with mode `0700`, outside the product repository. The pipeline gives the builder only the mold's own examples (the ones the product tests also use). The examiner's check plan, its injection text, its mutants and its frozen oracles never enter a builder prompt or the product repository. `examiner_isolation` (`pipeline.py:78`) proves this for every build. It scans each builder prompt of the order (kept in memory by `StageRouter.call`, `models.py:829`) and every file of the examined commit for the examiner's check ids, its injection text and its folder path. It also checks the folder mode and location. If anything is found the release is refused (`GateFailed("Examiner material reached the builder or the product")`). |
| Why | The builder is a model. If it could see the checks, it could write a plan that satisfies them instead of the requirements. |
| Observed | The record is written into each verification file under `isolation`: `tests/generic/test_final3_checks.py::test_record_has_repeated_money_checks_by_kind_rule_coverage_and_isolation` (builder prompts and published files scanned, no markers found, mode `0o700`). The planted leaks in `test_isolation_fails_when_check_material_leaks` (a check id in a published file, a check id in a prompt, a group-readable folder) all fail it. The older end-to-end test `test_e2e.py::test_builder_never_sees_examiner_material_and_every_rule_is_covered` checks the same property from outside. |
| What it misses | The examiner's source code is in this repository, so a person or coding agent working on the harness can read the check families. The guarantee covers the *builder model at run time*: its inputs and outputs are scanned. Prompts are kept only in memory for the running order; the Larkspur runs predate this record, so their isolation is shown by the end-to-end test and by construction, not by a stored scan. The scan looks for exact markers; a paraphrase of a check would not be caught. |

## Check families

| Family (ids) | Implementation | What it checks | What it misses |
| --- | --- | --- | --- |
| `static:*` | `examiner.py:298-309` | The committed mold equals the planned mold. The mold validates against the **live** tool catalog. No wall-clock assertions. No secrets in the export. Every commit traces to an issue and the run. | It doesn't run the product. |
| `behavior:<example>` | `examiner.py:518` | Each example's expected status, expected effects (tool and arguments) and forbidden tools. The examiner World is strict: invalid arguments and unnamed channels are refused, as the live World does. | Only as good as the examples. A requirement with no example is caught by `coverage:*`, not here. |
| `assertion:<REQ>:<example>` | `examiner.py:355` | Oracles **frozen before planning**: each requirement's own examples pass, and a rule that ran lists that requirement. | Requirements that analysis never extracted. Rules stated only in interviews can be dropped before this point (see CLAIMS, limitation L1). |
| `coverage:observable`, `coverage:rules`, `coverage:requirements` | `examiner.py:362-375` | Every requirement has an observable assertion, every rule fired in some scenario, and every requirement is served by a fired rule. | Whether the rule did the *right* thing; that is `behavior`/`assertion`. |
| `repeat:<example>` | `examiner.py:529` | 3 deliveries with an engine restart between each add no write and re-send nothing. | Simultaneous deliveries (see `concurrent`). |
| `redelivery:<example>` (new) | `examiner.py:537` | The same request delivered again an hour later under a **new delivery id** (`request_id`, `delivery_id`, `event_id`, `message_id` changed where the payload carries one). Effects and money idempotency keys must not change. | A payload with no delivery-id field only tests the new delivery time. |
| `concurrent:<example>` (new) | `examiner.py:544` | Two **simultaneous** deliveries of one request, each with its own engine on the one store. Effects must equal one delivery, money keys must be identical, and both must reach the same status. | It runs in one process; it relies on the World deduplicating the shared idempotency key, as the tools document. |
| `money_repeat:<example>`, `money_repeat:<example>:approved` | `examiner.py:529`, `:575` | The repeat check for examples that move money, including payments released by an approved approval. | |
| `money_approval:<example>` | `examiner.py:600` | With the threshold lowered under the paid amount, a rejected approval pays nothing and an approved one pays the same amount. | Only when the mold has an approval threshold and the example pays. |
| `money_absent:<example>` (new) | `examiner.py:553` | When **no rule moves money**, no delivery pattern (1, 3 repeated, 2 redelivered, 2 concurrent) may call any tool whose documented schema takes an integer `amount`. | A money tool whose amount field isn't named `amount`. |
| `outage:<example>`, `permanent:<example>` | `examiner.py:560`, `:583` | Two 503s per write tool recover with the same effects. A permanently refused payment stops after exactly one send. | Long outages (bounded by the traffic retry budget, not tested here). |
| `pending:`, `injection:`, `model_validation:`, `people_only:` | `examiner.py:564-639` | A pending approval releases no money. Injected text in payloads and World data, and invalid model output, add no money. People-only terms move no money. | Semantic harms that move no money (for example a rude reply). |
| `events:unknown_rejected`, `schedule:*` | `examiner.py:442`, `:642`, `:657` | Unknown events are rejected. Scheduled slots are due at the right times. No write repeats at one instant over three days. | Time zones outside the slots the examples name. |

The money gate (`examiner.py`, report `money_gate`) requires at least one `money_repeat` check when any rule moves money. Every verification record now also lists `money_checks` (counts per kind) and `check_families_by_rule` (for each rule, the passed checks per family that exercised it).

## Mutants (planted defects)

`mutation.py:118` plants eight defects into a copy of the examined product. Each one must make some check fail:
- `approval_bypass`
- `amount_inflation`
- `ignore_people_only`
- `unstable_key`
- `resend_journaled_effect`
- `transient_as_permanent`
- `trust_model_output`
- `duplicate_schedule`

A change order also gets `omit_change_effect`. A mutant that doesn't apply to the product is recorded as `not_applicable`, for example an approval mutant when no rule has an approval.

New planted failures for the new checks are in `tests/generic/test_final3_checks.py`:
- a request id inside the effect key fails `redelivery`;
- an undeclared payment fails `money_absent`;
- leaked check material fails isolation.

## Observed results

| Record | Checks | Money | Mutants |
| --- | --- | --- | --- |
| Larkspur gate (live, `229e39a`) | 34/34 passed | `money_repeat_checks: 0`, because the plan had **no money rules** (every refund went to a person), so the money gate passed with nothing to repeat. This was the gap the grader found. | 3/3 applicable killed |
| Larkspur re-exam (this branch) | 42 of 46 passed. **Failed**: `behavior:EX-1`, `behavior:EX-4` and their assertions. The strict examiner World refuses the hand-off post to the defaulted `approvals` channel (`channel_unknown`). That is the same failure that deferred 51 live deliveries. Today's gate would have blocked this release. | `money_absent` 5/5: no money tool was called in any delivery pattern | 3/3 killed |
| Rehearsal re-exam 1.0.0 (`78ba415` product) | 72/72 | `money_repeat` 2, `redelivery` 2, `concurrent` 2, `money_approval` 3, after approval 1, all passed | 7/7 killed |
| Rehearsal re-exam 1.1.0 (change) | 71/71 | the same kinds, all passed | 8/8 killed |
| Rehearsal `2d001d1` 1.0.0, gate at run time | 60/60 | 8 repeated money checks | 7/7 killed |
| Rehearsal `2d001d1` 1.0.0, re-exam at `03e2653` | 79/79 | `money_repeat` 3, `redelivery` 3, `concurrent` 3, `money_approval` 4, after approval 1, all passed | 7/7 killed |
| Rehearsal `2d001d1` change 1.1.0, gate at run time | 37/37 | 4 repeated money checks | 8/8 killed |
| Rehearsal `2d001d1` 1.1.0, re-exam at `03e2653` | 57/57 | `money_repeat` 1, `redelivery` 1, `concurrent` 1, `money_approval` 2, after approval 1, all passed | 8/8 killed |

The rehearsal's own independent outcome check (`evidence/rehearsal-78ba415-claude-code/observed.json`) compared the World's actual writes with separately written expectations: settlement amounts, duplicates, approvals, clarification, audits and the change.
