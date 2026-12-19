# Releases

## Harness

The harness itself has no deployed release from this worktree. Baseline: 55fc876 plus the recovery fixes copied from halden-fifth. Generic harness commits (local, not pushed): b482fc2, 2004f65, 06ccf82, 3c45236 (final code revision). Halden release history is in [docs/halden/RELEASES.md](docs/halden/RELEASES.md).

## Larkspur Pantry

No order received, no product built, no repository created, no release activated.

## Rehearsal products (local test remote only)

Fernhollow Tool Library, product created by the rehearsal, published to a temporary local bare repository. Snapshot: [evidence/rehearsal-fernhollow/product-repo.bundle](evidence/rehearsal-fernhollow/product-repo.bundle) (`git clone product-repo.bundle`).

| Version | Commit | Gates | Activation |
| --- | --- | --- | --- |
| 1.0.0 | Build, then Release commit | 7 product tests, examiner 28/28, mutants 7/7 | Staged; acceptance confirmed by the mock World |
| 1.1.0 (change) | Build, then Release commit | product tests recovered after a killed run, examiner 39/39, mutants 7/7 | Activated during traffic; `report_change_live` sent |

Commit SHAs differ on each rehearsal run; the bundle and `summary.json` record those of the recorded run.

## Before the Friday run

1. Review and commit this work (operator approval required), so the ledger's harness identity names a clean commit; rerun `scripts/rehearse_generic.py` once afterwards.
2. Choose the GitHub account for `HARNESS_GH_TOKEN` and `HARNESS_GH_OWNER`, and check `gh auth status` with that token in a private shell.
3. Set `GEMINI_API_KEY` and `GEMINI_MODEL`, and check that the configured model answers a structured request.
4. Follow the README's Friday steps with a fresh `HARNESS_ATTEMPT`.
