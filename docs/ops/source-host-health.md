# Source host health (blocked cloud fetches)

Some issuer IR hosts refuse datacenter IPs outright. From a GitHub runner or a
cloud VM every URL answers HTTP 403, often the home page too, while the same
URLs work from a home connection. Retries do not help. A few hosts return HTTP
200 with an HTML WAF or SSO shell instead of the PDF; the daily probe and
`fetch_filing_body` treat those as refusals (`fetch_shell_blocks_body` in
`research/filings.py`). `www.emarketstorage.it` also answers 403 to the ingest
`User-Agent`; `user_agent_for_url` upgrades to a browser UA where that alone
helps. Without a record of a true host-wide block, ingest burns retries on those
hosts, the allowlist rows get marked unfetchable, and CI would stay red without
the registry. Main nightly no longer runs `live_network` tests; host blocks are
reported here and IR body probes run under
[source-allowlist-reachability.md](source-allowlist-reachability.md).

Serves P1 input quality: a blocked host on a holding or buy-tier name is named
in ops-monitor with the alternative source that can still carry it.

## Registry

`docs/data/source_host_health.json`, keyed by host. Shared CDNs that block per
issuer (`*.q4cdn.com`) are keyed by host plus the issuer path segment, e.g.
`s202.q4cdn.com/886546970` (KPN), because other tenants on the same host serve
normally.

| Field | Meaning |
| --- | --- |
| `status` | `blocked` (confirmed by the probe), `suspect` (refusals seen, not confirmed), `clear` |
| `first_seen` | First refusal of the current block (reset when an entry clears and blocks again) |
| `last_checked` / `probe` | Last daily probe and the statuses it saw for the root and the URL |
| `http_status`, `root_status` | Last refusal status; the root's, when the root was refused |
| `blocked_urls` | Up to five distinct refused URLs |
| `consecutive_blocks` | Daily probes in a row that confirmed the block |
| `tickers` | Allowlist tickers whose URLs sit on the host |
| `cleared_at` | When the probe last saw the host serve again |

`links.sgx.com` is **blocked** from GitHub Actions / cloud egress (HTTP 403) for
the nine STI IR allowlist regression tickers. Canonical allowlist URLs stay on
SGX; fetch rewrites to validated issuer IR mirrors when the host is blocked —
see `research/sgx_issuer_mirror.py` and L765.

Seeded 2026-12-05 from a probe run on a cloud VM: `www.emarketstorage.it`
(AZM.MI CONSOB PDFs; superseded by `backend.azimut.it` statutory PDFs in the IR
allowlist), `s202.q4cdn.com/886546970` and `ir.kpn.com` (KPN.AS —
datacenter IP block; IR allowlist now pins `filings.xbrl.org` ESEF annual xhtml
instead). `first_seen` for the q4cdn entry is the first nightly failure of their
live tests (run 46505922792, 2026-11-30 20:25 UTC).

## Writers

- **Ingest:** `fetch_filing_body` records each 401/403/451 it receives
  (`observe_block`). An observation alone only makes a host `suspect`: one run's
  refusals can be rate limits.
- **Daily probe:** ops-monitor `check_source_host_health` re-checks each
  `suspect` or `blocked` host: its root and one allowlisted URL (a second URL when
  the root cannot confirm). Blocked when the URL is refused and either the root
  is refused or two distinct URLs are. A 2xx on the URL clears it, as does a 404
  with a reachable root (a moved file, not a block). Network errors leave the
  status unchanged and set `last_error`.

## Readers

- **Ingest:** `fetch_filing_body` returns at once for a blocked host, and the IR
  allowlist body fetch makes no attempts for it (retry log outcome
  `host_blocked`). The row is not marked unfetchable, so it is fetched again once
  the probe clears the host. Other configured sources for the name (ESEF, XBRL,
  Companies House, SEC, exchange feeds) carry on as usual.
- **Tests:** `tests/conftest.py` points the registry at a per-test temp file, so
  mocked refusals never touch the committed one. A `live_network` test that calls
  `fetch_filing_body` for a host the committed registry lists as blocked is
  skipped with the entry as the reason, e.g. `source host blocked:
  www.emarketstorage.it is registered blocked in docs/data/source_host_health.json
  (HTTP 403 since 2026-11-30, last checked 2026-12-05)`. The nightly goes green
  while the block stays visible in ops-monitor.

## Ops finding

**Source hosts blocking cloud fetches** (warn, `auto_fixable=false`, category
`ingest`): blocked hosts with days blocked, consecutive probes and affected
tickers. When any affected ticker is a holding or buy-tier name (decision-input
inventories, strategy-book open positions) the summary leads with
"Investment-used names affected" and the alternative source:

- `.L`: Companies House statutory accounts and RNS via Investegate
- EU listings (`.AS`, `.MI`, `.PA`, `.DE`, …): filings.xbrl.org ESEF annual
  report (annual EPS via the XBRL source, PR #1529) and the ESEF/OAM sources
- US: SEC EDGAR; `.AX`: ASX announcements

A probe crash becomes **Source host health probe failed** (warn). No ingest,
rememo or engineering task follows from either finding. A fetch relay for
blocked hosts is queued (`ftse-defer list`, "Fetch relay for IR hosts that block
cloud IPs").

## CLI

None needed: the check runs inside the daily ops-monitor and the registry is
committed with `ops_status.json` (`scripts/gha_commit_ops_monitor.sh`). For a
local re-check:

```bash
python -c "from value_investor.ops_monitor import check_source_host_health as c; print(c())"
```
