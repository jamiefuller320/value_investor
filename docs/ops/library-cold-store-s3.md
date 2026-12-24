# Library cold store — S3, IAM, lifecycle (L760 PR2)

Operational setup for the **`ftse-library-cold/`** prefix in the **existing**
tier-1 backup bucket. Code derives URIs from `BACKUP_S3_URI`; no separate
`LIBRARY_S3_URI` secret for v1.

Related: [`library-cold-store.md`](library-cold-store.md) (ADR + residency),
[`data-backup.md`](data-backup.md), deferred **L760**.

## Prefix layout

Given `BACKUP_S3_URI` (example `s3://my-bucket/ftse-value-investor/backups/`):

| URI | Role |
|-----|------|
| `BACKUP_S3_URI` | Weekly tier-1 / code tarballs (unchanged) |
| `{BACKUP_S3_URI}ftse-library-cold/` | Library bulk bytes + manifest-era objects |
| `{BACKUP_S3_URI}ftse-library-cold/monthly/` | Monthly generation pins (same pattern as backup `monthly/`) |
| `{BACKUP_S3_URI}cold-store/universe_filings/` | Universe filing archive packs (unchanged) |

Helpers (tests + later CLI): `value_investor.library_cold_store.library_cold_uri()`.

Content-addressed keys in manifests use **`objects/sha256/…`** (see ADR). S3 object
key = `ftse-library-cold/` + manifest `s3_key`.

```bash
# After BACKUP_S3_URI is set locally:
python3 -c "from value_investor.library_cold_store import library_cold_uri; print(library_cold_uri())"
```

## Credentials and consumers

Reuse the **same** GitHub / CLI credentials as tier-1 backup and universe
filing archive (no new repo secrets for PR2).

| Consumer | How it authenticates | Library cold access (when wired PR3+) |
|----------|----------------------|----------------------------------------|
| **GitHub Actions** | `secrets.BACKUP_S3_URI`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` | Library ingest / maintenance workflows (future); same secret names as [`data-backup.yml`](../../.github/workflows/data-backup.yml) |
| **cron-job.org** | Dispatches workflows; does not hold AWS keys | Indirect via GHA secrets above |
| **Human / laptop CLI** | Export same vars (or `~/.aws/credentials` profile attached to the IAM user) | `aws s3 ls` / `ftse-library` remote commands (future) |

Workflows that already inject `BACKUP_S3_URI` + `AWS_*`: `data-backup.yml`,
`universe-filing-archive-pack.yml`, and (later) library ingest lanes.

## IAM policy (owner applies in AWS)

Template: [`docs/ops/aws/library-cold-store-iam-policy.json`](aws/library-cold-store-iam-policy.json).

Replace placeholders:

| Placeholder | Example |
|-------------|---------|
| `REPLACE_BUCKET` | `my-bucket` |
| `REPLACE_BACKUP_PREFIX` | `ftse-value-investor/backups/` |
| `REPLACE_LIBRARY_COLD_PREFIX` | `ftse-value-investor/backups/ftse-library-cold/` |

**Attach** the policy (or merge statements) to the **existing** IAM user whose
access keys back `AWS_ACCESS_KEY_ID` in GitHub. Do **not** commit access keys.

Minimum S3 actions:

- `s3:ListBucket` on the bucket with prefix condition for backup + library cold
- `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload` on
  `…/backups/*` and `…/backups/ftse-library-cold/*`

Deletion (`s3:DeleteObject`) is **intentionally omitted** until manifest-driven
GC ships (later PR). Unreferenced blobs are removed only by that GC, not by
lifecycle **Expiration** on `objects/`.

### cron-job.org (primary)

GitHub `schedule` (`45 4 * * *`) is backup only. Register **cron-job.org** as primary:

```bash
export CRONJOB_API_KEY=…
export WORKFLOW_DISPATCH_PAT=…
CRONJOB_API_KEY=… WORKFLOW_DISPATCH_PAT=… ./scripts/import_cron_jobs.py --job library-cold-dual-write --job library-cold-dual-write-catchup
```

| Job key | Title | UTC | Notes |
|---------|-------|-----|-------|
| `library-cold-dual-write` | FTSE library cold dual-write (daily) | `45 4 * * *` | Nightly maintenance; always runs when S3 secrets set |
| `library-cold-dual-write-catchup` | FTSE library cold dual-write catch-up | `0 0,3,6,9,12,15,18,21 * * *` | Dispatches with `catchup_only_if_incomplete`; skipped when `sync.complete=true` |

Merges that touch `scripts/import_cron_jobs.py` or `library-cold-dual-write.yml`
re-import via [`import-ingest-crons.yml`](../../.github/workflows/import-ingest-crons.yml).

GitHub `schedule` backups use concurrency group `library-cold-dual-write-backup`
and `backup_guard` (`scripts/schedule_backup_guard.js`) so a cron-job.org
`workflow_dispatch` that already covered the slot does not start a second
~100m S3 re-list. Catch-up GitHub backup is offset to **`15 */3 * * *`** (primary
at :00 UTC).

Dry-run: `./scripts/import_cron_jobs.py --job library-cold-dual-write --dry-run --json`

### Dual-write progress and checkpoints (workflow)

The bulk upload can exceed one runner slot. Each run:

1. **Lists** existing keys under `{library_cold}objects/sha256/` once (resume without per-object `HeadObject` when the list succeeds).
2. **Upload time budget** — stops before the 120m job timeout with a **25m end reserve** (setup drift + final `gha_commit_artifacts.sh`). On GitHub Actions the deadline is `GITHUB_RUN_STARTED_AT` + timeout − reserve; locally / override via `LIBRARY_COLD_MAX_UPLOAD_SECONDS` (default **5700** = 95m). Writes `remote_manifest.json` and `library_cold_dual_write.json` with `complete`, `keys_done`, `unique_keys_total`, and `stopped_early` / `stop_reason`. Exit 0 on budget stop so the final commit step runs.
3. **In-run checkpoint commits** — while uploading, every **20 minutes** or **500** newly confirmed content keys (whichever first; override with `LIBRARY_COLD_CHECKPOINT_SECONDS` / `LIBRARY_COLD_CHECKPOINT_KEYS`), the job rewrites the two JSON files and **commit/pushes** them (`git -c user.name=…` / `user.email=…` for `github-actions[bot]`; workflow also sets `git config` before upload). Push uses `fetch` + `rebase` onto `origin/main`, bounded retries, never force-push. A failed checkpoint push is logged and **does not** stop upload; unpushed commits are **`git reset --soft origin/main`** so artifact files stay staged for the next checkpoint or final commit (`LIBRARY_COLD_CHECKPOINT_PUSH=0` disables pushes).
4. **Final commit** — `gha_commit_artifacts.sh` always runs (`if: always()`) for a last overlay/push after the upload step finishes or stops on budget.

Successive nightly (04:45 UTC) and **catch-up** runs (every 3h at :00 UTC while `library_cold_dual_write.json` → `sync.complete` is false) converge: skip-existing uses the S3 listing plus the committed manifest. GitHub schedules `45 4 * * *` and **`15 */3 * * *`** as backups; `backup_guard` skips when the primary already succeeded for that slot. The catch-up schedule gate exits immediately when `complete=true`. Primary dispatches queue on `library-cold-dual-write` (`cancel-in-progress: false`).

### `keys_done` vs manifest `objects[]` (not a bug)

| Metric | Meaning |
|--------|---------|
| `keys_done` / `unique_keys_total` | Unique **content-addressed** blobs processed for every cold candidate path under `docs/data/library/` (upload or skip). |
| `manifest_objects_committed` | Rows in `remote_manifest.json` after the active-cohort **S3 residency** filter and the S3-confirmation guard. |

Upload walks **all** cold-store candidate files. The manifest lists only tickers the active cohort marks **`residency=s3`** ([`object_allowed_in_manifest`](../../src/value_investor/library_active_cohort.py)). Git-hot names may still be uploaded to S3 (deduped by hash) but do not appear in `objects[]`. Status also records `manifest_unique_keys_eligible` (hashes for cohort-eligible paths) to compare with `keys_done`.

Run **51573671106** (2026-12-24): checkpoint pushes **failed on `git rebase` conflicts** on `remote_manifest.json` while `main` moved (catalogue-explorer commits), not bare non-fast-forward after a successful rebase. Checkpoint push now **overlays** the two JSON files onto fresh `origin/main` (no rebase) with more attempts and jittered backoff; failed checkpoints restage artifacts for the final `gha_commit_artifacts.sh` step.

### Connectivity probe (workflow)

`library-cold-dual-write.yml` → **Run workflow** with **`probe_only: true`**: lists
`{library_cold_uri}`, writes `_probe/<GITHUB_RUN_ID>.txt`, reads it back, prints
`PROBE … PASS/FAIL` per step. No bulk upload or manifest commit. Markers are left
in S3 (IAM has no delete). The workflow installs **`pip install -e '.[s3]'`**
(via `scripts/gha_pip_install.sh`) so boto3 is available; without it, probe/sync
print `PROBE boto3: FAIL` / `SYNC boto3: FAIL` and exit non-zero.

## Verify (human, after policy apply) {#verify-human-after-policy-apply}

```bash
export AWS_DEFAULT_REGION=eu-west-2   # match secrets
export BACKUP_S3_URI=s3://my-bucket/ftse-value-investor/backups/
COLD="$(python3 -c "from value_investor.library_cold_store import library_cold_uri; print(library_cold_uri())")"
aws s3 ls "$COLD"
# Optional write probe (empty marker; delete manually if created):
# echo ok | aws s3 cp - "${COLD}_l760-pr2-probe.txt" && aws s3 rm "${COLD}_l760-pr2-probe.txt"
```

## Lifecycle rules

Tier-1 weekly tarballs under `BACKUP_S3_URI` still follow [`data-backup.md`](data-backup.md#s3-upload-optional) (90d root, 365d `monthly/`). Library cold differs on **`objects/`** because blobs are content-addressed and immutable while a manifest references them.

| Prefix (under bucket) | Current-object expiration | Notes |
|----------------------|---------------------------|-------|
| `…/backups/ftse-library-cold/objects/` | **None** | `objects/sha256/…` — written once; **do not** set `Expiration.Days` or live bodies disappear while still referenced. Lifecycle: **noncurrent** versions **90d**, **abort incomplete MPU 7d**. Orphans: manifest GC (later PR). |
| `…/backups/ftse-library-cold/monthly/` | **365 days** | Monthly manifest / generation pins (future `remote-sync` / ops drill) |

Example lifecycle JSON for the AWS CLI / console import:
[`docs/ops/aws/library-cold-store-lifecycle.example.json`](aws/library-cold-store-lifecycle.example.json).

Replace placeholders with path segments from `library_cold_prefix_under_backup()`:

| Placeholder | Suffix |
|-------------|--------|
| `REPLACE_LIBRARY_COLD_OBJECTS_PREFIX` | `{cold_prefix}objects/` |
| `REPLACE_LIBRARY_COLD_MONTHLY_PREFIX` | `{cold_prefix}monthly/` |

Console setup:

1. Rule **library-cold-objects** — prefix = `{library_cold}objects/` — **no**
   current-object expiration; noncurrent version expiration **90** days; abort
   incomplete multipart uploads **7** days.
2. Rule **library-cold-monthly-pins** — prefix = `{library_cold}monthly/`, expire
   current objects after **365** days.

Manifest-referenced objects are the source of truth; only manifest-driven GC may
delete unreferenced `objects/` keys.

## Egress

GitHub-hosted runners download over the **internet** (~$0.09/GB egress after free
tier). Hot residency (`git`) and delta sync (later PRs) limit library cold GETs;
see ADR § S3 egress.

## Out of scope (PR2)

- `LibraryStore` upload/download (PR3+)
- New GitHub secrets beyond existing `BACKUP_S3_URI` / `AWS_*`
- Ops-monitor egress budget finding (PR10)