# Memo cited sources (N289)

**Status:** active (2026-12-28).  
**Related:** [llm-live-path-evidence.md](llm-live-path-evidence.md), [strategy-book-observe.md](strategy-book-observe.md).

## Rule

Every source an **observe** or **forward** strategy-book memo relies on must be
reproducible from git at decision time:

- Either the bytes are already on the commit path (usual `docs/data/research/.../sources/` or library shard paths), or
- `memo_generation_provenance.json` beside the memo records each cited file's
  `sha256` and those paths are included in the job's `written_paths` so the
  forward / ops-monitor commit publishes them.

Missing or stale provenance **fail-closes** memo-led ranking scores that depend
on filing-body cites (`memo_cited_sources` gap).

## Generation

`research.runner._process_ticker` writes `memo_generation_provenance.json` after
each memo when `cwd` is set. `FTSE_MEMO_JOB` labels the job
(`strategy_book_memo_job`, `strategy_book_memo_ranking_shadow`, …).

`default_memo_runner` adds provenance and any unpublished cited source paths to
`written_paths`. Forward and ops-monitor commits no longer strip `/sources/`
paths from explicit `written_paths` lists.

## Audit

```bash
ftse-memo-cited-sources --repo-root .
ftse-memo-cited-sources --json
```

Scans strategy-book memo logs, compares decision-time `inputs` hashes under
`/sources/` to git at the run commit, and checks structured memo body cites.

## Ops monitor

`check_memo_cited_sources` after the memo-ranking shadow check. Emits:

- **Memo cited sources provenance (observe)** — info when no gaps
- **Memo cited sources not reproducible from git** — warn when any gap (`auto_fixable=false`)