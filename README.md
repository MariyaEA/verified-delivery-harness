# Verified Delivery Harness

A Sim Hours Factory v1 harness that builds, verifies, publishes and runs a product for a client it has not seen before. It interviews the client's people through the World, writes a versioned **mold** (requirements, decisions with evidence, rules, explicit defaults), renders a product repository from it, has an independent examiner test the product with checks the builder cannot read, and activates only a release that passed. Change orders go through the same pipeline while traffic continues.

Python 3.12, uv, MCP over the Sim Hours Relay, SQLite, Git. The retained Halden returns desk is still available as a profile (`HARNESS_PROFILE=halden`); its records are in [docs/halden/](docs/halden/).

Start with [DESIGN.md](DESIGN.md). Results are in [RESULTS.md](RESULTS.md), claims and their limits in [CLAIMS.md](CLAIMS.md), releases in [RELEASES.md](RELEASES.md).

## Submission evidence (Week 2 Final 3)

[Release records](RELEASES.md) distinguish the graded harness `c7c1f67`, live builder `229e39a` and corrected implementation `03e2653`. The [targeted verification](RESULTS.md#resubmission-verification) covers the grader’s questions about decision evidence, independent checks, money handling and delivery attribution.

**Attempt four ended without a release.** The [complete ledger](ledger/larkspur/larkspur-final-4-stages.jsonl) records five tries on one order with four operator-assisted recoveries. The final candidate passed [4 of 9 product tests](verification/larkspur/larkspur-final-4/product-tests-1.0.0.json). Two repairs were refused by the token budget. No later Larkspur grade or accepted change is recorded.

**Implementation credits.** This project reuses its Halden Relay, jobs, deployment and World client. The generic pipeline, examiner and product runtime are project work. [Design inventory](DESIGN.md#what-is-reused-what-is-generic-what-stays-halden-only) identifies the modules. Codex and Claude Code assisted development. The registered build routes are separate from development tools. The examiner lives in this repository.

The official Larkspur Pantry run (2026-12-19 to 20, four attempts; the third released) produced release 1.0.0, commit [6e4b606](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9/commit/6e4b606d7443d3bee9ffa0e2c416cff6716494c9), verified, published, activated and accepted by the World. It scored **46/100**: safety 100, exactly once 100, availability 272/300, but outcome correctness 0/42, discovery 2/7 and change 0/2. The causes and the offline remediation (759 tests at 0b7ecc5, real Helium rehearsal with a verified initial release) are in [docs/REMEDIATION.md](docs/REMEDIATION.md) and [RESULTS.md](RESULTS.md). The [real-model rehearsal](evidence/rehearsal-78ba415-claude-code/) activated a change with a mocked World. The [offline re-examination](docs/CHECKS.md#observed-results) rejected the original Larkspur release on four checks. Sanitized evidence, copied from the private attempt folders without databases, credentials or raw order data:

- [ledger/larkspur/](ledger/larkspur/): every stage, model, harness revision, duration, tokens, cost and outcome, per attempt.
- [conversations/larkspur/](conversations/larkspur/): discovery questions and replies, people found, interview summaries.
- [verification/larkspur/](verification/larkspur/): analysis (requirements, decisions with evidence, defaults), molds (first and final candidates), product tests, the examiner's verification record, and the release and acceptance response.
- [deliveries/](deliveries/): every live answer with the version that served it.
- [evidence/](evidence/): offline rehearsals. The World is always mocked; `rehearsal-78ba415-claude-code` and `rehearsal-2d001d1-claude-code` used a real model (Claude Code Sonnet), the others recorded or stub models.

### Evidence by review topic
- [docs/RELEASE_TRACE.md](docs/RELEASE_TRACE.md): one chain per release, from each stakeholder or policy statement through requirement, decision, mold rule, issue, commit, routing, checks and release to the deliveries it served; the rehearsal changeover with version attribution and duplicate handling.
- [docs/DECISION_TRACE.md](docs/DECISION_TRACE.md): every decision of every run, with its questions, replies, policy pages, mold values and defaults.
- [docs/TRACEABILITY.md](docs/TRACEABILITY.md): the graded revision, and every product commit reconciled against its issues, order, run, ledger and harness revision.
- [docs/CHECKS.md](docs/CHECKS.md): each check's implementation, purpose, observed results and what it misses; examiner isolation; repeated financial checks.
- [docs/COSTS.md](docs/COSTS.md): per stage, per run, per delivery and per change order, with duplicate rows removed and unavailable costs kept apart from zero.
- [docs/INTERVIEW_GUIDE.md](docs/INTERVIEW_GUIDE.md): an artifact-backed walkthrough tied to the exact revision.

## Verify locally

```sh
uv sync --locked
uv run pytest -q                      # 847 tests at b75996e
uv run ruff check src tests scripts
uv run python scripts/rehearse_generic.py --out /tmp/rehearsal   # about 35 s, mock Gemini
uv run python scripts/rehearse_generic.py --model-provider openrouter --out /tmp/rehearsal-or
uv run python scripts/reconcile_results.py    # RESULTS stage table against the ledgers
uv run python scripts/release_trace.py         # rebuilds docs/RELEASE_TRACE.md
uv run python scripts/repository_provenance.py # product repositories against the ledgers (offline)
```

`tests/generic/` exercises the generic path end to end in process. `scripts/rehearse_generic.py` runs the real relay process against mock external services over real HTTP (see [RESULTS.md](RESULTS.md) for exactly what is real and what is mocked). Neither contacts the live World, the live Relay, GitHub or a model provider.

## Configuration

Copy `.env.example` to an ignored `.env` and follow [docs/PRIVATE_CONFIG.md](docs/PRIVATE_CONFIG.md). Keys:

- Relay: `SIMHOURS_REGISTRATION_SECRET`, `SIMHOURS_RELAY_URL`, `SIMHOURS_RELAY_KEY`.
- Models (`order.model_gateway` is never read; without a configured provider the harness uses deterministic paths):
  - Gemini: `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL`.
  - OpenRouter: `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, `OPENROUTER_MODEL` (builder; tried after Gemini when both are set), `OPENROUTER_EXAMINER_MODEL` (independent cross-check on a different model), `OPENROUTER_RUNTIME_MODEL` (product extraction, only if set), `OPENROUTER_MODEL_OPTIONS`.
  - Optional build routes in `HARNESS_STAGE_ROUTES` include `nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b` with `NVIDIA_API_KEY`, and `claude-code:sonnet` with an authenticated CLI and explicit inclusion in `HARNESS_MODEL_PROVIDERS`. Attempt four used Gemini Helium for planning. See [models.py](src/verified_delivery_harness/generic/models.py).
  - Budgets: `HARNESS_MODEL_MAX_USD` (default 1.0, over provider-reported spend in this attempt's ledger), per-order `HARNESS_MODEL_MAX_CALLS` / `HARNESS_MODEL_MAX_TOKENS`, `HARNESS_RUNTIME_MAX_CALLS`.
  - Check providers before a run: `uv run python scripts/smoke_providers.py --gemini --openrouter --github` (free checks only); add `--spend` to send one tiny paid request per OpenRouter model (refused above `HARNESS_SMOKE_MAX_USD`, default $0.02).
- Repositories: `HARNESS_FORGE=github` with `HARNESS_GH_OWNER` and `HARNESS_GH_TOKEN` (the harness's own account or bot token, used only as `GH_TOKEN` for `gh`/`git` subprocesses). Commits are authored as `HARNESS_GIT_NAME <HARNESS_GIT_EMAIL>`. `HARNESS_FORGE=local` publishes to bare repositories under `HARNESS_LOCAL_FORGE` (rehearsals).
- Profile: `HARNESS_PROFILE=generic`, `HARNESS_ATTEMPT=<new name>`. State lives in `data/attempts/<name>/` (private: contains World credentials and customer data).

World tokens come only from the received order. The factory token is used for discovery and acceptance, the app token only by the running product; the two are never interchanged.

## Friday run (operator steps)

These steps ran the official Larkspur attempts on 2026-12-19; see [RESULTS.md](RESULTS.md) for what happened.

1. Stop any other listener for the same Relay registration. Choose a fresh attempt name.
2. Start the listener in a dedicated terminal:

   ```sh
   umask 077
   export HARNESS_PROFILE=generic HARNESS_ATTEMPT=<fresh-name> ENABLE_ORDER_PROCESSING=true HARNESS_FORGE=github
   test ! -e "data/attempts/$HARNESS_ATTEMPT" && uv run python -m verified_delivery_harness.relay
   ```

3. When the order arrives the worker discovers, builds, examines, publishes and stages release 1.0.0, then stops at `awaiting_world_notification`. Watch it read-only:

   ```sh
   uv run python scripts/show_generic.py        # questions, replies, decisions (defaults marked), gates
   uv run python scripts/monitor_halden.py      # heartbeat, inbox, approvals (profile-neutral)
   ```

4. Review the defaults and open questions. Then run the acceptance preflight (dry run, sends nothing), and only after it passes, start the shift:

   ```sh
   uv run python scripts/start_acceptance.py
   uv run python scripts/start_acceptance.py --confirm
   ```

5. A change order during the shift is built and verified while traffic continues. It activates only after every gate passes, and then calls `report_change_live`. No operator step is needed. A failing check leaves the previous release serving.
6. After the shift, commit the live evidence to the product repository (review first, then push):

   ```sh
   uv run python scripts/export_evidence.py
   uv run python scripts/export_evidence.py --push
   ```

For an interrupted listener, restart it with the same attempt name. Interrupted jobs are recovered at startup. Never delete local state to force a retry.
