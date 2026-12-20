# Releases

## Submission scope

The listener runs from the harness. Larkspur attempt three used `229e39a` for publication. The last attempt-four code was `5ee088a`. Attempt four (run `01a29182-857f-7494-9c5a-ca5f71ed0d8e`) stopped before publication. See [failed tests](verification/larkspur/larkspur-final-4/). The submission branch is `week2-final`.

## Halden Trail

[Product repository](https://github.com/MariyaEA/trp2-product-87120507059843b8) · [issues and original release record](docs/halden/RELEASES.md) · [publication ledger](ledger/events.jsonl)

Run `01a27aad-bb07-745f-8054-e933537fb918` published [1.0.0 at 36d3c80](https://github.com/MariyaEA/trp2-product-87120507059843b8/commit/36d3c8057b9271f993232aee15c7c52040723b2a) on 2026-12-15 at 18:21:13 UTC. This is the Halden release backed by the submitted ledger. See [additional Halden history](docs/FINAL3.md#additional-halden-history) for other product commits and missing records.

## Larkspur Pantry (live, 2026-12-19)

| | |
| --- | --- |
| Sim Hours run | `01a28f1d-c411-74b7-831d-826c7714b2f2` |
| Product | `product-4b4673043c7c41d9` |
| Repository | [mariyaea-factory/trp2-product-4b4673043c7c41d9](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9) (public, organization owned, created and pushed by the harness's GitHub App bot; `main` head is the release commit) |
| Version | **1.0.0** (the only release; no change order was received) |
| Release commit | **[6e4b606d7443d3bee9ffa0e2c416cff6716494c9](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9/commit/6e4b606d7443d3bee9ffa0e2c416cff6716494c9)**, author and committer `mariyaea-delivery-harness[bot]` |
| Examined build | a54f62d81b0277f849607bdb17a628d61fdbde89 (release digest checked equal to the examined digest) |
| Built by | larkspur-final-3, harness 229e39a |
| Gates | product tests 9/9 (after one automatic repair), examiner 34/34, applicable mutants 3/3, cross-check advisory: 1 agree, 0 disagree, 2 unstated |
| Activated | 2026-12-19 17:41:45–17:41:47 UTC (activation interval in ledger) |
| World acceptance | `mark_build_complete` answered `ok: true` (seq 112, `repeat: false`, `grade: null`); the order moved to `live / serving` at 17:43:38 UTC |
| Graded result | **46/100** (outcomes 0/42, discovery 2/7, safety 100, exactly once 100, availability 272/300, change 0/2); see [RESULTS.md](RESULTS.md#official-score-larkspur-final-3-release-100) |
| Runtime | every delivery served by 1.0.0; see [RESULTS.md](RESULTS.md#live-runtime-larkspur-final-3-release-100) for outcomes and limitations |

Evidence: [verification/larkspur/larkspur-final-3/](verification/larkspur/larkspur-final-3/) (mold, analysis, product tests first and final, verification record, release and acceptance response).

Earlier attempts produced no release: larkspur-final-1 stopped at analysis (no repository), larkspur-final-2b at product tests (local candidates were never released; its repository [mariyaea-factory/trp2-product-ef0db748ec574fde](https://github.com/mariyaea-factory/trp2-product-ef0db748ec574fde) was created and is empty: nothing was pushed). Attempt three's earlier candidates 930dfd8, e6c71c9 and 7b780af failed product tests and were never released.

## Rehearsal products (local test remote only)

Fernhollow Tool Library (synthetic, offline). Snapshot: [evidence/rehearsal-fernhollow/product-repo.bundle](evidence/rehearsal-fernhollow/product-repo.bundle).

| Version | Gates | Activation |
| --- | --- | --- |
| 1.0.0 | product tests, examiner 28/28, mutants 7/7 | Acceptance confirmed by the mock World |
| 1.1.0 (change) | product tests recovered after a killed run, examiner 39/39, mutants 7/7 | Activated during traffic; `report_change_live` sent to the mock World |
