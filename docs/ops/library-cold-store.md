# Library cold store (L760)

Architecture decision and manifest contract for moving bulk `docs/data/library`
payloads out of git while keeping indexes, policy, and hashed manifests in the
repository.

Related: deferred **L760**, [`library-cold-store-s3.md`](library-cold-store-s3.md) (IAM + lifecycle),
[`data-backup.md`](data-backup.md), [`data-library-runbook.md`](data-library-runbook.md),
Project store plan `library-storage-move.plan.md` and `github-storage-limits.md` (Cursor Project store; not in this repo).

## Status

| Item | Value |
|------|--------|
| **Decision** | Accepted (James, 2026-12-21) |
| **Implementation** | PR1 schema only; S3/sync in later PRs |

## Context

- `docs/data/library` is ~4.1 GiB (~80% of `docs/data`); repo pack ~3 GiB and growing fast ([storage limits investigation](https://github.com/jamiefuller320/value_investor/blob/main/docs/ops/data-backup.md)).
- Tier-1 `ftse-data-backup` already uploads weekly tarballs to `BACKUP_S3_URI`.
- GitHub remains the **control plane**; object storage holds **cold bytes**.

## Decision (owner-approved)

1. **Store** — New prefix **`ftse-library-cold/`** under the **existing backup bucket** (sibling to weekly backup keys). Derive with `cold_prefix_from_backup_uri(BACKUP_S3_URI)` in code.
2. **Timing** — Start migration **now** (do not wait for pack 4 GiB only).
3. **History** — **No** `git filter-repo` / history rewrite in phase 1; stop **new** bulk from entering git.
4. **`catalogue_explorer.json`** — **Stay in git** with existing union merge drivers (`.gitattributes`).
5. **Weekly backup** — After S3 + manifest are verified, **stop** copying library cold bytes in tier-1 tarball (manifest + git-tracked library JSON only); see PR9 in the plan.
6. **`LIBRARY_DATA_MODE`** — Local default remains **`git`** until cutover PRs land; post-cutover default is an open choice (`hybrid` vs `remote`).
7. **Hot/cold split (James, 2026-12-21)** — Per-ticker **`residency`** in the manifest: **`git`** (hot) or **`s3`** (cold). Not all-or-nothing.

## Hot/cold residency

**Active cohort (hot, bulk in git):** names that P1 actually demands right now:

- Strategy-book **open positions** (demo-mirrored book)
- Strategy-book **signal-day** names (memo job)
- **Feeder / control** buy-tier sets (strand A FTSE buy-tier, N200 `raw_buy_tier`)
- **Launch-queue head** (next sealed strategy needing incremental Data)

Everyone else is eligible for **cold** (`s3` only; indexes and head screen may remain in git per *What moves vs stays*).

**Hysteresis (enforced by a later promote/demote job, not PR1):**

| Transition | Rule |
|------------|------|
| **Promote → hot** | As soon as the name **re-enters** the active cohort; **`residency_since`** and **`reason`** updated; cold blobs are **re-added to git**. |
| **Demote → cold** | Only after **30+ days** continuously **out** of the active cohort (`DEMOTION_HYSTERESIS_DAYS`); then bulk stops committing to git and is served from S3 via manifest `objects[]`. |

**Why:** Promotions pull blobs back into git so ingest and P1 binds stay local. Demotion hysteresis limits git↔S3 churn and noisy commits. **Most CI jobs** (validate, unit tests, engineering-path-guard) never resolve hot names’ bodies from S3 — they only checkout git — which **caps egress** to library ingest lanes that touch cold names.

Manifest field **`residency[]`**: `market_id`, `ticker`, `residency` (`git`|`s3`), `residency_since`, `reason`. Documented reason strings live in `library_remote_manifest.py`. **`objects[]` lists S3 blobs only**; paths under a **hot** ticker must not appear there.

## What moves vs stays

See the Project plan *§1 What moves vs what stays*. Summary:

- **Moves:** filing bodies, news batches, catalogue explorer research/history trees, screen `history/` archives, other cold blobs.
- **Stays in git:** `policy.json`, ingest dispatch/cursors/health, catalogue state JSON (merge), head screen CSVs, `filings_index.json`, `research.json`, indexes, `remote_manifest.json`.

## Manifest (git)

**Path:** `docs/data/library/remote_manifest.json` (not committed until dual-write; schema validated in CI once present).

**Code:** `src/value_investor/library_remote_manifest.py` — parse, validate, serialize (`schema_version` **1**).

### Fields

| Field | Purpose |
|-------|---------|
| `schema_version` | `1` |
| `store_kind` | `s3` |
| `bucket_prefix` | `s3://bucket/.../ftse-library-cold/` (trailing `/`) |
| `generation_id` | `YYYYMMDDTHHMMSSZ-xxxxxxxx` — immutable snapshot id |
| `parent_generation_id` | Previous generation (delta sync) |
| `git_ref_hint` | Optional short SHA on `main` when manifest was committed |
| `created_at` | ISO-8601 UTC |
| `objects[]` | Cold S3 blobs only: `rel_path`, `sha256`, `bytes`, `s3_key`, `content_addressed` |
| `residency[]` | Per-ticker `git` / `s3`, `residency_since`, `reason` (required; `[]` until first job run) |
| `prefixes[]` | Rolling trees (e.g. `catalogue_explorer/history/`) |
| `stats` | `object_count`, `total_bytes` (must match `objects`) |

### Object key layout (content-addressed)

Default for filing bodies and similar blobs:

```text
objects/sha256/<first-two-hex>/<full-sha256>
```

Helper: `content_addressed_s3_key(sha256)`.

Non-content-addressed keys are allowed when `content_addressed` is `false` (legacy); validation does not force the `objects/sha256/` shape.

## S3 egress and cost (GitHub Actions)

GitHub-hosted runners are **not** on AWS. Downloads from S3 are billed as **internet egress** (~**$0.09/GB** after the account **100 GB/month** free tier), not “same-region minimal.”

| Scenario | Rough monthly cost |
|----------|-------------------|
| Warm Actions cache + **manifest-delta** sync (changed objects only) | **~$1–5** (storage + PUT + modest egress) |
| Full **~1 GiB** uncached pull **20×/day** | **~$45+** egress alone — **unacceptable** |

**Requirements (later PRs):**

1. **Warm Actions cache** on library ingest workflows (keyed by manifest `generation_id` / hash).
2. **`remote-sync --delta-from-cache`** — never re-pull the full cold tree each job.
3. **Ops-monitor (PR10)** — finding **Library cold-store S3 egress budget**: warn when estimated monthly GET egress exceeds a soft cap (initial suggestion **150 GiB/month**; tune after first month).

## Decision-date consistency

Cold objects are **immutable**; ingest writes new `sha256` / keys. The manifest at git commit `C` defines which objects are live on `main` at `C`. Inventory and replay code must pin `generation_id` / as-of semantics (PR11). Missing object → bind failure, not silent pass.

## Rollback

Dual-write and cutover steps include per-step rollback in the Project plan *§6 Migration sequence*. Phase 1 does **not** rely on history rewrite.

## S3 operations

**PR2:** prefix, IAM template, lifecycle — [`library-cold-store-s3.md`](library-cold-store-s3.md).
**Human setup (completed 2026-12-22):** IAM policy attached and lifecycle rules on `BACKUP_S3_URI` bucket — see [library-cold-store-s3.md](library-cold-store-s3.md).

## Out of scope (next PRs)

- **`LibraryStore`** read layer — `value_investor.library_remote` (`LIBRARY_DATA_MODE`, PR3); ingest upload (PR5+)
- **Active-cohort resolver** and **promote/demote job** (PR4a/4b)
- Workflow sparse checkout or `push_library_ingest_artifacts` changes (PR6)
- Dual-write sync (`library_cold_dual_write`, workflow `library-cold-dual-write.yml`) commits `remote_manifest.json`