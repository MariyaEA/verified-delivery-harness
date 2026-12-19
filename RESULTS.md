# Results

All results below are local. Nothing in this file was run against the live World, the live Relay, GitHub or a real model provider. Earlier Halden results are in [docs/halden/RESULTS.md](docs/halden/RESULTS.md).

## Final revision 3c45236

- `uv run pytest -q`: **600 passed**, 0 failed (84.8 s). `ruff check src tests scripts`: clean. `git diff --check`: clean.
- Rehearsal, mock Gemini: **30/30** checks ([evidence/rehearsal-3c45236-gemini](evidence/rehearsal-3c45236-gemini/)).
- Rehearsal, mock OpenRouter (builder, examiner and runtime on three different models, priced spend guard, cross-check in gate mode): **34/34** checks ([evidence/rehearsal-3c45236-openrouter](evidence/rehearsal-3c45236-openrouter/)).
- Every ledger row in both rehearsals names `verified-delivery-harness@3c45236` (clean tree).
- `scripts/test_factory.py` (local signed server, 8 contract checks) passed at b482fc2; the server and relay modules have not changed since.
- Smoke script, against a local mock of OpenRouter: free mode sends nothing billable; the cap refuses an over-budget paid run with zero requests; the paid path validates the real envelope schemas strictly. The key never appears in output.

Earlier sections are kept as history; their evidence folders name the revisions they ran on.

## GO / NO-GO

**NO-GO for the official attempt until these pass (they need your credentials or authorization):**

1. The free provider check: `smoke_providers.py --gemini --fallback --openrouter --github`.
2. The paid OpenRouter smoke check (at most $0.02), proving strict structured output from the selected models.
3. Recommended: one real-model rehearsal (`--model-provider openrouter-live`, mock World, about $0.10–0.50). It shows that a real model's plan passes validation, the examiner and the mutants. Until then automated closure on an unseen business is unproven (CLAIMS G3).
4. The independent Codex review.
5. The official Factory contract checks, triggered from Sim Hours against a listener with order processing off.

**GO** when 1, 2, 4 and 5 pass, and 3 passes or its failure is understood. The harness itself shows no failing local check.

## Regression suite

`uv run pytest -q` on 2026-12-19: **592 passed** (576 at checkpoint b482fc2, plus the GitHub credential-isolation test and 15 OpenRouter/cross-check tests), 0 failed, about 72 s. Baseline before this work (55fc876 plus the recovery fixes): 536 passed. `uv run ruff check src tests scripts`: no issues. `git diff --check`: clean.

`tests/generic/` (40 tests) runs the generic path in process with a mock World: new product built, verified, published and traced; live traffic with duplicates, new request IDs, approval webhook twice, people-only, injection, unknown kind, token separation and version attribution; one run per schedule slot; outage retries and permanent stop; a crash between the World call and the journal write; a change under concurrent load with a transient verification failure recovered (12 deliveries before and 12 after, $2 vs $3 per day); a failing assertion that blocks the change while the base keeps serving and nothing is pushed; an unsafe model plan (money amount from event data) rejected with nothing released.

One full-suite run during development reported 7 failures. They occurred while source files were being edited mid-run: the Halden pipeline's source-digest guard (now covering subpackages) correctly refused to build from a changed tree. The undisturbed rerun passed 576/576.

## Integrated rehearsal: Fernhollow Tool Library (synthetic)

`uv run python scripts/rehearse_generic.py --out evidence/rehearsal-fernhollow`, 33.5 s, **29/29 checks passed** ([summary.json](evidence/rehearsal-fernhollow/summary.json)).

A tool-lending library is unrelated to the Halden returns desk: deposits returned when tools come back, a late fee per day, overdue reminders every morning, staff hand-off for damage, approvals above a threshold. The harness has no code naming it.

**Real code under test** (the normal runtime path): `python -m verified_delivery_harness.relay` as a subprocess (Relay polling, outbox, acknowledgements, Factory tools, webhook dispatch, Runtime and Worker), the generic pipeline (discovery, analysis, planning, rendering, Git, product pytest, examiner, mutations, publication to a local bare remote, activation, `report_change_live`), generic traffic running the generated product loaded from its release commit, SQLite, `WorldClient` over MCP streamable HTTP, `GeminiProvider` through the google-genai SDK, `scripts/start_acceptance.py` and `scripts/export_evidence.py` as subprocesses.

**Mocked external services** (`tests/fixtures/`, served over real HTTP on 127.0.0.1): the World with its tools and four personas (`FernhollowWorld`), the Relay (`FakeRelay`, re-offers unanswered items), the Gemini REST endpoint (`FakeGemini`, recorded responses, no usage metadata).

**Faults injected from outside the harness**: a World 503 outage on the payment tool, `SIGKILL` of the relay process mid-job, `SIGKILL` of the product-test pytest during the change build.

| Step | Result |
| --- | --- |
| `describe`; `submit_order` twice | Contract v1; the duplicate returned the same product |
| New product | 22 of 60 questions to 4 people, 1 follow-up; model plan validated; 7 product tests; examiner 28/28; mutants 7/7 killed; published and staged |
| Acceptance | Preflight dry run sent nothing; `--confirm` called `mark_build_complete` once with the release commit; a second confirm was refused |
| Live traffic | Duplicate request same answer; new request ID for the same return paid once; $60 payment waited for approval, webhook delivered twice, paid once after World read-back; damage handed to staff, no money; injected text in a World record did not change the amount; `ticket.created` rejected without effects |
| Scheduled work (non-ticket) | Overdue reminder ran once for its 09:00 slot despite three clock deliveries |
| Outage and restart | Answered `deferred` in time; relay killed after 3 failed attempts; restarted; paid exactly once, one idempotency key |
| Change during traffic | "Late fee $3 per day; deposits over $25 need approval": 13 questions; model plan invalid, deterministic change planner used; 1 example superseded; first product-test run killed and recovered (`recovered` in ledger, both attempts kept); examiner 39/39; mutants 7/7; activated 1.1.0; `report_change_live` with the release commit |
| Version attribution | 8 returns before the change time paid $28 under 1.0.0; 8 after paid $24 under 1.1.0; every decision recorded with its version |
| Repository | Fresh clone of the published repo passes its own tests; 4 build/release commits plus the evidence commit, all with `Refs/Order/Run/Mold-Version/Harness` trailers, authored by the harness identity ([product-repo.bundle](evidence/rehearsal-fernhollow/product-repo.bundle)) |
| Secrets | No token or key in model requests, product repository or evidence files (grep over clone and evidence) |

Evidence files: interviews (`*-interviews.json`), molds, product-test records with both attempts, verification summaries, the stage ledger (`ledger-stages.jsonl`), deliveries (`deliveries-events.jsonl`).

## OpenRouter mode

`uv run python scripts/rehearse_generic.py --model-provider openrouter --out evidence/rehearsal-fernhollow-openrouter`: all checks passed, about 34 s. It uses no Gemini key, a mock OpenRouter endpoint over HTTP (recorded content, fixed fake cost of $0.0005 per call), the builder on one model, the examiner cross-check on another (in gate mode), and runtime extraction on a third. Checks: each stage used its configured model; every OpenRouter call was ledgered with tokens and provider-reported cost; the cross-check agreed for 1.0.0 and for the change 1.1.0 (where the change order's $25 threshold takes precedence over the $40 policy page); no credential reached a model request. This evidence predates the next commit, so its ledger names `b482fc2+dirty`.

## Measurements

The ledger records every stage. In the rehearsal token counts and cost are `null` / `unavailable` because the mock endpoint returns no usage metadata and no price table is configured; nothing is estimated. The ledger's harness identity is `55fc876+dirty` because this work is uncommitted; it will name the commit once committed. The coding harness for this work was Claude Code (Opus 5.5); its token usage and cost are not available to the harness and are not recorded.
