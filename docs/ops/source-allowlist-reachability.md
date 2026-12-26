# IR allowlist reachability (daily probe)

Third-party IR URL availability is no longer a **gating** CI concern. PR/push CI
and **main nightly** both run `pytest -m "not live_network"`. Live body fetches
for hunter-seeded allowlist URLs run once per day inside ops-monitor instead.

Serves P1 ingest visibility: dead URLs, host-wide blocks, and validated alternates
surface in `ops_status.json` without turning nightly red.

## Failure classes

| Class | Typical signal | Auto-heal |
| --- | --- | --- |
| `canonical_map` | Dead URL with a known canonical replacement that passes live fetch | Queue `hunter_url_repair` with `heal_action=canonical_map` |
| `promote_alternate` | Host block or URL gone; another URL on a different host passes `live_fetch_hunter_urls` for the same ticker/period | Queue `hunter_url_repair` with `heal_action=promote_alternate` (original URLs kept when the PR lands) |
| `host_block` | HTTP 401/403/451 | Warn — also feeds `source_host_health.json`; queue only when a validated alternate exists |
| `url_gone` | HTTP 404/410 | Warn — queue when canonical or alternate validates |
| `validation` | Body too short / title gate | Warn — queue only when an alternate validates |
| `transport` | Timeout, TLS flake | Omitted until **3+ consecutive daily** failures on the same URL, then listed as chronic transport |
| `publisher_reject` | `_is_non_filing_publisher_url` | Warn — needs a new source route (hunter), not a silent swap |

**Not auto-healed:** bot walls with no alternate PDF on another host (for example
`links.sgx.com` 403 from GitHub/Azure egress with no issuer mirror). Queued
hunter work or a fetch relay remains the path — see deferred idea **SGX / cloud
blocked issuer-mirror hunt**.

## Ops finding

| Check | Title | Lane |
| --- | --- | --- |
| `check_source_allowlist_reachability` | **IR allowlist sources unreachable** (warn) | `ops_warning` |
| | **IR allowlist source probe failed** (warn on crash) | `ops_warning` |
| | **IR allowlist source repairs queued** (info after task queue) | `ops_warning` |

One summary lists failure classes, unreachable **hosts** and **tickers**, chronic
transport streaks, and pending validated swaps. `auto_fixable=True` when a safe
heal path is ready (`healable` rows). `apply_auto_fixes` **queues**
`hunter_url_repair` tasks (via `draft_validated_allowlist_repair_task`) — it does
**not** edit `research/filings.py` on the ops-monitor runner. Mark the finding
**fixed** only after the reviewed repair is present in `filings.py` (landed PR).

Companion: `check_source_host_health` (host-level block registry).

## Store

`docs/data/source_allowlist_reachability.json` — last probe rows, transport
streaks, rotation cursor, and queued repair metadata. Committed with ops-monitor
(`scripts/gha_commit_ops_monitor.sh`).

## CLI (drill-down)

```bash
# Same probe as the daily check (dry-run; no ops_status write)
ftse-ops-monitor probe-ir-sources --json

# Queue hunter_url_repair tasks for validated alternates
ftse-ops-monitor probe-ir-sources --apply
```

## Probe scope

Priority (allowlist names only), in order:

1. Strategy-book primary holdings
2. Recent strategy-book signal-day names (memo log)
3. Strategy-book observe open positions
4. Paper holdings
5. Library buy tier (`library_decision_input_inventory.json`)
6. FTSE feeder buy tier (`latest.json` buy / strong_buy)

Then a **bounded rotating slice** of the remaining allowlist (request and time
budgets apply). No regex over test files and no hard-coded ticker sets.