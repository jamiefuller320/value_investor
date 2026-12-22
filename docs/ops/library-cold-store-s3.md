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
GC is specified; lifecycle expiration handles orphan cleanup.

### Verify (human, after policy apply) {#verify-human-after-policy-apply}

```bash
export AWS_DEFAULT_REGION=eu-west-2   # match secrets
export BACKUP_S3_URI=s3://my-bucket/ftse-value-investor/backups/
COLD="$(python3 -c "from value_investor.library_cold_store import library_cold_uri; print(library_cold_uri())")"
aws s3 ls "$COLD"
# Optional write probe (empty marker; delete manually if created):
# echo ok | aws s3 cp - "${COLD}_l760-pr2-probe.txt" && aws s3 rm "${COLD}_l760-pr2-probe.txt"
```

## Lifecycle rules (mirror tier-1 backup)

Same retention model as [`data-backup.md`](data-backup.md#s3-upload-optional):

| Prefix (under bucket) | Retention | Notes |
|----------------------|-----------|-------|
| `…/backups/ftse-library-cold/objects/` | **90 days** | Rolling content-addressed blobs (`objects/sha256/…`) |
| `…/backups/ftse-library-cold/monthly/` | **365 days** | One pin per calendar month (future `remote-sync` / ops drill) |
| Other keys under `…/ftse-library-cold/` (non-`objects/`) | **90 days** | Optional third rule if non-object keys land at prefix root |

Example lifecycle JSON for the AWS CLI / console import:
[`docs/ops/aws/library-cold-store-lifecycle.example.json`](aws/library-cold-store-lifecycle.example.json).

Replace placeholders with path segments from `library_cold_prefix_under_backup()`:

| Placeholder | Suffix |
|-------------|--------|
| `REPLACE_LIBRARY_COLD_OBJECTS_PREFIX` | `{cold_prefix}objects/` |
| `REPLACE_LIBRARY_COLD_MONTHLY_PREFIX` | `{cold_prefix}monthly/` |

Console setup (same as backup):

1. Rule **library-cold-rolling** — prefix = `{library_cold}/objects/` (or entire
   cold prefix **excluding** `monthly/` if you use a single rule), expire **90** days.
2. Rule **library-cold-monthly** — prefix = `{library_cold}monthly/`, expire **365** days.

Manifest-referenced objects are the source of truth; lifecycle is a safety net for
unreferenced keys only.

## Egress

GitHub-hosted runners download over the **internet** (~$0.09/GB egress after free
tier). Hot residency (`git`) and delta sync (later PRs) limit library cold GETs;
see ADR § S3 egress.

## Out of scope (PR2)

- `LibraryStore` upload/download (PR3+)
- New GitHub secrets beyond existing `BACKUP_S3_URI` / `AWS_*`
- Ops-monitor egress budget finding (PR10)