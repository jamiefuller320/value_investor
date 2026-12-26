# IR allowlist reachability (daily probe)

Third-party IR URL availability is no longer a **gating** CI concern. PR/push CI
and **main nightly** both run `pytest -m "not live_network"`. Live body fetches
for hunter-seeded allowlist URLs run once per day inside ops-monitor instead.

Serves P1 ingest visibility: dead URLs, host-wide blocks, and validated alternates
surface in `ops_status.json` without turning nightly red.

## Failure classes

| Class | Typical signal | Auto-heal |
| --- | --- | --- |
| `canonical_known` | Dead URL with an entry in `_IR_ALLOWLIST_URL_CANONICAL` | Yes — `apply_known_canonical_allowlist_repair` (swap fetch target; primary list entry can stay) |
| `promote_alternate` | Host block or URL gone; another URL on a different host passes `live_fetch_hunter_urls` for the same ticker/period | Yes — append alternate to `_BUILTIN_IR_URLS` (original URLs kept) |
| `host_block` | HTTP 401/403/451 | Warn — also feeds `source_host_health.json`; heal only when a validated alternate exists |
| `url_gone` | HTTP 404/410 | Warn — heal when canonical or alternate validates |
| `validation` | Body too short / title gate | Warn — heal only when an alternate validates |
| `transport` | Timeout, TLS flake | Omitted from the daily finding (not actionable host outages) |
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
| | **IR allowlist source heals applied** (info after auto-fix) | `ops_warning` |

One summary lists failure classes, unreachable **hosts** and **tickers**, and
pending swaps. `auto_fixable=True` only when a safe heal path is queued in the
store (`healable` rows). `apply_auto_fixes` runs those heals once; swaps are
recorded in the finding action and in `docs/data/source_allowlist_reachability.json`.

Companion: `check_source_host_health` (host-level block registry).

## Store

`docs/data/source_allowlist_reachability.json` — last probe rows, unreachable
hosts, and any heals applied. Committed with ops-monitor
(`scripts/gha_commit_ops_monitor.sh`).

## CLI (drill-down)

```bash
# Same probe as the daily check (no ops_status write)
ftse-ops-monitor probe-ir-sources --json

# Apply canonical / validated alternates to filings.py
ftse-ops-monitor probe-ir-sources --apply
```

## Probe scope

Default tickers: those referenced in `test_*_has_fetchable_ir` in
`tests/test_research_filings.py`, plus the nine sti SGX live regressions and
`ASY.L` / `PEBB.L`. All allowlist URLs per ticker are probed with
`live_fetch_hunter_urls` (same bar as the hunter merge gate).