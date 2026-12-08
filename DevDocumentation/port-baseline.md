# Port baseline (pre-port)

Recorded 2026-12-07 for Milestone 0. Every later milestone must be at least this green.

## Python unit tests
`SOURCE_ROOT=$PWD uv run pytest -q python/tests/src/tests/unit` → 199 passed, 1 warning.

## CI (main, run 47397515202, sha 1d2efd6, all green)
| Job | Duration |
|---|---|
| Python Tests | ~1m16s |
| Build Charts | ~1m31s |
| Go Tests | ~4m27s |
| Lint | ~3m17s |
| Build Images (amd64, arm64) | ~5–6m each |
| Test Images | arm64 ~13m, amd64 ~15m |
| Release | skipped |

`make gotest` and Chainsaw were not run locally for M0; CI is the source of truth.

## Chainsaw E2E (amd64): 146/146 PASS, no pre-existing failures
Per-fixture timings are in `baseline-e2e-amd64.tsv` (columns: result, fixture, seconds).
