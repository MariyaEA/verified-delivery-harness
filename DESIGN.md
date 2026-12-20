# Verified delivery harness design

## What is reused, what is generic, what stays Halden-only

The [module inventory](docs/IMPLEMENTATION.md#what-is-reused-what-is-generic-what-stays-halden-only) traces the Relay, durable inbox, deployment transaction and World client back to Halden. The generic profile adds discovery, a planner, a renderer and an examiner. Each product receives a copy of the runtime and a versioned policy called a mold. The Halden profile retains its own return rules.

## From an order to a candidate

The [Relay](src/verified_delivery_harness/relay.py) exposes Factory tools for description, order submission, status and delivery. The harness queues work durably so interviews and builds can proceed while existing releases serve requests. Discovery uses the Factory credential to read policy pages, find people and ask follow-up questions. Analysis links their replies to requirements, decisions and worked examples. Unresolved choices belong in the defaults list. The [audit](docs/FINAL3.md) identifies missing rationales and gaps in the interviews.

| Stage | Route and reason |
|---|---|
| Analysis | A language model turns interviews into structured evidence. Deterministic checks reject unsupported quotes and uncovered obligations. |
| Planning | The builder proposes rules over documented tools. Validation limits what the engine can execute. Invalid proposals get a repair opportunity, then a conservative fallback still subject to the gates. |
| Implementation | A deterministic renderer packages the mold, runtime and tests so the same engine can be examined and deployed. Commits identify issues, order, run, mold version and harness. |
| Evaluation | Independent harness checks run against the committed product. A separate model can cross-check numeric decisions. Its Larkspur result was advisory. |
| Traffic | The product executes validated expressions. Optional model extraction is limited to declared labels. The engine controls money and writes. |

[Routing configuration](docs/IMPLEMENTATION.md#stage-routing-and-the-ledger) selects Gemini or OpenRouter by default when configured. Attempt four used NVIDIA then Claude Code for analysis and Gemini Helium for planning. [Results](RESULTS.md#stage-accounting) record the price gaps and observed outcomes.

Before coverage, every clear rule a person stated in an interview must be the evidence of some requirement (`interview_rules`, `uncarried_rules` in [analysis](src/verified_delivery_harness/generic/analysis.py)). A sentence counts as a rule when it has a rule signal (a modal, a limit, a cutoff or a present-tense passive) and a business anchor (money, a `#channel` or something a tool acts on). Worked examples, goals, document commentary and remarks don't count. Missing rules go back to analysis for at most two bounded rounds, under the same grounding, money and realism checks; any still missing stop the build before generation. This answers attempt four, whose analysis carried 1 of 6 stated rules. The fix is proven offline only.

## Who can see checks

The [pipeline](src/verified_delivery_harness/generic/pipeline.py) runs product tests before the [examiner](src/verified_delivery_harness/generic/examiner.py) exercises a committed checkout against a separate in-memory World. Examiner files stay in a private directory outside the product. Builder prompts exclude private checks. Repair receives restricted feedback and must pass verification again. Claude Code runs without tools or MCP servers. This boundary assumes trusted operators with source access. The [isolation test](tests/generic/test_e2e.py) checks prompts and artifacts.

## Publication and changeover

Live, only 1.0.0 ever served Larkspur. The changeover below is proven on the mock-World rehearsal at `2d001d1` ([RELEASE_TRACE.md](docs/RELEASE_TRACE.md#changeover-version-attribution-and-duplicates-traffichjson), [traffic.json](evidence/rehearsal-2d001d1-claude-code/traffic.json)):
- 1.0.0 served every request until 1.1.0 activated, and 1.1.0 served every one after. Each answer records `served_by_version`.
- All 11 requests were answered on their first processing attempt; none failed or was dropped during activation.
- Two duplicate meter events for batch A produced one payment. Two for batch B produced one review, then one payment after approval. A second approval reply was answered "Approval already applied" and sent nothing.

Publication checks the remote head. Activation compares the runtime digest to the examined build and checks the catalog and unknown-event handling. The app credential serves traffic. A repeated request ID returns its saved answer. The engine journals effects under stable keys so retries can reuse them even under a different request ID. This relies on World deduplication.

A change starts from the previous mold. Earlier events continue on the active release while events at or beyond the effective time can be held and answered deferred. After verification and a heartbeat check, [deployment](src/verified_delivery_harness/deployment.py) switches the active version in one transaction. [Traffic](src/verified_delivery_harness/generic/traffic.py) records later decisions separately from first answers. A failed gate keeps the prior version active. A refused change notification leaves the activated version in place and surfaces the reporting failure. The [change rehearsal](RESULTS.md#integrated-rehearsal-fernhollow-tool-library-synthetic) exercised this path offline. No Larkspur change went live.
