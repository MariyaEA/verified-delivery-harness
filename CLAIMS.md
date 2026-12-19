# Claims and evidence

Each claim names its evidence. Everything here is local: no live World, live Relay, GitHub publication, real model call, Sim Hours run or Larkspur product has been made from this worktree. Halden-era claims are in [docs/halden/CLAIMS.md](docs/halden/CLAIMS.md).

## Requirement-to-evidence matrix

| # | Requirement | Implementation | Evidence | Status |
| --- | --- | --- | --- | --- |
| 1 | Generic discovery, ≤60 questions per order, follow-ups, versioned mold with evidence and marked defaults | `generic/discovery.py`, `generic/analysis.py`, `productkit/spec.py` | `test_units.py` (limit, follow-ups, redirect, resumability, defaults, grounded quotes); rehearsal interviews and molds | Met locally. Real persona behavior unknown |
| 2 | New product from discovered requirements; harness-owned repos and issues; every commit traced to issue and run | `generic/planning.py`, `generic/builder.py`, `generic/forge.py` | `test_e2e.py::test_new_product_*`; `product-repo.bundle` (5 commits, all trailers, harness author) | Met with local forge. `GitHubForge` not exercised live |
| 3 | Stage routing; ledger with model, harness, time, tokens, cost, outcome, commit; no fabricated measurements | `generic/models.py`, `generic/ledger.py` | `test_units.py` (routing, 429 fallback, budget, timeouts, cost only from a price table); `ledger-stages.jsonl` | Met. Real token counts depend on provider usage metadata |
| 4 | Independent examiner with private checks; gates on behavior, rule coverage, repeated money checks; mutation tests | `generic/examiner.py`, `generic/mutation.py` | Verification summaries (28/28, 39/39, 7/7 mutants each); `test_e2e.py` (unsafe plan rejected) | Met |
| 5 | Reuse Factory v1 and Relay; describe, submit_order, order_status, deliver, duplicates, webhooks, scheduled jobs; non-ticket deliveries | `relay.py`, `server.py` reused; `generic/router.py`, `generic/traffic.py` | Rehearsal through the real relay process (all five Factory interactions, two webhooks, slot jobs, `loan.returned`, `clock.tick`) | Met against a mock Relay |
| 6 | Durable acceptance, exactly-once, semantic keys, restart recovery, bounded retries, permanent errors, deadlines, validated model output, untrusted text, token separation, test mode | `jobs.py`, `productkit/engine.py`, `generic/traffic.py` | `test_e2e.py` (crash between call and journal, outage, permanent stop, injection, tokens); rehearsal (SIGKILL restart, one key) | Met locally |
| 7 | Change built and verified under traffic; only healthy verified releases; version attribution; live report; bounded automatic recovery of transient verification failures; no bypass; deterministic sync; sanitized diagnostics | `generic/pipeline.py`, `generic/verify.py`, `deployment.py` | `test_e2e.py` (change under load with recovery; failing assertion blocks); rehearsal (pytest SIGKILL recovered, 16 decisions attributed, `report_change_live`); `test_fifth_availability.py` (4 timing asserts replaced) | Met locally |
| 8 | Configured providers, rate limits, budgets, timeouts; no `model_gateway`; no secrets in repos or logs | `generic/models.py` (Gemini, OpenRouter, chains, per-order and dollar budgets), `generic/crosscheck.py`, `builder.scan`, `diagnostics.py` | `test_units.py`, `test_openrouter.py`; both rehearsal modes (secret checks, provider-reported cost) | Met locally. Neither provider called live |
| 9 | Unfamiliar synthetic business through the real pipeline, mocks clearly separated | `scripts/rehearse_generic.py`, `tests/fixtures/` | [RESULTS.md](RESULTS.md), `evidence/rehearsal-fernhollow/` | Met |
| 10 | README, DESIGN, ledger, conversations, deliveries, RELEASES, RESULTS, CLAIMS; gaps disclosed; release commits in final repos | Harness docs; product repos rendered with the same set; `scripts/export_evidence.py` | This file; product bundle | Met for rehearsal. The Larkspur repo does not exist yet |

## Gaps and defaults (disclosed, not resolved)

- **Planning needs a model to automate.** Without a valid model plan, the deterministic planner for a new product hands every event to a person through a documented notify tool. That is safe, but would score poorly on closure. Change orders have a deterministic path for decisions that already exist in the mold (amounts, thresholds, windows, percentages); a change introducing a new kind of behavior also needs the model.
- **Larkspur is unseen.** Its tools, personas and policies are unknown here. The tool classifier, catalog validator and planner are generic, but only Fernhollow and Halden-shaped catalogs have been exercised.
- **OpenRouter unverified live.** The provider was exercised through its real HTTP client against a mock transport (unit tests) and a mock endpoint over HTTP (rehearsal). No paid request has been sent. Model availability, structured-output support and pricing were read from OpenRouter's public catalog on 2026-12-19, but whether each model returns schema-valid output for the harness's prompts is unverified until `smoke_providers.py --openrouter --spend` runs.
- **Cross-check is advisory by default.** In gate mode a noisy examiner model could block a correct release; advisory mode records disagreements for the operator instead. Gemini costs are not provider-reported, so the dollar cap counts OpenRouter spend only.
- **Live services unverified.** No call to the real World, Relay, GitHub (`gh` with `HARNESS_GH_TOKEN`) or Gemini has been made from this worktree. The Gemini provider was exercised through the real SDK against a local mock endpoint only. The live `mark_build_complete` schema may require release fields (for example `webhook_url`, `endpoints`) that `start_acceptance.py` sends only when `--webhook-url` is given; its preflight validates against the live schema before sending.
- **Repository identity.** The harness commits as `Verified Delivery Harness <harness@verified-delivery.invalid>` and uses only `HARNESS_GH_TOKEN`. Which GitHub account that token belongs to is an operator choice not made here.
- **Defaults.** Schedule times are UTC unless a reply names a zone. Unknown approval threshold means every payment needs approval. Unknown people-only terms default to common safety, legal and dispute terms. Unknown outage tolerance defaults to 30 minutes. Each is marked **DEFAULT** in the mold and the product DESIGN.md when used. Fernhollow's interviews answered all of them, so the rehearsal molds contain none.
- **Effective time.** A change takes effect at the change order's `virtual_now`; deliveries are attributed by event time.
- **Examiner scope.** Window-day rules are checked through worked examples only, not by a dedicated boundary property.
- **World idempotency.** Exactly-once across a crash after the World call relies on the World deduplicating the same idempotency key, as the documented tools state.
- **Measurements.** No real tokens or costs were produced. Coding-harness (Claude Code) usage for this work is not available.

## Not claimed

No Larkspur build, no live acceptance, no live change, no graded score, no closure rate, and no "GO" for the Friday run until the remaining steps in [RELEASES.md](RELEASES.md) are done.
