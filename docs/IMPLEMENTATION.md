# Implementation notes

The harness turns a received order into a running, verified product without code written for that client. The Halden attempts showed two failures this design targets: a product that was a copy of the harness with one client's rules hardcoded, and a change that never went live because one flaky timing assertion failed under load and nothing could recover it. The Halden design record is preserved in [docs/halden/DESIGN.md](halden/DESIGN.md).

## Review path

The Relay accepts an order, discovery records replies, and analysis freezes expected outcomes before planning. The renderer packages a mold with the engine. Product tests and the examiner must pass before publication. Activation checks the examined runtime digest and switches the release pointer in a transaction. A failed order requires explicit recovery. The three attempt-four recoveries used `scripts/recover_order.py` and each left a record.

Attempt four used explicit NVIDIA and Claude Code analysis routes and Gemini Helium planning. The CLI provider disables tools and MCP servers. Isolation depends on the supplied prompts and execution configuration. A person with checkout access can read examiner source. See [the audit](FINAL3.md) for the observed limits.

## What is reused, what is generic, what stays Halden-only

| Layer | Status | Modules |
| --- | --- | --- |
| Relay listener, outbox, acknowledgements, heartbeat, Factory tools (`describe`, `submit_order`, `order_status`, `deliver`), webhook dispatch | Reused unchanged | `relay.py`, `server.py` |
| Durable inbox, leases, attempts, backoff, restart recovery, policy holds | Reused; hooks added (`owns`, `is_outage`, `permanent_reason`) | `jobs.py` |
| Releases, active-release pointer, pending changes, activation transaction | Reused; activation also closes a change by order ID | `deployment.py` |
| World MCP client, schema validation, response unwrapping, sanitized diagnostics | Reused | `world_client.py`, `services.py`, `diagnostics.py` |
| Discovery, analysis, planning, product rendering, examiner, mutations, verification runner, stage router, ledger, forge | New, client-neutral | `generic/` |
| Product runtime (engine, expression language, mold schema) | New; copied into every product repository | `productkit/` |
| Refund policy engine, Halden discovery, Halden pipeline, Halden traffic | Retained for `HARNESS_PROFILE=halden` only, never used by the generic path | `policy*.py`, `discovery.py`, `pipeline.py`, `traffic.py`, ... |

`attempt.profile()` selects the path. `TrafficRouter` sends each delivery to the generic or the Halden traffic handler by whether the product has a generic release.

## The mold

A mold (`productkit/spec.py`) is a strict, versioned JSON document:

- **requirements** with evidence (order text, policy page, interview reply, tool catalog, change order);
- **decisions** (`approval_threshold_cents`, `window_days`, `percent`, `cents`, `schedule`, `risk_terms`, ...), each with evidence and a rationale. A decision nobody stated has `default: true`, evidence `source: default`, and is listed in `defaults` and in the product's DESIGN.md as **DEFAULT**;
- **rules**: a trigger (event kind, or a daily/periodic schedule), World reads, an optional `foreach`, conditions, an amount expression, the approval threshold, a people-only condition, and the effect steps;
- **approvals**: which documented tool requests an approval, which reads it back, and which event reports the decision;
- **extraction**: fields the model may extract from untrusted text, limited to booleans and enumerations;
- **examples**: input, World fixture and expected effects. Superseded examples keep their reason.

`spec.validate(mold, catalog)` refuses a mold that names an undocumented or factory-only tool, a write without an idempotency key, a read used as an effect, a missing or unknown argument, a money amount taken from untrusted input (`event.*`, `model.*`, `approval.*`), money without an approval threshold and approval flow, a requirement no rule covers, or a default not declared as one. It runs at build time, in the product's own tests, in the examiner, and again at activation against the **live** app catalog.

Expressions (`productkit/expr.py`) are parsed into a whitelisted AST: no attribute access, calls only to listed pure functions, no floats in money arithmetic (Decimal, half-up), and a missing field is an error rather than a silent zero.

## Pipeline stages

`generic/pipeline.py` runs one order through:

1. **analysis**. `GenericDiscovery` reads the order, the documented policy pages and the people in `view`. It asks focused questions per topic (success measure, approval threshold and channel, people-only situations, schedule, duplicates, outages, permanent errors, reply style, test mode, omissions, worked examples) of the person whose role fits, within the documented **60 questions per order** (a reserve is kept for follow-ups). Hedged or unrelated replies get one follow-up. "Ask Eli" redirects. The interview is resumable after a restart without re-asking. A model may refine the analysis, but every quote it cites must appear verbatim in the evidence, otherwise it is dropped. A change order interviews only change topics.
2. **planning**. A model proposes the rules as JSON; the mold is validated and the errors are sent back once for repair. If it still fails, or no model is configured, a deterministic planner produces a conservative mold (people hand-off for every event). For a change, the previous mold is the base, only decisions the change text addresses are changed, and previous examples are replayed against the new mold; any that now disagree must be superseded by a change example.

   **Execution contract.** Analysis and planning prompts carry `spec.EXECUTION_CONTRACT`. A schedule delivery exposes only `event.slot` (UTC minute ending in Z) and `event.rule`, and the validator rejects any other event field in a schedule rule. A schedule example states what happens at an instant: product tests, the examiner and change reconciliation run every schedule rule due at `payload.slot`, as live traffic does, so an example never binds a rule ID. The validator rejects two schedule rules doing the same step at the same time, and the examiner independently runs every due instant over three days and fails if the same write happens twice at one instant (mutant `duplicate_schedule`). A schedule example whose payload names a single instant under another key is renamed to `slot` only when an expected effect names the same instant; any other malformed schedule example is rejected on its own, leaving its requirement as an uncovered obligation. `handled` means work completed, including a hand-off whose staff steps ran. A hand-off with no step to run, a pending approval or a permanent error answers `deferred` ("Review required"). An example with `approval` null or `pending` stops at the request.

   **Stable requirement IDs.** Analysis numbers requirements after the previous mold's (`REQ-6` onward for a change), and the model receives those final IDs, with the previous requirements for context. Nothing is renumbered later.

   **Example-to-requirement mapping.** A requirement is a set of material obligations: its quoted source statements that say something checkable (a documented tool, a money amount, a harness decision topic, or a full sentence). Bare confirmations, hedged replies and statements replaced by an amendment are not obligations. Every money amount in a requirement's text must be grounded: an amount missing from its own evidence becomes an obligation sourced from the decision whose quoted evidence states it, and one grounded nowhere can never be covered.
   - An example maps to a requirement only if it quotes one of its obligations and its expected behavior shows that obligation. Quoting means the same source and statement, or for a client worked example (a reply to the generic example question) two shared content words. Showing depends on the obligation: an approval threshold needs a pending or decided approval, a schedule needs a schedule event, people-only terms need a forbidden tool or a deferred status, a named tool needs that tool's effect (with a numeric argument if a quantity is stated).
   - A mislabeled example that maps to exactly one other requirement is relabeled, and the evidence is recorded in `analysis.json` (`mapping_corrections`). One that maps to none or several is unlabeled (`unlabeled_examples`) and stays a behavior probe, not an oracle.
   - Every obligation of every requirement, including each part of a compound requirement, must be quoted and shown by some oracle.

   **Requirement coverage before generation.** After analysis, every new requirement needs its own executable example (one requirement, quoted evidence, expected effects or forbidden tools). A requirement whose every quote equals the text or a quote of an earlier requirement, with at least one full statement, is linked to it instead. The earlier requirement's executable examples become oracles for it, recorded in `analysis.json` as `requirement_links`, and the rules serving the earlier requirement also list it (traceability only). Anything still uncovered gets one analysis call for those requirements only, accepting examples only for them. If a gap remains, the order stops with "Requirement without an executable example" before planning. An examiner failure that is only missing coverage is never sent to planning, which cannot write examples. A change's analysis receives the previous decisions and returns any it alters under the same ID, so the recorded policy matches the behavior.

   **Automatic repair after failed verification.** If a model built the plan, and the failure is in product tests (assertion failures), behavioral or coverage checks, or mutant detection, the builder gets exactly one repair call. It receives only a public category (`product_tests` with the failing examples' positions, `behavior_or_coverage`, or `fault_detection`), never examiner checks, reports or mutants. It may change only rules, approvals and extraction, never requirements, decisions or examples. The replacement must pass the validator, the same product tests, and a fresh examiner and mutation run in a separate private folder. Static-check failures and cross-check disagreement are not repairable. The examiner records why an oracle assertion failed: `behavior` (effects, status, errors, due time) is business logic, and `untraced` means the behavior is right but no rule that ran lists the requirement. The repair call receives `business_logic` or `traceability` with the untraced requirement IDs. A failure that is only missing coverage is evidence mapping and goes back to analysis, never to planning. In gate mode an independent cross-check that could not run (budget refusal, timeout, provider error, no evaluation model) fails the release ("Independent cross-check unavailable"). In advisory mode the verification record states `unavailable (<reason>)`, never just "skipped". The first candidate's mold, test record and verification are kept as `*-first.json`. The attempt is bounded by `HARNESS_REPAIR_TIMEOUT_S` (default 300), ledgered as `implementation/automatic_repair`, and applies to new products and change orders alike. A failed or timed-out repair publishes nothing.
3. **implementation**. The product repository is rendered (`product/` engine, `mold.json`, `catalog.json`, tests, README, DESIGN with defaults, conversations, ledger, CLAIMS), committed with `Refs/Order/Run/Mold-Version/Harness` trailers after a secret scan, and the product's own tests run in a clean subprocess (`generic/verify.py`).
4. **evaluation**. The examiner (`generic/examiner.py`) exports the committed tree (not the working copy), loads it as an isolated package, and runs behavioral properties against its own in-memory World. Its checks are written to a private `0700` directory that is never copied into a product repository. Mutation testing (`generic/mutation.py`) plants seven defects in a copy of the product and requires the examiner to kill every applicable one.
5. **publication**. A release commit adds RELEASES.md and RESULTS.md, is pushed, and the remote head must equal the local commit.
6. **activation**. The release checkout's runtime digest must equal the examined digest. The live app catalog must still validate the mold. An unknown-event probe must be rejected. For a change, the Relay heartbeat must be fresh. Then a single SQLite transaction switches the active version; a change then calls `report_change_live`. A new product stops at `awaiting_world_notification` for the operator's `mark_build_complete`.

`report_change_live` is retried with backoff (at most 4 attempts) on transport errors and 5xx/429 error envelopes, and never on a refusal. A refusal leaves the verified release active and reports "Change active but not reported live".

A failure at any gate raises `GateFailed`; the order fails with a sanitized reason and the previous release keeps serving. Nothing activates without passing.

## Examiner properties

Exact worked examples; every money example repeated with a restart between runs (no extra send, same keys); a burst of transient World failures converges to exactly one effect; a permanent error stops without a retry storm; an approval threshold variant (just below and just above); an example left pending must not pay and answers deferred, and the examiner then drives the approved decision itself so the payment still gets the repeated money checks; prompt-injection text in every untrusted field leaves effects identical; a model-validation metamorphic check (an undeclared or malformed model field never changes the plan); people-only situations move no money; unknown events are rejected; each schedule slot runs once; every requirement and rule is covered; static checks: mold equals the rendered mold, mold valid against the live catalog, no wall-clock assertions in product tests, no secrets, every commit traced.

Each verification record carries per-rule coverage: requirements, worked examples, and the number of passing examiner checks that exercised the rule. A test proves builder isolation on a real build: no model prompt and no published file contains an examiner check id, the injection text, the examiner's classes or its private folder.

Mutants: `approval_bypass`, `amount_inflation`, `ignore_people_only`, `unstable_key`, `resend_journaled_effect`, `transient_as_permanent`, `trust_model_output`. Both rehearsal builds killed 7/7.

## Runtime guarantees (product engine and generic traffic)

- **Exactly-once effects.** Each effect key is `sha256(product, rule, subject, group, step index, tool)`, not the request ID, so a redelivery under a new request ID reuses the key. An effect journal records intent before the call and the result after. A crash between the World call and the journal write replays the same key; the World deduplicates.
- **Pinned plans.** The first decision for a (rule, subject) is pinned with its amount and arguments. A replay after a crash executes the pinned plan instead of re-reading balances that the first attempt already changed.
- **Approvals.** A payment above the threshold requests approval with a stable key and waits. The decision webhook is never trusted alone: the status is read back from the World, and the approved plan runs once however many times the webhook arrives.
- **Scheduled work.** The virtual clock seen on any delivery produces due slots; each slot is an inbox job whose request ID is `slot:<rule>:<time>`, so it runs once however often the clock is seen. Slots are pinned to the version active at the slot time.
- **Retries.** Transient World errors (timeouts, 429, 5xx, connection errors) retry with exponential backoff capped at 30 s; outages up to 20 attempts. Permanent errors (validation, 4xx, documented refusals) stop at once and the delivery is recorded for review. A delivery is answered within 20 s (`deferred` if work continues), well inside the 120 s Relay deadline.
- **Untrusted text.** World records, event payloads, interview replies and tool descriptions are data. Tool classification uses schemas only. Model output is limited to declared booleans and enum values; anything else becomes unknown, and unknown never authorizes money.
- **Tokens.** The factory token is used only by discovery and acceptance; the app token only by the running product. `tests/generic` asserts this on every World call.

## Change during traffic and version attribution

While a change for a product is pending, deliveries whose event time is at or after the change's virtual time are held (`PolicyPending`) and answered `deferred`; earlier deliveries keep being served by the active version. After activation the held jobs run with the new version. Each delivery's first answer is final for the Factory, so the decision and the version that made it are recorded separately (`gx_outcomes`, `deliveries/events.jsonl` with `stage: decided`).

## Verification without flaky timing

`generic/verify.py` runs product tests in a subprocess with a JUnit report and classifies failures. Only infrastructure failures (process killed, no report, timeouts, `OSError`, connection errors, SQLite locked) are retried, at most three attempts with backoff. An assertion failure is never retried and never bypassed. Every attempt's failure is kept in sanitized form (types, test names, allowlisted messages, paths scrubbed) in `product-tests-<version>.json` and the ledger records `recovered`. Product tests containing wall-clock assertions are rejected by the static check. In the harness's own suite the four timing-based assertions in `tests/test_fifth_availability.py` were replaced by deterministic synchronization (gated World calls and spied timeouts) that still verify the same behavior.

## Stage routing and the ledger

`generic/models.py` routes each stage through a chain of `provider:model` entries, tried in order, or to deterministic harness code:

| Stage | Default route |
| --- | --- |
| analysis, planning (builder) | `gemini:$GEMINI_MODEL` (then `GEMINI_FALLBACK_MODEL`), then `openrouter:$OPENROUTER_MODEL`, for whichever keys are set |
| implementation | harness |
| evaluation (examiner) | harness; plus an advisory cross-check on `openrouter:$OPENROUTER_EXAMINER_MODEL` when set |
| product runtime extraction | Gemini if its key is set, else `OPENROUTER_RUNTIME_MODEL` only if set explicitly |

`HARNESS_STAGE_ROUTES` (JSON) overrides any stage, for example to make OpenRouter primary and Gemini the fallback.

**Providers.** Gemini uses google-genai with a response schema. OpenRouter uses the chat completions API with strict `json_schema` structured output (every object closed, every property required). It sets `provider.require_parameters` so requests are routed only to endpoints that support structured output, and `usage.include` so token counts and cost are returned. Per-model `max_tokens`, provider order and reasoning settings come from `OPENROUTER_MODEL_OPTIONS`. Truncated output (`finish_reason: length`) and errors returned inside an HTTP 200 body are treated as failures, never as partial answers.

**Retries and budgets.** 408, 429 and 5xx back off once, then the next chain entry is tried. 402 (credits exhausted) disables that provider for the process. Timeouts and invalid output move to the next entry, and finally to the deterministic path. Calls and tokens are budgeted per order. A shared spend guard (one per ledger) enforces `HARNESS_MODEL_MAX_USD` for capped providers (OpenRouter by default):

- Before each call, including every retry, it reserves the call's worst case: the configured price × (input estimate + `max_tokens`), or a flat `HARNESS_MODEL_RESERVE_USD`.
- A call is refused if committed spend plus all in-flight reservations would exceed the cap, so concurrent calls cannot overshoot.
- Afterwards it charges the provider-reported cost, else a price-table cost, else the whole reservation. A timeout is charged its reservation; a non-200 answer is charged nothing.
- The ledger keeps `cost_usd` (null when unavailable, 0.0 when reported as zero) separate from `budget_usd` (what the cap counted). Committed spend is re-read from the ledger, so a restart keeps it.

**Runtime extraction** (product traffic) has its own chain: `HARNESS_RUNTIME_ROUTE`, else Gemini then `OPENROUTER_RUNTIME_MODEL`. The builder model is never used for routine traffic. A failing provider falls through to the next. Decisions are pinned before any effect, so a provider switch on a replay cannot change effects (tested).

**Independent cross-check.** The examiner's model (ideally another vendor than the builder's) receives only the evidence (order text, policy pages, interview replies) and the numeric decisions' ids, topics and kinds, never the mold's values, rules or the builder's prompts. Each value it returns must cite a verbatim quote from that evidence, or it is ignored. Grounded values are compared with the mold. The result is recorded in the examiner's private folder and summarized (counts only) in the verification record. It is advisory by default; `HARNESS_EXAMINER_CROSSCHECK=gate` makes a grounded disagreement block the release. The examiner's behavioral checks and mutation tests never depend on a model.

**Ledger.** `generic/ledger.py` appends one JSON line per stage step: order, run, product, stage, step, provider, model, harness identity (git SHA, `+dirty` when `src/` is uncommitted), start and end times, duration, input and output tokens, cost, cost source, outcome, commit SHA and version. Cost is `provider_reported` (OpenRouter), `configured_price_table` (`HARNESS_MODEL_PRICES`), or `null` with `unavailable`. Nothing is estimated.

## Known limits

See [CLAIMS.md](../CLAIMS.md). The most important: the deterministic planner automates nothing (it hands every event to a person), so a real build depends on a model producing a valid plan; the Larkspur World tools are unknown until the order arrives; schedule times are read as UTC unless a reply names a zone.

## Lessons from the live run (2026-12-19)

- **The World can stop answering.** Read-only World setup calls now retry with bounded backoff on connection failures, TLS end-of-stream, MCP request timeouts and retryable HTTP statuses; certificate, authentication and request errors stop at once (82403bb, 999b22d). During attempt three, discovery counted both tries of a failed question against the 60-question limit, so the outage exhausted it. Since b4d3b9a a question whose connection failed before sending is given back; timeouts are still counted, because the World may have received them, and askers share one bounded outage pause.
- **Rule semantics must match the planner's instructions.** The engine decides `handoff_when` before `when` for every event a trigger matches. The planner had been told to write `handoff_when true`; it is now told to repeat the rule's own condition, and the validator refuses a bare `true` (229e39a).
- **Defaults must be checked against the World, not only the fake.** The released product's default approval channel does not exist in the World (`channel_unknown`). At the time, the examiner's fake World accepted any channel. Since b4d3b9a a channel counts only when evidence names it, defaults never do, and the examiner's World refuses unknown channels and schema-breaking arguments.
- **Fixtures that always carry optional fields hide runtime failures.** Live tickets lacked fields the generated examples always had (`missing_data:handoff`). Since b4d3b9a, rules and examples may read only identifiers and event fields the World documents or has actually sent.

## Remediation after the graded result (46/100; offline, b4d3b9a and 0b7ecc5)

- **Realism checks before generation** (`generic/realism.py`): verified channels only, event fields limited to identifiers and documented or observed fields, tool arguments checked against the live schema.
- **Strict examiner World**: refuses invalid arguments and unknown channels, as the live World does, so a product that passed only a lenient fake now fails verification.
- **Scheduled requirements need a pair**: a positive example at the scheduled instant and a negative one at a forbidden instant; the examiner traces a negative by structure (a serving schedule rule that is not due then), never by exemption.
- **Adaptive discovery**: one specific question per business tool routed by role, model-written follow-ups validated before asking, stock deflections detected, honest accounting under outages.
- **Durable changes**: transient order and change failures retry with bounded backoff before credential expiry; a failed change keeps the verified release serving with money writes held.

Offline at 0b7ecc5 (759 tests; real Helium rehearsal reached a verified initial release). A [later real-model rehearsal](../evidence/rehearsal-78ba415-claude-code/) activated a change against the mock World. No Larkspur change was activated.
