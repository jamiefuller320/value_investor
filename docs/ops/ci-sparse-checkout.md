# CI sparse checkout (bulk `docs/data`)

PR/push **CI** (`ci.yml`) uses a lean `actions/checkout` sparse pattern so jobs
do not download multi‑gigabyte trees under `docs/data/library/`, `research/`,
`archive/`, or `history/`. Small committed JSON that validate and unit tests
still need is **re-included** explicitly (for example `library/policy.json` and
`library/remote_manifest.json`).

**Backstops (full tree):**

- **`ci-main-nightly.yml`** — full checkout + full pytest (including
  `live_network`). Also refreshes `tests/ci_pytest_durations.json` when all
  shards pass.
- **`ci-data-invariants.yml`** — `pytest -m committed_data` on main with full
  `docs/data`.

PR CI runs `pytest -m "not live_network and not committed_data"` so modules that
read large committed snapshots are exercised on nightly / data-invariants, not
on every PR shard. Mark new tests that need `docs/data/research`, library tree
walks, or `git checkout-index` export of `docs/` with `@pytest.mark.committed_data`.

The test matrix sets `FTSE_ISSUER_IDENTIFIERS_PATH` under the runner temp dir so
filing tests can persist LEI cache rows without touching committed
`docs/data/library/issuer_identifiers.json` (docs/ write guard).

Audit: `tests/test_github_workflows_storage_checkout.py` and grepping tests for
`docs/data/research` / `docs/data/library` paths when adding new committed-data
tests.