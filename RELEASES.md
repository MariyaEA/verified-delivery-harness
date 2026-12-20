# Releases

## Harness

Not deployed as a service; it runs as the operator's Relay listener. Final submission code revision: **0b7ecc5** (the official run used 229e39a; 767372a was the first Final 3 push, b4d3b9a and 0b7ecc5 are the offline remediation). Generic harness commits since the Halden baseline (55fc876 plus the halden-fifth recovery fixes), oldest first: b482fc2, 2004f65, 06ccf82, 3c45236, 151905f, e1cb9b3, 3f3944d, 55f435b, cb17770, 186f18a, 1d2aa52, b0ebd40, f3aede5, 66b71d7, 7734827, 82403bb, 66e469d, 999b22d, 229e39a, 767372a (first push of `week2-final`), b4d3b9a, 0b7ecc5. Pushed to `origin/week2-final` without force; `main` is unchanged. Halden history: [docs/halden/RELEASES.md](docs/halden/RELEASES.md).

## Larkspur Pantry (live, 2026-12-19)

| | |
| --- | --- |
| Product | `product-4b4673043c7c41d9` |
| Repository | [mariyaea-factory/trp2-product-4b4673043c7c41d9](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9) (public, organization owned, created and pushed by the harness's GitHub App bot; `main` head is the release commit) |
| Version | **1.0.0** (the only release; no change order was received) |
| Release commit | **[6e4b606d7443d3bee9ffa0e2c416cff6716494c9](https://github.com/mariyaea-factory/trp2-product-4b4673043c7c41d9/commit/6e4b606d7443d3bee9ffa0e2c416cff6716494c9)**, author and committer `mariyaea-delivery-harness[bot]` |
| Examined build | a54f62d81b0277f849607bdb17a628d61fdbde89 (release digest checked equal to the examined digest) |
| Built by | larkspur-final-3, harness 229e39a |
| Gates | product tests 9/9 (after one automatic repair), examiner 34/34, applicable mutants 3/3, cross-check advisory: 1 agree, 0 disagree, 2 unstated |
| Activated | 2026-12-19 17:41:45 UTC (ledger) |
| World acceptance | `mark_build_complete` answered `ok: true` (seq 112, `repeat: false`, `grade: null`); the order moved to `live / serving` at 17:43:38 UTC |
| Graded result | **46/100** (outcomes 0/42, discovery 2/7, safety 100, exactly once 100, availability 272/300, change 0/2); see [RESULTS.md](RESULTS.md#official-score-larkspur-final-3-release-100) |
| Runtime | every delivery served by 1.0.0; see [RESULTS.md](RESULTS.md#live-runtime-larkspur-final-3-release-100) for outcomes and limitations |

Evidence: [verification/larkspur/larkspur-final-3/](verification/larkspur/larkspur-final-3/) (mold, analysis, product tests first and final, verification record, release and acceptance response).

Earlier attempts produced no release: larkspur-final-1 stopped at analysis (no repository), larkspur-final-2b at product tests (candidates 84951f6, b11f711, bd50d36 were never released; its repository [mariyaea-factory/trp2-product-ef0db748ec574fde](https://github.com/mariyaea-factory/trp2-product-ef0db748ec574fde) was created and is empty: nothing was pushed). Attempt three's earlier candidates 930dfd8, e6c71c9 and 7b780af failed product tests and were never released.

## Rehearsal products (local test remote only)

Fernhollow Tool Library (synthetic, offline). Snapshot: [evidence/rehearsal-fernhollow/product-repo.bundle](evidence/rehearsal-fernhollow/product-repo.bundle).

| Version | Gates | Activation |
| --- | --- | --- |
| 1.0.0 | product tests, examiner 28/28, mutants 7/7 | Acceptance confirmed by the mock World |
| 1.1.0 (change) | product tests recovered after a killed run, examiner 39/39, mutants 7/7 | Activated during traffic; `report_change_live` sent to the mock World |
