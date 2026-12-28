# Memo model comparison

**Owner decision (2026-11-10):** "Lets do a side by side comparison on a limited number of names." The aim is to compare memo quality between the current memo model and a stronger one before deciding whether to switch.

**Strategy part served:** the memo bind and the research-verdict block (registration [section 2](strategy-book-registration.md) and [section 11](strategy-book-registration.md#11-data-compute-and-the-launch-queue)). A failed verdict blocks the entry (`memo_blocked`) and is a thesis break, so the model that writes the signal-day memo changes which entries the book makes.

**Amended to rule v2 on 2026-11-10, before any memo existed.** Owner: "yes please" to adding an LLM judge and reducing the owner's role to a calibration sample. See [Amendment: rule v2](#amendment-rule-v2-2026-11-10).

**Observe-only.** Nothing here writes the research store, `strategy_book_memo_log.jsonl`, the forward book, a screen row or any decision path. `influences_live` is false. The strategy-book memo job (`strategy_book_memo_job.py`) is not modified or imported for its runner.

## Models

| Role | Model | Estimated $ per memo |
|------|-------|----------------------|
| Incumbent | `composer-2.5` (hard-coded in the memo job; also `policy.json` `research_model`) | 0.40 (registration section 11) |
| Challenger | `grok-4.6`, the strongest `grok-*` with a rate in `agent_model_policy.MODEL_API_RATES` | 1.04 (0.40 scaled by list rates, `model_ab.estimate_model_memo_usd`) |
| Judge (rule v2) | `gpt-5.6-luna` (OpenAI family) | 0.94 per judge call, same scaling |

**Runtime check (2026-11-10).** `Cursor.models.list` with the `CURSOR_API_KEY_V2` key listed `composer-2.5`, `grok-4.5`, `grok-4.6` and a newer `grok-4.7`. `grok-4.7` had no rate in `agent_model_policy` then, so it is not the challenger here. The rate was added on 2026-12-01 for the separate [grok-4.7 comparison](#grok-47-comparison-l701) (L701). This comparison's challenger stays `grok-4.6`, pinned in code so the new rate cannot retarget it. The legacy `CURSOR_API_KEY` in the agent VM was rejected ("Invalid User API Key"). The workflow uses `CURSOR_API_KEY_V2` first, as memo-backfill does. Each generation run re-lists the models and fails closed, with no model call, if either id is missing. The ids it saw are stored in `status.json` → `runtime_models`.

## Amendment: rule v2 (2026-11-10)

**Owner decision (2026-11-10):** "yes please" — amend the comparison before any results are seen: add an LLM judge, and reduce the owner's role to rating a calibration sample.

**Integrity check at amendment (11:47 UTC, 2026-11-10).** Generation had never run:

- The comparison PR ([#1354](https://github.com/jamiefuller320/value_investor/pull/1354)) was still open, so `memo-model-comparison.yml` was not on `main` and had no runs (`gh run list --workflow memo-model-comparison.yml` returned "workflow not found on the default branch").
- The store held only `manifest.json`. There was no `status.json`, memo, `results.json`, `review.md` or `ratings.json`.

So no memo, score or result existed when the rule changed, and nobody had seen any. The name selection (rule v1 below) is unchanged.

**How the amendment is enforced.** `ftse-memo-model-comparison amend --apply` wrote `decision_rule_version: "v2"`, an `amendment` block (date, owner quote, the state above), a `judge` block and the judge budget into `manifest.json`. It refuses once any generation output exists. Generation and the judge both refuse, with no model call, unless the manifest says rule v2. So a v1 run cannot happen from this code.

### Judge

- **Model:** `gpt-5.6-luna`, from a third family (OpenAI): not Cursor/Composer and not xAI/Grok. On 2026-11-10 the `CURSOR_API_KEY_V2` model list offered stronger third-family models (`claude-opus-5-5`, `claude-sonnet-5-5`, `gpt-5.5`), but none has a rate in `agent_model_policy.MODEL_API_RATES`. The third-family models that are both listed and rated are `gpt-5.6-luna`, `gpt-5.4-mini`, `gpt-5.4-nano`, `gpt-5-mini`, `claude-haiku-4-5`, the three Gemini flash models, `kimi-k2.7-code` and `glm-5.2`. `gpt-5.6-luna` is the newest and highest-rated of the GPT and Claude ones. No rate was added.
- **Runtime check:** each judge run re-lists models with the key and refuses, with no call, unless the judge is listed, has a rate, and its family is neither Cursor, xAI nor either compared model's family (`check_judge_model`).
- **Blind:** the judge sees labels A and B only. There are no model names (any model or vendor name inside memo text is replaced by `[model]`), no cost and no timing.
- **Both orders:** every pair is judged twice: order `AB` shows stored memo A first; order `BA` shows stored memo B first. Each call's labels are mapped back to the stored labels.
- **Same inputs:** the agent's working folder is the pair's generation snapshot. The judge re-checks the snapshot digest and refuses a pair whose sources changed since generation. Generation records the commit it read the sources at (`inputs.git_commit`, only when the sources folder is tracked and unchanged there). The judge usually runs on a later checkout, so when the live folder no longer matches, it rebuilds the snapshot from that commit (`git archive`, fetching the commit if the shallow checkout lacks it) and records `restored_from`. Only a rebuild that matches the generation digest is judged. (Added 2026-11-29: the first comparison lost three of its twelve pairs to this refusal; all three rebuild exactly from git.)
- **Rubric:** the owner's 1–15 rubric (`evidence`, `thesis_break`, `verdict_justified`, each 1–5), plus `preferred` A, B or tie.
- **Structured evidence (LLM evidence rule):** JSON with a score, a reason and at least one verbatim quote per score (source `memo` or a path in the snapshot), a preference reason, and the claims it checked. Each call is written to `judgements/<slug>/<order>.json` with the raw reply, the parsed JSON, schema problems, the prompt's SHA-256, and a check of whether each quote it cited appears in the memo or file it named. A reply that fails the schema counts as a failed attempt. Each order gets two attempts. A retry after an unusable reply tells the judge what was wrong with it (the first three schema or JSON problems).
- **JSON repair (added 2026-12-05):** the judge sometimes drops the closer of `scores` (or of `scores.A` too), so the reply fails at its very end. When decoding fails at the end of the text, outside any string, the parser appends the missing closers and moves the schema keys left nested by the dropped closer (`preferred`, `preference_reason`, `claims_checked`, memo `B`) back to their only legal place. The schema check is unchanged. **Stray closers (added 2026-12-09):** an error before the end of the text is repaired only when a closer does not match its open bracket (the KLR.L reply of 2026-11-12 had an extra `]`). The parser tries swapping each mismatched closer for the right one, then dropping it (at most two), then the end-of-text repair, and keeps the result only if it passes the schema check. Any other error before the end of the text is never repaired. The judgement records `json_repaired` and `json_repair` (closers appended, `swapped` or `dropped` closers, keys moved, original error).
- **Empty replies (added 2026-12-09):** an empty reply is a transport failure, not a judgement. It still counts as an attempt and is charged, but an order with an empty reply gets one call beyond the two attempts (`JUDGE_EMPTY_REPLY_RETRIES`; `judge_status.json` → `empty_replies`). A stored empty failure at the cap from before this change also gets the extra call (Grok-4.7 SNDK `BA`, 2026-12-08): `due_for_judge` treats a judge already at `ready_for_calibration` as due while such a retry is owed, unless the owner has started rating (`ratings.json`), recorded a decision other than `usable-data-v1`, or the judge cap cannot pay for the call. Grok-4.7 was at $28.20 of $29, so its SNDK `BA` retry waited until the owner raised the cap to $40 on 2026-12-12.
- **Salvage (no model call):** each judge run first re-reads failed replies already on file. One whose recorded inputs digest is the pair's generation digest and that now passes is marked ok with `salvaged_at`, `salvaged_from_problems`, a fresh quote check and `salvage_inputs`. Attempts and spend are untouched, including for orders already at two attempts. When generation recorded no commit, salvage searches the sources folder's git history (up to the judgement time, newest 40 commits) for one with the generation digest. Once the owner has started rating (`ratings.json`) or a decision exists, the judge results, calibration sample and review stay as rated; extra judged pairs are counted in `judge_status.json` → `frozen_after_owner_ratings` and named in the ops finding. Using them needs a fresh calibration sample (owner call).
- **Cap-blocked retry (added 2026-12-12):** a retry the judge cap cannot pay is not silent. Ops-monitor raises **Memo model comparison judge retry blocked by cap** (warn, prefixed per comparison) naming the orders owed and the cap that would pay them, until the owner raises the cap or accepts the gap.
- **Order consistency:** a preference counts only if both orders pick the same stored memo. Otherwise the pair is a tie. Rubric scores are the mean of the two orders.

### Owner calibration sample

The judge step picks the sample (`calibration.json`, rule in `CALIBRATION_RULE`):

1. every judged pair where the judge's order-consistent preference is A or B and the **mechanical direction** is the other label. Mechanical direction is the memo with fewer hallucination flags, then the higher quote resolution rate; otherwise none;
2. every pair where one memo's verdict **blocks the entry** and the other's does not;
3. if fewer than **4**, top up from the remaining judged pairs: non-tie judge preferences first, then the rest, each in ascending `sha256("<comparison_id>|<slug>|calibration")` order.

`review.md` and `ratings_template.json` cover only the sample. They do not show the judge's scores or why a pair was sampled.

### Decision rule v2 (pre-declared 2026-11-10, before any results)

The outcome is **switch** only if every check holds:

1. At least **10 of 12** pairs are complete: both memos and both judge orders valid.
2. The judge's order-consistent preference favours the challenger on at least **8** pairs and the incumbent on at most **3**. On a book-effect disagreement where the owner has a non-tie preference, the owner's pick replaces the judge's.
3. The judge's mean rubric total (out of 15, mean of both orders) for the challenger beats the incumbent's by at least **1.0**.
4. The challenger's quote resolution rate is **at least** the incumbent's (unchanged).
5. The challenger has **no more** hallucination flags than the incumbent (unchanged).
6. On book-effect disagreements, the challenger is preferred at least as often as the incumbent, using the owner's pick where it governs.
7. 35 memos a week at the challenger's cost per memo fit inside `budget.strategy_book_memo_raise` ($40 a week) (unchanged).
8. **Judge calibration holds:** the sample has at least 4 pairs, all rated, and the owner's preference (A, B or tie) equals the judge's on at least `ceil(0.75 × sample)` of them:

| Sample size | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|-------------|---|---|---|---|---|---|----|----|----|
| Agreements needed | 3 | 4 | 5 | 6 | 6 | 7 | 8 | 9 | 9 |

`decision.json` records `judge_trusted: true` when check 8 holds, so a later comparison (for example the queued `grok-4.7` challenger, L701) can reuse a calibrated judge.

**If calibration holds** (`governing: judge`):

- **keep:** at least 10 pairs are complete, and either the judge prefers the incumbent at least as often, or the challenger has more hallucination flags;
- **inconclusive_keep:** anything else.

**If calibration fails** (`governing: owner_sample`), the owner's ratings on the sample decide. The outcome is **switch** only if the owner's preference is overwhelmingly for the challenger: challenger on at least `ceil(0.75 × sample)` sample pairs, incumbent on none, and a mean owner rubric gain of at least 1.0. Checks 1, 4, 5, 6 and 7 must also hold. Otherwise:

- **keep:** at least 10 pairs are complete, and either the owner prefers the incumbent at least as often on the sample, or the challenger has more hallucination flags;
- **inconclusive_keep:** anything else.

`composer-2.5` stays on keep and inconclusive_keep. A switch still needs owner approval and an `operational_switches` row (see [below](#decision-rule-v1-superseded-2026-11-10)).

## Names (rule v1, frozen 2026-11-10)

`ftse-memo-model-comparison select --before 2026-11-10 --apply` wrote `docs/data/memo_model_comparison/manifest.json`. It refuses to overwrite an existing manifest, so the set is fixed before any memo exists.

**Rule v1.**

- **Markets:** FTSE 350, plus the three graduated library markets with the most candidates (ties broken by market id).
- **Session:** each market's newest chart bar before the selection date, with the gate verdicts in force on that session.
- **Candidate:** a buy-tier row (`buy` or `strong_buy`) on that session's screen that meets all of these:
  - its research home is that market (library names deduplicated with `research_home_market`);
  - its filings index has key filing bodies on disk at selection time;
  - it has a 14-day RSI on the session.
- **Quotas:** FTSE 4, then 3, 3 and 2 for the library markets.
- **Contrast slot:** in each market, one slot goes to a gate-flagged candidate (operating decline not `clear`, or sector not `sound`). A scored `declining` or `headwind` verdict is preferred over `insufficient_data`.
- **Other slots:** unflagged candidates nearest the entry rule. Primary entry first, then the alternative entry, then lowest RSI, then ticker.
- **Short buckets** fill from the other bucket.

The bodies test reads the index as it is at selection time, not the strategy book's point-in-time bind. On 2026-11-10 the FTSE filings indexes had been re-scanned that morning, so the point-in-time bind would have excluded every FTSE name for the 2026-11-06 session even though the bodies were on disk. That dating issue is logged as a deferred fragment.

The pool held 65 candidates on FTSE 350 (session 2026-11-06), 128 on S&P 500, 31 on ASX 200 and 29 on Nasdaq 100 (sessions 2026-11-09).

| Market | Ticker | Name | Bucket | Signal | Decline / sector | Primary / alt entry | RSI | Bodies |
|--------|--------|------|--------|--------|------------------|---------------------|-----|--------|
| ftse350 | SCT.L | Softcat plc | near_entry | buy | clear / sound | yes / yes | 29.73 | 67 |
| ftse350 | VLX.L | Volex plc | near_entry | buy | clear / sound | yes / yes | 32.29 | 59 |
| ftse350 | KLR.L | Keller Group plc | near_entry | buy | clear / sound | no / yes | 35.75 | 78 |
| ftse350 | BP.L | BP p.l.c. | gate_flagged | buy | clear / headwind | no / yes | 37.3 | 23 |
| sp500 | FIS | FIS | near_entry | strong_buy | clear / sound | yes / yes | 29.44 | 21 |
| sp500 | SNDK | SNDK | near_entry | buy | clear / sound | no / yes | 30.01 | 22 |
| sp500 | ADM | ADM | gate_flagged | buy | declining / sound | yes / yes | 22.94 | 51 |
| asx200 | PLS.AX | PLS.AX | near_entry | buy | clear / sound | no / no | 42.15 | 24 |
| asx200 | AAI.AX | AAI.AX | near_entry | strong_buy | clear / sound | no / no | 50.77 | 61 |
| asx200 | WDS.AX | WDS.AX | gate_flagged | buy | declining / headwind | no / yes | 37.69 | 169 |
| nasdaq100 | STX | STX | near_entry | buy | clear / sound | no / yes | 31.96 | 69 |
| nasdaq100 | FANG | FANG | gate_flagged | strong_buy | declining / headwind | yes / yes | 33.17 | 23 |

Five names were on the primary entry (RSI below 35 at a 10-session low) and ten on the alternative. ASX had no unflagged name near entry, so its two `near_entry` slots are the nearest available.

## Same inputs

For each name, one run:

1. Copies the name's research `sources/` folder (the folder the production memo reads) to `output/memo_model_comparison/<slug>/sources`. The copy is git-ignored and not committed. A SHA-256 over every relative path and file is stored on both memos.
2. Calls `run_initial_research_agent` (the research runner's structured-verdict prompt) once per model on that copy, with:
   - the same `as_of_date` (the first generation date, kept on retries);
   - the same comparison appendix asking for `EVIDENCE` quotes with paths, `NUMBERS` copied from a cited file, and `THESIS BREAKS`.
3. Sets each agent's working folder to the snapshot folder. Neither model can read the existing research memo or anything else in the repo.

The appendix is the only difference from the production prompt, and both models get it. It exists so citations can be checked. Both memos use the initial prompt, not the weekly-update prompt, so neither model is anchored on an earlier memo written by the incumbent.

If a later run finds a different snapshot digest for a name with only one memo written, both memos are discarded and regenerated, so a pair never mixes inputs.

## Store

`docs/data/memo_model_comparison/`:

| File | Writer | Blind? |
|------|--------|--------|
| `manifest.json` | `select --apply` (once) | yes |
| `status.json` | each generation run: state, per-pair inputs digest, attempts, cost/latency/tokens, spend line, runtime model ids | no (cost reveals the model) |
| `memos/<slug>/A.json`, `B.json` | generation: verdict, rationale, risk tags, book effect, raw text, automated checks | yes (no model id, cost or timing) |
| `judge_status.json` | each judge run: state, attempts per order, spend line, runtime check | no (do not open before rating) |
| `judgements/<slug>/AB.json`, `BA.json` | judge: raw reply, parsed scores, reasons and quotes, prompt SHA-256, quote check | label-blind, but shows the judge's view (do not open before rating) |
| `judge_results.json` | judge, when every pair is judged: per-pair order-consistent preference and mean scores | no (do not open before rating) |
| `calibration.json` | judge: the sample, the reason each pair is in it, agreements needed | no (do not open before rating) |
| `review.md` | judge: the blind side-by-side doc for the calibration sample | yes |
| `ratings_template.json` | judge: the calibration sample | yes |
| `ratings.json` | **the owner only** (excluded from every workflow commit) | — |
| `blind_key.json` | generation: which model is A and B per name (a deterministic coin flip per name) | **no — do not open before rating** |
| `results.json` | generation: unblinded automated comparison | **no** |
| `decision.json` | `decide --apply` | no |

`email-report` excludes the whole folder from its `docs/data` overlay.

## Automated checks (per memo)

- **Verdict, risk and confidence.** Verdict agreement and **book-effect agreement**: whether `core_sell_reason` would block entry on the verdict (`pass`, `sell`, `avoid`, `exit`).
- **Cited evidence:**
  - count;
  - how many cite a filing body;
  - whether each cited path resolves inside the snapshot;
  - whether the quote appears in that file (whitespace, quote marks and case normalised).
- **Numeric claims.** Each `NUMBERS` value is searched for in the cited file, ignoring thousands separators.
- **Hallucination flags:**
  - unresolved path;
  - quote not found in a resolved file;
  - number not found in a resolved file.

  Years after the as-of date are listed (`future_year_mentions`) but not flagged, because filings cite targets.
- **Thesis-break reasons** (listed), length (characters and words), tokens, charged cost when the usage record has it, the estimate, and latency.

## Spend

The comparison has its own budget lines, both recorded in the `weekly_ops` pool as each call is made:

- **Memos:** `status.json` → `spend`, capped at **$22.00**. The estimate is 12 names × ($0.40 + $1.04) = **$17.28**.
- **Judge (rule v2):** `judge_status.json` → `spend`, capped at **$28.00**. The estimate is 12 pairs × 2 orders × $0.94 = **$22.56**.
- **Total:** estimated **$39.84**, capped at **$50.00**.

A judge call reads two memos and the files they cite and writes a structured reply, so it is priced like one memo on the judge model. Charged cost per call is stored in `judge_status.json` when the usage record has it.

Before every memo or judge call the run checks two things:

- that stage's cap;
- that `weekly_ops` would keep at least **$22.00** after the call. That is the strategy-book memo job's weekly high estimate (35 × $0.40 = $14) plus the shared $8 minimum headroom.

A headroom stop is retried on a later weekday. A cap stop stays final while the next call would still exceed the manifest's current judge cap. Raising that cap (`judge.cap_usd`) makes the stopped order due again on the next weekday run. A failed memo is retried once (two attempts). On 2026-11-10 `weekly_ops` had $112.50 left of $124.50.

## How to run

The workflow is `memo-model-comparison.yml`:

- **Weekday 10:40 UTC schedule:** runs `generate --apply --if-due`, then `judge --apply --if-due`. Each does nothing once its stage is done or capped, so the pair runs once after merge. **cron-job.org primary** (same minute) dispatches `action=generate` when GitHub's schedule is late or skipped; ops-monitor may also `workflow_dispatch` when the slot is overdue.
- **Run now:** `gh workflow run memo-model-comparison.yml -f action=generate` (memos, then the judge).
- **Judge only:** `gh workflow run memo-model-comparison.yml -f action=judge`.
- **After the owner's calibration ratings:** `gh workflow run memo-model-comparison.yml -f action=decide` writes `decision.json`.

Local drill-down (needs `CURSOR_API_KEY_V2`):

```bash
ftse-memo-model-comparison --repo-root . generate           # dry run: names and budget
ftse-memo-model-comparison --repo-root . generate --apply   # call the models
ftse-memo-model-comparison --repo-root . judge --apply      # judge every pair in both orders
ftse-memo-model-comparison --repo-root . salvage [--apply]  # re-read failed replies; no model call, no key
ftse-memo-grok47-comparison --repo-root . salvage [--apply] # same for the grok-4.7 store
ftse-memo-model-comparison --repo-root . status             # ops findings
ftse-memo-model-comparison --repo-root . decide [--apply]   # after ratings.json
```

## Owner calibration review

Human task `adhoc-memo-model-comparison-blind-review`. When ops shows **Memo model comparison ready for owner calibration**, read `review.md`. It holds only the calibration sample (at least 4 names). For each name, rate memo A and memo B from 1 to 5 on:

- `evidence`: claims tied to the filings, nothing invented;
- `thesis_break`: says concretely what would make it a do-not-own name;
- `verdict_justified`: verdict and confidence match the evidence.

Then set `preferred` to `A`, `B` or `tie`: the memo you would rather the book act on. Copy `ratings_template.json` to `ratings.json`, fill it in and commit it to main. Do not open `blind_key.json`, `results.json`, `judge_results.json`, `calibration.json`, `judgements/`, `judge_status.json` or the `status.json` cost fields first. Then run the decide dispatch.

## Decision rule v1 (superseded 2026-11-10)

Superseded by [rule v2](#decision-rule-v2-pre-declared-2026-11-10-before-any-results) before any memo existed; kept for the record. `decide()` reports; it never switches anything. Under v1 the outcome was **switch** only if every check held:

1. At least **10 of 12** pairs are complete.
2. The owner prefers the challenger on at least **8** names and the incumbent on at most **3** (ties count for neither).
3. The challenger's mean rubric total (out of 15) beats the incumbent's by at least **1.0**.
4. The challenger's quote resolution rate is **at least** the incumbent's.
5. The challenger has **no more** hallucination flags than the incumbent.
6. Where the two verdicts differ on blocking entry, the owner prefers the challenger's memo at least as often as the incumbent's.
7. 35 memos a week at the challenger's cost per memo (charged when recorded, otherwise the $1.04 estimate) fits inside `budget.strategy_book_memo_raise` ($40 a week).

The other outcomes:

- **keep**: at least 10 pairs are complete, and either the owner prefers the incumbent at least as often, or the challenger has more hallucination flags.
- **inconclusive_keep**: anything else. `composer-2.5` stays and the larger rerun (L702) becomes due.

**If the outcome is switch** (either rule), the owner approves the change. It is then logged as an `operational_switches` row on `docs/data/strategy_book_registration.json`, the same way `spend_enabled` was:

```
switch: memo_model, from: composer-2.5, to: grok-4.6, approved_by: owner, owner_quote, evidence: docs/data/memo_model_comparison/decision.json, budget note, review date
```

The memo runner's model then changes in its own PR. This is an operational switch, not a rule change: section 11 says only "uses the existing research runner" and seals no model. The $0.40 memo estimate in section 11 and `ESTIMATED_MEMO_USD` would be restated at the same time.

## Ops-monitor

`check_memo_model_comparison` runs daily after the strategy-book memo check and reads the store only. Every finding is `auto_fixable=false`. No rememo or ingest follows from a finding.

| Title | Severity | When |
|-------|----------|------|
| **Memo model comparison awaiting generation** | info | Manifest frozen at rule v2, generation not finished; gives the dispatch command and the total estimate |
| **Memo model comparison awaiting judge** | info | All pairs generated, judge not finished; gives the judge dispatch command |
| **Memo model comparison failed** | warn | Manifest not rule v2, a model or judge check failed, a memo or judge call errored, sources changed before judging, or a budget stop. Once the judge is `ready_for_calibration`, orders still unusable after their retries are listed on the ready/decided finding instead |
| **Memo model comparison ready for owner calibration** | info | Every pair judged; reports calibration names rated |
| **Memo model comparison owner calibration stale** | warn | Ready more than 14 days without complete calibration ratings |
| **Memo model comparison decided** | info | Calibration ratings complete; reports the rule v2 outcome, `judge_trusted`, which side governed, and failed checks |

See [ops-monitor.md](ops-monitor.md#full-automation-wiring).

The shadow-pair comparison reports through the same check with the prefix **Shadow-pair**. It adds **Shadow-pair memo comparison collecting pairs** (info) until 24 pairs are imported. After that it uses the titles above, for example **Shadow-pair memo model comparison ready for owner calibration**.

## Second comparison: L703 shadow pairs (owner, 2026-11-29)

**Why.** The first comparison came back `inconclusive_keep`. Only 5 of its 12 pairs completed, against a need of 10, and the owner agreed with the judge on 2 of 4 calibration names. grok-4.6 still leaned better: 3 wins, 0 losses and 2 ties, with no hallucination flags against composer-2.5's 5. Twelve names can only show a large gap (L702). **Owner, 2026-11-29:** judge the pairs the [L703 outcome shadow](strategy-book-memo-model-shadow.md) already writes for real strategy-book signals, instead of paying for a fresh manifest, and scale the thresholds in proportion.

**Declared before any pair existed.** `ftse-memo-shadow-comparison declare` wrote `docs/data/memo_model_comparison_shadow/manifest.json` on 2026-11-29, before any shadow memo text was stored. It records:

- comparison id `memo-model-comparison-l703-shadow-v1`, rule v2, variant `v2-scaled-24-shadow`;
- the pair rule (`PAIR_RULE` in `src/value_investor/memo_shadow_comparison.py`);
- the thresholds and the judge block.

`import` refuses a manifest whose thresholds or models differ from the declared ones.

| Check | First comparison (12 names) | Shadow pairs (24) |
|-------|-----------------------------|-------------------|
| Complete pairs (both memos, both judge orders) | at least 10 | at least 20 |
| Judge prefers the challenger | at least 8 | at least 16 |
| Judge prefers the incumbent | at most 3 | at most 6 |
| Owner calibration sample (first comparison only) | at least 4 | _(replaced by objective PIT assessment, 2026-12-28)_ |
| Judge cap | $28 | $56 (48 calls at $0.94, plus retries) |

The other checks are unchanged: rubric gain, citations not worse, hallucinations not worse, book-effect disagreements, weekly cost, and calibration agreement at three quarters of the sample.

**Pairs.** The first 24 L703 signals, in order of the later memo's finish time, qualify when:

- both models' memos were requested and their text is stored;
- both memos read the same sources digest;
- that digest has a recorded commit, and the sources rebuild from that commit to the same digest.

Memos written before 2026-11-29 have no stored text, so they are not eligible. Memos from 2026-11-29 to 2026-12-08 read a live sources folder the L694 observe memo had refreshed and the forward job never committed, so they recorded no commit and are not eligible either; from 2026-12-09 shadow memos read the sources committed at `HEAD` ([memo model shadow](strategy-book-memo-model-shadow.md)). An imported pair is final. Each pair is judged as of its own signal session.

**Differences from the first comparison.**

- The memos use the L703 prompt, whose appendix asks only for quoted EVIDENCE lines. So the `numbers` and `thesis_breaks` automated checks are empty for both models, and the hallucination check compares 0 with 0. The judge still reads the full memo text and checks it against the sources.
- The names are real strategy-book signals, not a selection rule, so gate-flagged contrast names appear only if the book signalled them.
- No memo is generated or paid for here; the judge is the only spend.

**Runs.** `memo-model-comparison.yml` runs `ftse-memo-shadow-comparison import --if-due`, `judge --if-due`, and `objective --if-due --apply` on its weekday slot (and on `action=judge`). All write only `docs/data/memo_model_comparison_shadow/`. When every pair is judged, `judge_readout.json` records the blind-judge scorecard. `objective_assessment.json` scores every pair on committed PIT data (claim accuracy, hallucinations, gate coverage). `decision.json` applies rule v2 with `objective_assessment` replacing the owner calibration gate (`gh workflow run memo-model-comparison.yml -f action=decide_shadow`).

**Objective assessment (owner, 2026-12-28).** Replaces the six-name human blind calibration. Rule `objective-data-shadow-v2`. `ftse-memo-shadow-comparison objective --apply` rebuilds each pair's sources from the recorded git commit, then writes `objective_assessment.json`: numeric claims parsed from evidence quotes and financially contextual prose (not the empty L703 NUMBERS appendix), verified against filing bodies, `screening_snapshot.json`, `financials_*.json`, and `sec_companyfacts.json` with magnitude/percent tolerance; quote accuracy from evidence lines; combined claim accuracy excludes N/A when a memo has no checkable numerics. Unsupported counts sum numeric mismatches plus appendix quote misses. FCF basis scores from verified FCF-family claims tied to filings (2) or screen fundamentals (1). Gate coverage scores operating decline, sector headwind and cheapness (conviction/signal when `composite_score` is absent on library screens). Overlay binds (decline + sector + RSI) are often 0–1 per memo when RSI is missing off FTSE charts or memos do not state the bind. `decide_shadow` uses only objective checks (accuracy, unsupported claims, gate coverage, scaled objective pair wins); blind judge rubric is `blind_judge_reference` only. Outcome alignment vs forward return stays a placeholder. Ops-monitor: **awaiting objective assessment** / **ready for objective decide** / **decided on objective data**. A `switch` still needs owner approval and an `operational_switches` row; otherwise `composer-2.5` stays.

## Grok-4.7 comparison (L701)

**Owner, 2026-12-01:** start the comparison L701 already specified. Do not start the wider comparison (L702). Do not change this comparison's challenger or the shadow run's challenger.

`ftse-memo-grok47-comparison declare` writes `docs/data/memo_model_comparison_grok47/manifest.json` before any grok-4.7 memo exists. It copies the 12 names frozen on 2026-11-10. It does not re-select them and it does not scale the thresholds. The decision rule is rule v2, the same checks as the first comparison (at least 10 of 12 complete, challenger preferred on at least 8, incumbent on at most 3, calibration sample of at least 4). The first comparison's judge was not trusted (`judge_trusted: false`), so this run uses its own judge and its own calibration sample. It does not reuse those scores.

| Role | Model | Estimated $ per memo |
|------|-------|----------------------|
| Incumbent | `composer-2.5` | 0.40 |
| Challenger | `grok-4.7` | 1.04 (base list rate, same scaling as `grok-4.6`) |
| Judge | `gpt-5.6-luna` | 0.94 per judge call |

**Rate (owner, 2026-12-01).** $2 input, $0.50 cache read, $6 output per million tokens. Fast mode or a 500k-token context is double. Fast and a 500k context together is triple. The comparison calls the base id `grok-4.7` and prices the pre-call estimate from the base input and output ($2 and $6), the same way the first comparison priced `grok-4.6`. It does not request fast mode. A call whose context reaches 500k tokens, or that is served as fast, is charged at the multiplier; the $22 memo cap still stops the run when the estimate would cross it. Cache read is on the rate card (`grok_47_usd`). The pre-call estimate has no cache share, so it does not assume one.

**Budget.** Memos stay capped at $22 (estimate 12 × ($0.40 + $1.04) = $17.28). The judge cap was $28 (estimate $22.56). On 2026-12-06 the owner raised only this comparison's judge cap to **$29** so the one remaining sp500 SNDK BA call (~$0.94, spend already $27.26) can run. $29 does not pay a second extra call. The comparison ceiling moves with that dollar, from $50 to $51. On 2026-12-12 the owner raised the judge cap again, to **$40** ("Let's increase the judge's budget to $40"): spend was $28.20, and the SNDK BA empty-reply retry (~$0.94) could not run under $29. The comparison ceiling is now $62. The usable-data decision does not read the judge, so the retry does not change it. `manifest.json` → `judge_cap_override` records both raises. The `weekly_ops` reserve is unchanged. This is not a new weekly budget. Observe-only. `influences_live` is false.

**Decision (owner, 2026-12-06).** Do not ask for a calibration sample. The human comparison cannot separate useful information from presentation, so presentation is not the score. `ftse-memo-grok47-comparison decide --apply` writes `decision.json` with rule `usable-data-v1`. Each pair is scored on four checks: distinct filing-body paths whose quote was found, FCF basis (a found free-cash-flow figure cited to a filing or company facts ranks above a screen-only figure), the checkable screen overlay (decline verdict, sector verdict, and the frozen RSI), and thesis breaks that name a number plus a cash, dividend, covenant, debt, leverage, revenue, or margin condition. Word count, confidence, verdict wording, and the blind judge's preference are not inputs. One side is ahead when it wins at least 6 pairs and at least 4 more pairs than the other, and it is not behind on filings or FCF basis in total. Otherwise the result is inconclusive.

**L702.** The 24-name run does not start from this comparison. `grok-4.6` stays its challenger. That run becomes eligible only when this objective result is inconclusive. A conclusive result leaves it unstarted.

**Runs.** The weekday slot of `memo-model-comparison.yml` runs `ftse-memo-grok47-comparison generate --apply --if-due` and then `judge --apply --if-due` after the grok-4.6 runs. Both write only `docs/data/memo_model_comparison_grok47/`. Generate does nothing once the 12 memos exist, so the slot does not rememo the set. After the $40 raise, the judge slot is due for the SNDK BA empty-reply retry. One-shot, from a checkout that has `CURSOR_API_KEY_V2`:

```bash
ftse-memo-grok47-comparison --repo-root . judge --apply
```

Do not pass `generate`. The usable-data decision does not need that call: `ftse-memo-grok47-comparison --repo-root . decide --apply`. There is no owner rating step. A switch of the live memo model still needs owner approval and an `operational_switches` row. This decision does not write one. `composer-2.5` stays.

Ops-monitor reports this store through `check_memo_model_comparison` with the prefix **Grok-4.7** (for example **Grok-4.7 memo model comparison awaiting generation**). Every finding is `auto_fixable=false`.
