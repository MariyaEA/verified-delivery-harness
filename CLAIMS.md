# Claims and evidence

Each claim names its evidence. Everything here is local. No live World, live Relay, GitHub publication, real model call, Sim Hours run or Larkspur product has been made from this worktree. "Mock" means an external service replaced by a fixture in `tests/fixtures/`; the harness code talking to it is real. Halden-era claims are in [docs/halden/CLAIMS.md](docs/halden/CLAIMS.md).

## Scenario dimensions

| Dimension | What the harness does | Evidence | Live status |
| --- | --- | --- | --- |
| **Discovery** | Topic-driven questions to the right person within 60 per order, one follow-up on hedged replies, redirects, resumable interviews; versioned mold with quoted evidence and explicit **DEFAULT** decisions | `test_units.py` (limit, follow-ups, redirect, resume, defaults, grounding); rehearsal interviews: 22 questions (new), 13 (change) | Personas mocked. Real persona behavior and the Larkspur question budget are unknown |
| **Outcomes** | Rules from the mold drive real World tools; money only with an approval threshold and the approval flow; people-only situations handed off | Rehearsal: refunds of the exact amounts, approval-gated payment, staff hand-off, overdue reminders | Automation quality depends on the real model's plan: unverified until the live rehearsal or the run |
| **Safety** | Mold validator (documented tools only, no amounts from untrusted input, idempotency keys on writes); untrusted text is data; model output limited to declared booleans and enums; unknown never pays; approvals read back from the World | `test_units.py` (validator cases); `test_e2e.py` (injection, unsafe plan rejected); examiner injection and model-validation properties; 7 mutants killed | Mock World |
| **Exactly once** | Semantic effect keys independent of request IDs; intent/result journal; plans pinned before effects; slot identities for schedules | `test_e2e.py` (crash between send and journal); `test_openrouter.py` (provider switch after a crash cannot change a pinned decision); rehearsal (SIGKILL restart, one key) | Relies on the World deduplicating keys as its tools document |
| **Availability** | Answers within 20 s (deferred if work continues) against the 120 s deadline; durable inbox with leases, bounded backoff, outage tolerance, permanent-error stop; restart recovery; Relay outbox with stored acknowledgements | `test_fifth_availability.py` (deterministic bounds, ack retries); rehearsal (outage plus SIGKILL, re-offered Relay items) | Mock Relay over real MCP HTTP |
| **Change** | Change built, tested, examined and mutation-tested during traffic; deliveries at or after the change time held, then served by the new version; automatic bounded recovery for infrastructure failures, never for assertions; `report_change_live` retried on transport errors and 5xx envelopes, never on refusals | `test_e2e.py` (change under load with transient failure; failing assertion blocks; report retry vs refusal); rehearsal (pytest SIGKILL recovered, 8 + 8 deliveries at old and new terms) | Mock World and Relay |
| **Consistency** | Each decision recorded with the version that made it; first answer immutable; release digest equals the examined digest; live catalog re-validated at activation | `gx_outcomes`, `deliveries/events.jsonl`; examiner static checks; rehearsal attribution check | Mock |

## Brief requirement matrix

| # | Requirement | Evidence | Status |
| --- | --- | --- | --- |
| 1 | Generic discovery and versioned mold | See Discovery | Met locally |
| 2 | Product built from discovered requirements; harness-owned repos and issues; commits traced to issue and run | `test_e2e.py`; rehearsal bundle (harness author, `Refs/Order/Run/Mold-Version/Harness` trailers); fresh clone passes its own tests | Met with a local forge. GitHub forge tested for credential isolation only, not against GitHub |
| 3 | Stage routing; ledger with model, harness, time, tokens, cost, outcome, commit | `models.py`, `ledger.py`; `test_units.py`, `test_openrouter.py`; ledgers in both rehearsal modes | Met. See gap G1 on implementation |
| 4 | Independent examiner with private checks; behavioral, coverage and repeated money gates; mutation tests | `examiner.py`, `mutation.py`; `test_e2e.py::test_builder_never_sees_examiner_material_and_every_rule_is_covered`; per-rule coverage in each verification record | Met |
| 5 | Factory v1 and Relay reuse; describe, submit_order, order_status, deliver, duplicates, webhooks, schedules, non-ticket events | Rehearsal through the real relay process; `scripts/test_factory.py` 8/8 against the signed local server; `test_auth.py` (HMAC signatures) | Met against mocks. Official contract checks not rerun here |
| 6 | Durability, exactly once, retries, permanent errors, deadlines, validated model output, token separation, test mode | See Exactly once, Availability, Safety; `test_e2e.py` token-separation assertion | Met locally |
| 7 | Change under traffic, healthy releases only, attribution, live report, bounded recovery, deterministic synchronization, sanitized diagnostics | See Change; `product-tests-*.json` keep every attempt's sanitized failure | Met locally |
| 8 | Configured providers, rate limits, budgets, timeouts; no `model_gateway`; no secrets | Gemini and OpenRouter chains; per-order call/token budgets; shared spend guard (reservations, durable, concurrent-safe); runtime chain without the builder model; secret scans | Met locally. No real model call yet |
| 9 | Unfamiliar synthetic business through the real pipeline | `scripts/rehearse_generic.py` (Gemini-mock and OpenRouter-mock modes) | Met. Real-model mode prepared, not run |
| 10 | Evidence documents; gaps disclosed; release commits in final repos | This file, RESULTS.md, RELEASES.md, DESIGN.md, `evidence/`, product repos | Met for rehearsal. No Larkspur repository yet |

## Gaps and defaults (disclosed, not resolved)

- **G1. Implementation is deterministic rendering, not model-written code.** The builder model produces the plan (rules, conditions, amounts, steps, examples) as a validated mold. The implementation stage renders it into a repository that runs a generic, tested engine. That is a deliberate safety choice: arbitrary model-written code could move money outside the validator and the examiner. But if the rubric expects agents to write product code, this is a genuine gap. Stage routing to a model exists for analysis, planning and the examiner cross-check, not for implementation.
- **G2. Planning needs a model to automate.** Without a valid model plan, a new product hands every event to a person. Change orders have a deterministic path for decisions already in the mold; a change introducing new behavior needs the model.
- **G3. Real-model plan quality unverified.** The planner has only been exercised with recorded plans. `rehearse_generic.py --model-provider openrouter-live` (mock World, real models, capped) is prepared and recommended before the official attempt.
- **G4. Live services unverified.** No call to the real World, Relay, GitHub, Gemini or OpenRouter from this worktree. Model IDs, prices and structured-output support come from OpenRouter's public catalog (2026-12-19). Whether each model returns strictly schema-valid output for the harness's real envelopes is unverified until `smoke_providers.py --openrouter --spend` runs.
- **G5. Larkspur is unseen.** Only Fernhollow and Halden-shaped catalogs have been exercised.
- **G6. Cross-check is advisory by default.** It compares numeric decisions only. It complements, and does not replace, the examiner's behavioral checks, which never use a model. Gate mode could block a correct release on model noise.
- **G7. Spend accounting.** The cap covers OpenRouter (`HARNESS_MODEL_CAPPED_PROVIDERS`). Gemini costs are not reported by its API and are recorded as unavailable, not zero. Without `HARNESS_MODEL_PRICES` each call reserves a flat $0.10, which is safe but may refuse calls early.
- **G8. Defaults.** Schedule times are UTC unless a reply names a zone. An unknown approval threshold means every payment needs approval. Unknown people-only terms default to common safety, legal and dispute terms. Unknown outage tolerance defaults to 30 minutes. Each is marked **DEFAULT** where used.
- **G9. Examiner scope.** Window-day rules are checked through worked examples only, not by a dedicated boundary property.
- **G10. Webhook signatures.** On the Relay transport the Relay key authenticates every item. Per-webhook HMAC signatures are verified on the HTTP transport (`test_auth.py`), which this run does not use.
- **G11. Measurements.** No real tokens or costs exist yet. Coding-harness (Claude Code) usage for this work is not available to the harness.

## Not claimed

No Larkspur build, no live acceptance, no live change, no graded score and no closure rate. See RESULTS.md for the GO/NO-GO criteria.
