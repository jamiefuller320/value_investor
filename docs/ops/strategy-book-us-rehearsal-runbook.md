# Strategy-book US rehearsal — owner runbook

How to run `strategy-book-us-rehearsal-v0` (plan step 2.5) on your own machine. The owner's machine is a Windows laptop running Git Bash (MSYS2 UCRT64); the commands are bash and also work on macOS or Linux. The
rules are in [strategy-book-us-rehearsal-registration.md](strategy-book-us-rehearsal-registration.md);
this page is only the commands. The runner is `ftse-strategy-book-rehearsal`
(`src/value_investor/strategy_book_us_rehearsal.py`, inputs in
`src/value_investor/strategy_book_us_tape.py`).

Observe-only. No LLM, no network, no live writes. The forward bench, the live
book and the paper books are unchanged by anything here.

## What lives where

| Thing | Where | In git? |
|---|---|---|
| Sharadar API key | An environment variable in your shell | Never |
| Sharadar zips | `~/sharadar` | Never |
| Panels, prices, daily tape, signals caches | `~/hsr-build`, `~/hsr-mid-build` | Never |
| Per-episode rehearsal output | `~/hsr-build/strategy_book_rehearsal/` (or `--scratch`) | Never |
| Aggregate rehearsal store | `docs/data/strategy_book_us_rehearsal.json` | Yes, you commit it |

The repo is public and the licence is personal use. The runner refuses any
build, Sharadar or scratch path inside the repository, and it checks the store
before every write: no ticker, name, price, fundamental, per-episode return,
per-week vector, cache or panel row, home-directory path, the word "sharadar",
or the value of any `SHARADAR` / `NASDAQ` / `QUANDL` / `API_KEY` environment
variable. A cell with fewer than 5 episodes keeps its count and loses its
statistics. If the check fails, nothing is written and the command says which
field failed.

The ops-monitor warn **Strategy-book US rehearsal: licensed data deletion due**
runs from the first `develop` until `confirm-deleted`. It counts 30 days from
the first licensed run, which is earlier than the licence's 30 days from the
2026-11-09 cancellation (2026-12-09). Either date is fine; do not go past
2026-12-09.

## Before you start

- The parent registration (`owner-strategy-book-v0`) must be signed. The
  runner refuses otherwise.
- Run every command from the repository root on an up-to-date `main`, in the
  virtualenv you already use (`python3 -m pip install -e .`).
- **Windows.** A plain clone fails on Windows because a few chart and research
  paths use reserved device names (`CON.DE`, `PRN.AX`, `PRN.L`; queued as L679).
  Use a sparse checkout that skips the bulk data folders, then a venv whose
  activate script is under `Scripts`:

  ```bash
  cd ~/value_investor
  git sparse-checkout init --no-cone
  git sparse-checkout set '/*' '!/docs/data/charts/' '!/docs/data/library/' \
    '!/docs/data/research/' '!/docs/data/archive/' '!/docs/data/history/'
  git checkout -f main
  py -3 -m venv .venv && source .venv/Scripts/activate && pip install -e .
  ```

  Commit only the stores named on this page from that checkout.
- Keep the key out of shell history files you sync. You do not need it again
  after the download.

## 1. Check the download

```bash
cd ~/sharadar
for f in *.zip; do unzip -tq "$f" >/dev/null && echo "ok   $f" || echo "BAD  $f"; done
```

Every line should say `ok`. Re-download any `BAD` file while access lasts
(before 2026-11-09). The runner reads `fundamentals`, `stocks`, `tickers`,
`actions` and `sp500` straight from the zips; you do not need to unzip them.

## 2. Build both panels

```bash
cd ~/value_investor
ftse-historical-replay build-panel --sharadar-dir ~/sharadar --out ~/hsr-build
ftse-historical-replay build-panel --universe midcap --sharadar-dir ~/sharadar --out ~/hsr-mid-build
```

Read each `build_report.json` locally (about 500 members per date for the S&P
500 build, `panel_coverage` above 0.9). Do not commit, paste or summarise it
(licence §8).

## 3. Build the baseline signals caches (no reveal)

The rehearsal reads `signals_cache.csv.gz` beside each panel. These runs build
them. **Do not pass `--reveal-holdout`.** The runs also rewrite the screen-replay
stores in the repo, so restore those straight after:

```bash
ftse-historical-replay run --panel ~/hsr-build/panel.csv.gz \
  --prices ~/hsr-build/prices.csv.gz --terminal ~/hsr-build/terminal_baseline.csv
ftse-historical-replay run --universe midcap --panel ~/hsr-mid-build/panel.csv.gz \
  --prices ~/hsr-mid-build/prices.csv.gz --terminal ~/hsr-mid-build/terminal_baseline.csv
git restore docs/data/historical_screen_replay.json docs/data/historical_screen_replay_midcap.json
git status --short docs/data
```

`git status` should print nothing. Each first run screens every date once
(roughly 25 minutes). Do not run `ftse-rule-search reveal` or
`ftse-model-mix reveal`.

If you skip this step, or rebuild a panel afterwards, `develop` stops with
"No baseline signals cache …" or "… built from a different panel or screen
code" and prints the command to run.

## 4. Development

```bash
ftse-strategy-book-rehearsal develop --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
ftse-strategy-book-rehearsal status
git add docs/data/strategy_book_us_rehearsal.json
git commit -m "Strategy-book US rehearsal: development block"
git push
```

This walks development signal sessions (2000–2012) twice, baseline and the
−30% delisting sensitivity, writes per-episode files under
`~/hsr-build/strategy_book_rehearsal/develop-<time>/`, and writes the
development block, its sensitivity copy, the development regime cuts and the
month series to the store. `licensed_data.first_used_at` is stamped on the
first run. Expect about five minutes and under 2 GB of memory with the default
`--batch-size 400` (see [Performance](#performance)). If it warns that
memory is short, close other programs or pass the smaller `--batch-size` it
suggests; the blocks do not depend on the batch size.

## 5. Review

Read the development block (`status` prints the headline; the store has the
rest). Nothing registered changes now. If you find a runner or adapter bug,
log it as an amendment (registration section 9) and recompute:

```bash
ftse-strategy-book-rehearsal develop --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar --amendment "what was wrong"
```

Without `--amendment`, a second `develop` refuses.

## 6. Reveal (once)

```bash
ftse-strategy-book-rehearsal reveal --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
ftse-strategy-book-rehearsal status
git add docs/data/strategy_book_us_rehearsal.json
git commit -m "Strategy-book US rehearsal: confirmation reveal"
git push
```

This walks through the end of the confirmation window (2013-01-01 to
2025-09-30) and writes the confirmation block, its verdicts, the confirmation
delisting sensitivity (a primary pass that fails it becomes
`pass_delisting_sensitive`), the confirmation regime cuts and the remaining
months. It recomputes the development block and records
`development_reproduced`. It refuses without a committed development block, a
second time, or when the panels or caches differ from the ones development
used. It does not reveal hsr-v2, hsr-mid-v2, hrs-v2 or hms-v2.

## 6b. Exit lab (exploratory, before deletion)

The exit lab scores eight trend-led exit variants on the **development** signal sessions only (2000–2012), as paired columns on the primary's own entries. It is design input for the [bench-seal review](strategy-book-bench-seal-review.md); it is not evidence and does not touch the rehearsal store. It needs a committed development block and refuses once `deleted_at` is stamped, so run it before step 7.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal exit-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/exit-lab-results-567c
git add docs/data/strategy_book_exit_lab.json
git commit -m "Strategy-book exit lab: development-window scores"
git push -u origin cursor/exit-lab-results-567c
```

It prints one row per column (capital-days return, the 20-slot book, the medians, holding time, turns per slot-year, and the paired difference against the primary for the whole window and each half), then the choice rule's result: the eligible variants and the pick, if any. It writes `docs/data/strategy_book_exit_lab.json` with aggregates only; the privacy guard runs before the write. Expect a little longer than `develop`, with similar memory; `--batch-size` works the same way. It writes no per-episode files; its temporary `_tapes-*` split is removed at the end, and step 7 removes any left by an interrupted run.

## 6c. Exit lab round 2 (exploratory, before deletion)

Round 2 asks two questions the first round left open, on the same development signal sessions (2000–2012):

- **Is holding while the name stays cheap better per day of capital?** The leave-tier control made about 18 points more per episode than the primary in both windows, but it holds much longer, so that lead is not capital-adjusted.
- **Does the recovery leg earn its capital?** Recovery-labelled trades rarely launched and held about a third of capital-days (L688).

Like round 1, every variant keeps the section 5 thesis breaks and the 63-session reviews, has no time cap, and is a paired column on the primary's entries. The variants were fixed before the first run (`LAB_EXITS_ROUND_2` in `src/value_investor/strategy_book_exit_lab.py`):

| Column | After launch | Before launch |
|---|---|---|
| `lab_tier_tier` | Sell once the name has been outside the value set for the confirm count of screen runs (the leave-tier control's rule) | Same |
| `lab_tier_deadline63` | Leave-tier rule | The primary's 63-session deadline |
| `lab_laddertier_tier` | The primary's checkpoint floor, or the leave-tier rule, whichever comes first | Leave-tier rule |
| `lab_ladder_stop8_deadline63` | The primary's checkpoint ladder | Sell on a close 8% below the fill (the recovery label), else the 63-session deadline |
| `lab_ladder_deadline32` | The primary's checkpoint ladder | A 32-session deadline (about half the primary's wait) |

The leave-tier control itself (`leave_tier`) is boarded beside them, with its own capital-days return and its pairing against the primary. The round 1 choice rule is reported for each variant, but this round seals nothing: the bench-seal review is closed, and round 2 is input to the strategy book version review at the thickness gate (L687, L688). The 2013–2025 window is spent, so this is not evidence.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal exit-lab --round 2 --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/exit-lab-round-2-results-567c
git add docs/data/strategy_book_exit_lab_round2.json
git commit -m "Strategy-book exit lab round 2: development-window scores"
git push -u origin cursor/exit-lab-round-2-results-567c
```

It writes `docs/data/strategy_book_exit_lab_round2.json` (aggregates only; the privacy guard runs first) and leaves the round 1 file and the rehearsal store untouched. Run time and memory are about the same as round 1. It refuses once `deleted_at` is stamped, so run it before step 7. The ops-monitor info row **Strategy-book exit lab round 2: development-window scores committed** names the capital-days return of the primary and of the leave-tier control.

## 6d. Slot-ranking lab (exploratory, before deletion)

The 20-slot book offers each fill session's signals in ticker order and skips the rest once every slot is full. In the confirmation window about 70% of primary signals were skipped and the book's return matched random ordering, so which signal gets a slot is unexamined (L691). The selection board pointed one way in three of the four US and UK windows: signals furthest above their 52-week low, above their 200-day average, or with a higher 6-month return did better, and the deepest dips did worst.

The lab re-runs the slot book on the primary's own mature episodes with eight rules fixed before the first run (`RANK_RULES` in `src/value_investor/strategy_book_ranking_lab.py`). Episodes, exits and returns are the registered ones; only which signals take a slot changes.

| Column | Rule |
|---|---|
| `rank_lo252` | Within a fill session, furthest above the 52-week low first |
| `rank_sma200` | Highest close versus the 200-day average first |
| `rank_ret126` | Highest 6-month return first |
| `rank_trend3` | Highest mean of those three scores first |
| `rank_deep_dip` | Contrast: closest to the 52-week low first |
| `skip_lo252` | Skip signals in the bottom fifth by 52-week-low distance; ticker order |
| `skip_trend3` | Skip the bottom fifth by the mean score; ticker order |
| `skip_trend3_rank_trend3` | Skip the bottom fifth by the mean score, then highest mean first |

Scores are point in time: a feature's score is its percentile among the primary signals of strictly earlier signal sessions in the same walk, so the confirmation window reads the development window as history. Until 250 earlier values exist the score is missing, and a missing score neither ranks (it sits in the middle) nor skips. `end_cutoffs` gives the raw value at the skip line in each window, which a forward rule would need.

Each window (development 2000–2012, confirmation 2013–2025) and its two calendar halves gets a board: the registered order's slot book, its random-order median, the taken trades' medians, and how many skips came on contested sessions (more signals due than slots free) against sessions that started full; then each rule's slot book, its gain over the registered order, the share of the registered order's trades it still takes, and for skip rules the kept-minus-dropped mean with an entry-week standard error.

**Choice rule (fixed before the first run).** A rule is eligible when, in all four halves, its slot-book annualised return is above both the registered order's and that order's random-order median, and in both whole windows its taken trades' median matched excess is not below the registered order's. The pick is the eligible rule with the largest smaller-of-the-two whole-window gains. No eligible rule means no pick. The rules came from the confirmation board, so the development window is the cleaner read. Both windows are spent: the pick is a candidate bench challenger for the version review, not evidence, and seals nothing.

The UK replay's raw files were deleted at its v1 reveal, so this lab runs on the US data only.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal ranking-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/ranking-lab-results-567c
git add docs/data/strategy_book_ranking_lab.json
git commit -m "Strategy-book slot-ranking lab: both-window scores"
git push -u origin cursor/ranking-lab-results-567c
```

It needs the committed development block and the reveal, and refuses once `deleted_at` is stamped, so run it before step 7. It walks both windows once (one delisting variant, about half the reveal's run time, with similar memory; `--batch-size` works the same way). It prints one row per rule and window, then the choice rule's result, and writes `docs/data/strategy_book_ranking_lab.json` with aggregates only; the privacy guard runs before the write. The rehearsal store and both exit-lab files are untouched. The ops-monitor info row **Strategy-book slot-ranking lab: scores committed** names the registered order's slot-book return in each window and the pick.

**Result (run 2026-11-16, both windows reproduced): no pick.** Every rule lost to the registered order in the 2019–2025 half.

| Rule | Slot-book gain 2000–2012 | Gain 2013–2025 | Halves beaten (of 4) |
|---|---|---|---|
| `rank_lo252` | +1.8 points a year | +1.0 | 3 (lost 2019–2025 by 1.6) |
| `rank_ret126` | +0.8 | +1.4 | 2 |
| `rank_trend3` | +0.5 | +1.3 | 2 |
| `rank_deep_dip` (contrast) | +0.3 | −1.4 | 1 |
| `skip_lo252` | +0.5 | −0.5 | 2 |

- The registered order made 11.2% a year (2000–2012) and 5.5% (2013–2025). Its random-order median differs from it by up to 1.5 points in a half, so rank gains of about a point are inside ordering noise.
- About 19% of fill sessions were contested. About 60% of skips came when the book was already full, where order cannot help.
- Signals in the bottom fifth by distance above the 52-week low did worse per trade (kept minus dropped +1.2 points, t 1.2, in 2000–2012; +2.4, t 2.5, in 2013–2025). Skipping them did not raise the slot book, because the freed slots went to average trades.
- `rank_lo252` is queued for the first version review as L723. It seals nothing.

## 6e. Exit lab round 3 (N259 shape, exploratory, before deletion)

Rounds 1 and 2 never scored the exit N259 describes. Round 1 sold an unlaunched trade on a new 252-session low or on the 63-session deadline, and it kept the checkpoint ladder on one variant. Round 2's pick, `lab_laddertier_tier`, keeps that +5% ratchet. Round 3 is the missing shape, on the same development signal sessions (2000–2012) only:

- Before launch, sell when the post-entry trend breaks. There is no 63-session deadline and no recovery hold.
- After launch, hold while that trend holds and sell when it breaks. There is no +5% ratchet and no 252-session cap.
- A flat trade that has not broken the trend gives up its slot only at a thesis break or a 63-session review. No extra calendar give-up was added.
- The 2013–2025 window is not read. The round seals nothing, does not change the bench, and is not evidence.

The four variants were fixed before the first run (`LAB_EXITS_ROUND_3`). The numbers are the round-1 trend definitions, not a new search. Before launch, the 50-session average and the 55-session low ignore closes from before the fill, so a young trade is not sold on the pre-entry trend. After launch, those two rules are the round-1 rules, which may include pre-entry closes until the window is filled. The trails measure the drop from the highest close since the fill on both sides.

| Column | After launch | Before launch |
|---|---|---|
| `lab_trail15_both` | Sell on a close 15% below the highest close since the fill | The same, from the post-entry peak |
| `lab_trail25_both` | 25% below that peak | The same |
| `lab_sma50_both` | A close below the 50-session average | The same, once 50 closes on or after the fill exist |
| `lab_low55_both` | A close below the lowest close of the prior 55 sessions | The same, once those 55 closes are all on or after the fill |

The round-1 choice rule is reported and is not changed. A pick is the only rule of this shape a later version review may seal, and only after a bench slot is free. No eligible variant means this shape does not clear the rule on the development window. Neither result seals a column, and neither frees a slot.

```bash
DATA_PATH=~/sharadar
BUILD_PATH=~/hsr-build
MID_BUILD_PATH=~/hsr-mid-build
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal exit-lab --round 3 \
  --build "$BUILD_PATH" --mid-build "$MID_BUILD_PATH" --sharadar-dir "$DATA_PATH"
```

It writes `docs/data/strategy_book_exit_lab_round3.json` (aggregates only; the privacy guard runs first) and leaves the round 1 and round 2 files and the rehearsal store untouched. Run it before step 7, and before N259's design-pass deadline of 2026-12-07. It refuses once `deleted_at` is stamped. Commit the JSON on its own branch. The ops-monitor info row **Strategy-book exit lab round 3: development-window scores committed** names the choice-rule pick.

**Result (run 2026-11-29, development reproduced, 3,802 mature episodes): no pick.** Every variant's median matched excess was below the primary's. `lab_sma50_both` also failed the paired mean and capital-days return in both halves. This answers N259: on the development window, the trend-break shape does not clear the choice rule.

| Column | Slot book a year | Median fair-cost | Paired mean vs primary (t) | Max drawdown | Mean days held |
|---|---|---|---|---|---|
| Primary (sealed) | 11.2% | +2.0% | — | −39% | 77 |
| `lab_trail15_both` | 10.2% | −0.6% | +4.2 points (7.7) | −29% | 166 |
| `lab_trail25_both` | 9.7% | +0.6% | +6.4 points (8.8) | −26% | 239 |
| `lab_sma50_both` | 10.7% | +1.2% | −0.3 points (−1.2) | −35% | 70 |
| `lab_low55_both` | 8.9% | +0.1% | +1.8 points (5.0) | −36% | 125 |

- The trails let big winners run, so the mean trade and capital-days return rise and drawdown falls. The typical trade is worse, though: about 36% of paired trades beat the primary. Each trade also holds a slot two to three times longer.
- With about 70% of primary signals already skipped for want of a slot, longer holds cost the 20-slot book more than the bigger winners add. Every variant's slot book trails the primary in the whole window.
- The 2013–2025 window was not read. Nothing is sealed, and the bench is unchanged.

## 6f. Slot-count lab (exploratory, before deletion)

**Question (owner, 2026-11-29).** The 20-slot book skipped about 70% of primary signals, and its return matched the median of random signal orders, so which signals got a slot was close to luck. On the whole Trading 212 buy tier the skip share would be higher. Would a wider book give up return? And how much less would its result depend on which signals happened to get in? Taking every signal at a fixed stake earned about what the 20-slot book did (capital-days return 9.7% and 5.4% a year, against 11.1% and 5.5%), and about 60 positions would be open at once.

The lab replays the registered slot book on the primary's own mature episodes in both windows at 20, 40, 60, 100 and 150 slots (`SLOT_COUNTS` in `src/value_investor/strategy_book_slot_count_lab.py`, fixed before the first run). Sizing stays the registered rule: each fill takes NAV ÷ slot count. Episodes, exits and returns are unchanged. For each count, each window and each half, it reports:

- the registered order's slot-book return and maximum drawdown;
- the median, lowest and highest return across the 15 seeded random orders, and the spread between them;
- the share of signals skipped, the mean number of open positions, and the mean share of the book in cash;
- as context, the gain of the ranking lab's `rank_lo252` (L723) and `skip_lo252` rules at that count.

**Choice rule (fixed before the first run).** A count above 20 is eligible when:

- in all four halves, its random-order median is no more than 0.5 points a year below the 20-slot random-order median; and
- in both whole windows, its random-order spread is at most half the 20-slot spread.

The pick is the smallest eligible count: the least arbitrary book that gives up no return, with the lowest standing load of filings, overlay checks and memos. No eligible count means no pick. Both windows are spent, so a pick is a candidate for the version review (queued as a twin), not evidence. It seals nothing and does not change the book or the bench.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal slot-count-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/slot-count-lab-results
git add docs/data/strategy_book_slot_count_lab.json
git commit -m "Strategy-book slot-count lab: both-window scores"
git push -u origin cursor/slot-count-lab-results
```

It walks both windows once, like the ranking lab (similar run time and memory; `--batch-size` works the same way). It prints one row per window and slot count, then the choice rule's result, and writes `docs/data/strategy_book_slot_count_lab.json` with aggregates only; the privacy guard runs before the write. It needs the committed development block and the reveal, and refuses once `deleted_at` is stamped, so run it before step 7. The rehearsal store and the other lab files are untouched.

**Result (run 2026-11-30, both windows reproduced): no pick.** Every wider book gave up far more than 0.5 points a year in at least three of the four halves. Only 60 slots and above halved the spread across random orders.

| Slots | Return a year, 2000–2012 | Return a year, 2013–2025 | Random-order spread (2000–2012 / 2013–2025) | Signals skipped | Mean open positions | Mean cash | Max drawdown, 2000–2012 |
|---|---|---|---|---|---|---|---|
| 20 (registered) | 11.2% | 5.5% | 2.5 / 2.2 points | 70% | 18 | 10% | −39% |
| 40 | 8.3% | 3.8% | 2.1 / 1.2 | 47% | 33 | 17% | −36% |
| 60 | 7.8% | 3.6% | 0.9 / 0.8 | 29% | 45 | 24% | −33% |
| 100 | 5.1% | 3.4% | 0.3 / 0.2 | 10% | 58 | 39% | −27% |
| 150 | 3.8% | 2.2% | 0.1 / 0.0 | 1% | 65 | 54% | −18% |

- The 20-slot book's luck is real. Across random orders its yearly return varied by 2.2 to 2.5 points over each window, and by up to 3.8 points within a half.
- Widening removes that luck but costs more than it saves. Signals arrive in bursts, so NAV ÷ N sizing leaves a growing share of the book in cash: 24% at 60 slots, 39% at 100. Even per pound invested, wider books earned less: 10.2% at 60 slots against 12.4% at 20 in 2000–2012, and 4.6% against 6.0% in 2013–2025.
- The full 20-slot book seems to act as a crowding filter. When many signals fire at once it takes only the first ones, and the extra signals from such bursts did worse per pound invested. The book still beat its own take-every-signal capital-days return of 9.7% and 5.4%. This reading comes from aggregates, not a per-trade test.
- The wider books did have smaller drawdowns: −33% at 60 slots against −39% at 20 in 2000–2012.
- `rank_lo252` (L723) again added about 1.8 and 1.0 points a year at 20 slots. Its effect fades to nothing as slots widen, because fewer sessions are contested.
- L732 (a wider-book twin) is dropped on this result. Idle cash held in a market tracker is queued separately as a later idea.

## 6g. Sizing lab (exploratory, before deletion)

**Question (owner, 2026-11-30).** The slot-count lab showed that wider books lose return in two ways. About a third of the loss is idle cash. The larger part is that the extra trades, which arrive in bursts, earn less. The owner asked whether dynamic sizing would do better, with idle cash held in a tracker. Dynamic sizing here means each trade is at most a share of the book and at most a share of the cash still free, with a minimum trade size. Capping a trade at a share of free cash also makes later trades in a burst smaller.

The lab replays the primary's own mature episodes in both windows under ten columns fixed before the first run (`SIZING_RULES` in `src/value_investor/strategy_book_sizing_lab.py`). Episodes, exits and fair-cost returns are unchanged. Each rule runs twice: with idle cash at zero, and with idle cash in the tracker (the `_tracker` columns).

| Column | Rule |
|---|---|
| `slots20` | Registered book: 20 slots, NAV ÷ 20 a trade |
| `slots60` | 60 slots, NAV ÷ 60 a trade |
| `dyn5_25` | At most 5% of the book and 25% of free cash a trade; skip below 1% of the book; no slot cap |
| `dyn5_10` | At most 5% of the book and 10% of free cash a trade; skip below 1% |
| `dyn3_25` | At most 3% of the book and 25% of free cash a trade; skip below 1% |

**Tracker.** The rehearsal has no index series, so the tracker is an equal-weight index of the walked names. On each day it averages the daily return of every name that was an S&P 500 or S&P 400 member on the prior session, from the same adjusted closes the book uses.

- A name in both indexes counts once.
- Per-name daily returns are clipped to −50% and +100%, against bad bars.
- A day with fewer than 50 names returns 0.
- The tracker charges 0.1% a year, plus 0.1% on every switch into or out of it, each time a trade is funded or closed.
- Delisted names stop at their last bar, so the index carries some survivorship lift.

Each board also reports the tracker held alone, which is plain market replication of these names. Only summary figures of the index are committed, never the daily series.

For each column, window and half, the lab reports:

- the registered order's return and maximum drawdown;
- the median, lowest and highest return across the 15 seeded random orders, and the spread between them;
- the share of signals skipped (and how many fell below the minimum), the mean number of open positions, and the mean share of the book in cash or the tracker.

**Choice rule (fixed before the first run).** A column other than `slots20` is eligible when:

- in all four halves, its random-order median is above `slots20`'s; and
- in both whole windows, its random-order spread is no wider than `slots20`'s.

The pick is the eligible column with the largest smaller-of-the-two whole-window gains. No eligible column means no pick. Both windows are spent, so a pick is a candidate for the version review, not evidence. It seals nothing and does not change the book or the bench. If it picks a `_tracker` column, it also answers L733.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal sizing-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/sizing-lab-results
git add docs/data/strategy_book_sizing_lab.json
git commit -m "Strategy-book sizing lab: both-window scores"
git push -u origin cursor/sizing-lab-results
```

It walks both windows once, like the ranking and slot-count labs (similar run time and memory; `--batch-size` works the same way). It prints one row per window and column plus the tracker held alone, then the choice rule's result, and writes `docs/data/strategy_book_sizing_lab.json` with aggregates only; the privacy guard runs before the write. It needs the committed development block and the reveal, and refuses once `deleted_at` is stamped, so run it before step 7. The rehearsal store and the other lab files are untouched.

**Result (run 2026-12-01, both windows reproduced): pick `dyn5_25_tracker`.** Four columns were eligible, all of them `_tracker` columns: `dyn5_25_tracker`, `dyn3_25_tracker`, `dyn5_10_tracker` and `slots60_tracker`. `dyn5_25_tracker` had the largest smaller-of-the-two gains: +0.4 points a year in 2000–2012 and +3.4 in 2013–2025 over `slots20`'s random-order median. Its gain was positive in all four halves: +3.1 and +1.4 in development, +1.1 and +5.3 in confirmation. No column without the tracker was eligible. Returns are random-order medians, which the rule uses.

| Column | Return a year, 2000–2012 / 2013–2025 | vs `slots20` | Random-order spread | Mean cash or tracker | Per pound invested | Max drawdown, 2000–2012 | Rule |
|---|---|---|---|---|---|---|---|
| `slots20` (registered) | 12.1% / 5.8% | — | 2.5 / 2.2 points | 10% / 9% | 12.4% / 6.0% | −39% | base |
| `slots20_tracker` | 13.6% / 9.2% | +1.5 / +3.4 | 3.1 / 2.8 | 17% / 16% | 13.9% / 8.7% | −60% | spread wider |
| `slots60` | 7.6% / 3.6% | −4.5 / −2.2 | 0.9 / 0.8 | 24% / 21% | 10.2% / 4.6% | −33% | fails 3 halves |
| `slots60_tracker` | 11.3% / 9.7% | −0.8 / +3.9 | 0.9 / 0.9 | 32% / 29% | 13.5% / 8.5% | −60% | eligible |
| `dyn5_25` | 10.1% / 5.0% | −2.0 / −0.8 | 1.8 / 1.5 | 13% / 12% | 11.7% / 5.3% | −41% | fails 4 halves |
| `dyn5_25_tracker` | 12.5% / 9.2% | +0.4 / +3.4 | 1.6 / 1.4 | 20% / 18% | 13.7% / 8.4% | −61% | **pick** |
| `dyn5_10` | 8.7% / 4.2% | −3.4 / −1.6 | 1.1 / 0.8 | 21% / 19% | 10.9% / 5.1% | −36% | fails 4 halves |
| `dyn5_10_tracker` | 11.8% / 9.1% | −0.3 / +3.3 | 1.0 / 0.7 | 28% / 25% | 13.5% / 8.0% | −60% | eligible |
| `dyn3_25` | 8.9% / 3.6% | −3.1 / −2.2 | 1.3 / 1.2 | 17% / 15% | 10.7% / 4.2% | −38% | fails 4 halves |
| `dyn3_25_tracker` | 11.9% / 9.0% | −0.1 / +3.2 | 1.1 / 1.1 | 25% / 22% | 13.4% / 8.2% | −61% | eligible |
| Tracker held alone | 6.9% / 12.1% | | | | | −57% | |

"Per pound invested" is the return less what the cash or tracker earned, divided by the share invested in trades. It is a rough figure from means, not a per-trade test.

- **The gain is the tracker, not the dynamic sizing.** Without the tracker, every dynamic rule earned less than the registered book in every half, and less per pound invested, so capping trades by free cash did not pick better trades out of the bursts. Adding the tracker lifted every rule by 1.5 to 3.7 points a year in development and by 3.4 to 6.1 in confirmation. Against `slots20_tracker`, the plain registered book with idle cash in the tracker, the pick earned 1.1 points a year less in development and the same in confirmation. `slots20_tracker` failed only because its random-order spread was 0.6 points wider than `slots20`'s. What dynamic sizing does buy is a narrower spread: the result depends less on which signals happened to get a slot.
- **In the confirmation window the tracker held alone beat every column.** The tracker returned 12.1% a year against the registered book's 5.8%. In development the book led, 12.1% against 6.9%. The primary's trades roughly matched the market (median matched excess about 0 in both windows), so tracker columns did best when the market was strong. The tracker's 2013–2025 figure carries some survivorship lift, since delisted names stop at their last bar.
- **The tracker adds market drawdown.** Tracker columns fell 60–61% from peak in 2000–2012, against 39% for the registered book, because the tracker share took the full 2008 fall. The two figures are not like for like: the lab carries each position at its final return from the fill, so book drawdowns are understated, while tracker cash is marked daily. A version review must compare marked-to-market drawdowns before relying on this.
- The slot-count lab put about a third of the wider books' loss on idle cash, with cash earning nothing. Earning the market on that cash, `slots60_tracker` closed 3.7 of `slots60`'s 4.5-point development gap and beat `slots20` in confirmation. Its trades still earned less per pound invested (10.2% against 12.4%, and 4.6% against 6.0%), so the burst trades remain weaker. The cash simply earned the market instead of nothing.
- Both windows were already read, so the pick is design input for the version review, not evidence. It meets L733's trigger: that idea stays open with this result. The pick is queued as one version-review candidate (N282), alongside `slots20_tracker` as the simpler comparator. Nothing is sealed, and the book and the bench are unchanged.

## 6h. Score lab (exploratory, before deletion)

**Question (owner, 2026-11-30).** "We might as well maximise the use of the data whilst we have it. We don't need to target the best historical trades — a screen that seems to reliably find trades that offer good market outperformance and ideally turn over relatively quickly to benefit from a multiplier effect would be good enough." So the lab looks for a screen, not the best trades.

**Target.** The primary outcome is **outperformance per capital-year**: each episode's `matched_excess` divided by the years it held capital. Years held are the calendar days from `fill_session` to `exit_session` over 365, with days floored at 5 (`MIN_DAYS_HELD`) so a very short trade cannot blow up the ratio. Outperformance per trade (`matched_excess`) and the fair-cost return (`decision_return_floor`) are reported beside it. A set of trades is summarised by its **capital-days excess**: summed outperformance over summed years held.

**Scores** (fixed before the first run in `src/value_investor/strategy_book_score_lab.py`). Every feature is first turned into its percentile among primary signals of strictly earlier signal sessions (none until 250 earlier values exist).

| Score | Rule |
|---|---|
| `price_position` | Mean percentile of the distance above the 52-week low and the distance from the 200-day average |
| `fitted_top5` / `fitted_top10` | Signed mean of the 5 / 10 features most rank-correlated with outperformance per capital-year on the **fit window** (development first half), then frozen; the weights are committed in the store |
| `screen_composite` | The screen's own composite score, as a contrast |

Each score is checked on the **check window** (development second half), which the fit did not see, and reported on the whole development window, the confirmation window and both confirmation halves.

For each score and section the lab reports:

- the rank correlation with each outcome;
- fifths and deciles by score, each with count, hit rate (share beating the market), median and mean outperformance, median days held, capital-days excess and median fair-cost return;
- the 20-slot book ranked by the score, and with the bottom fifth skipped, against the random-order median;
- the **screen**: keep only signals whose score is in the top half or the top fifth, and compare the kept trades with every signal of the section: share kept, hit rate, capital-days excess, median days held, and the 20-slot book of the kept set against the all-signal registered-order book and the random-order median.

The screen cut is on the score's point-in-time percentile among strictly earlier signals' scores, so it uses no later data. The fitted scores are means of percentiles, so their raw values bunch near 0.5, and a fixed raw cut would keep far fewer than a fifth. A signal with no score, or one before 250 earlier scored signals, is not kept.

**Choice rule (fixed before the first run).** A score is eligible when:

- on the check window, its rank correlation with outperformance per capital-year is above zero;
- on the check window, its top-fifth screen has both a higher capital-days excess and a higher hit rate than all signals; and
- in both confirmation halves, its top-fifth screen's capital-days excess is above all signals'.

The pick is the eligible score with the largest check-window capital-days excess gain of its top-fifth screen. A cell suppressed for size counts as a failure. No eligible score means no pick. Both windows are spent, so a pick is a candidate for the version review, not evidence. It seals nothing and does not change the book or the bench.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal score-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/score-lab-results
git add docs/data/strategy_book_score_lab.json
git commit -m "Strategy-book score lab: both-window scores"
git push -u origin cursor/score-lab-results
```

It walks both windows once, like the other labs (similar run time and memory; `--batch-size` works the same way); the scoring itself takes seconds. It prints one row per section and score (rank correlation and the top-fifth screen against all signals), then the choice rule's result, and writes `docs/data/strategy_book_score_lab.json` with aggregates only; the privacy guard runs before the write. It needs the committed development block and the reveal, and refuses once `deleted_at` is stamped, so run it before step 7. The rehearsal store and the other lab files are untouched.

**Result (run 2026-12-01, both windows reproduced): no pick.** No score passed all five checks. `fitted_top5` came closest: it passed all three check-window tests, then its top-fifth screen fell below all signals in both confirmation halves. `screen_composite` failed all five checks.

All primary signals, for reference:

| Window | Signals | Hit rate | Capital-days excess | Median days held | 20-slot book (registered / random median) |
|---|---|---|---|---|---|
| Check (2006–2012) | 1,881 | 48.7% | +0.1% | 76 | 7.1% / 7.8% |
| Confirmation first half (2013–2019) | 2,151 | 49.0% | +0.1% | 91 | 3.8% / 5.3% |
| Confirmation second half (2019–2025) | 1,962 | 49.8% | +0.3% | 66 | 7.0% / 6.8% |

Each score's top-fifth screen, against those figures:

| Score | Rank correlation: fit / check / confirmation | Capital-days excess: check / conf. 1st half / conf. 2nd half | Hit rate, check | Median days held, check / confirmation | 20-slot book vs registered, check / confirmation | Checks failed |
|---|---|---|---|---|---|---|
| `price_position` | −0.01 / −0.04 / +0.01 | −4.4% / +1.8% / +0.3% | 46.4% | 81 / 91 | −7.8 / −0.5 points | 4 of 5 |
| `fitted_top5` | +0.10 / +0.01 / −0.02 | +0.9% / −5.3% / −3.0% | 49.0% | 60 / 64 | −3.0 / −6.3 | 2 (both confirmation halves) |
| `fitted_top10` | +0.11 / +0.01 / −0.02 | −0.2% / +4.5% / −2.9% | 47.6% | 61 / 61 | −3.8 / −4.7 | 3 of 5 |
| `screen_composite` | −0.00 / −0.02 / −0.03 | −3.7% / −1.5% / −2.4% | 45.3% | 71 / 70 | −7.6 / −3.0 | 5 of 5 |

Capital-days excess is summed outperformance over summed years held, for the trades kept.

- **The signals beat the market about half the time.** Across every window, about 49–50% of primary trades beat the market, and outperformance per capital-year is close to zero: +1.2% in development, +0.2% in confirmation. The book's return comes from holding fair-cost-positive trades while the market rises, not from picking market-beating names.
- **No score sorted the trades out of sample.** Outside the fit window, every rank correlation was within ±0.05. The fitted scores reached about +0.10 on the half they were fitted on, then fell to about +0.01 on the check window and below zero on confirmation, which is the usual sign of overfitting. Their top features favoured names that had fallen less from their 52-week high and sat higher in their recent range. That is the opposite of the strategy's short-term-low entry, and it did not hold up either.
- **Faster turnover came without better trades.** The fitted screens held trades for about 60 days at the median, against 76–83 for all signals, so they would turn capital over about a quarter faster. Their outperformance per capital-year was no better, though, so there is no edge to multiply.
- **Screening starved the 20-slot book.** A top-fifth screen gave the book fewer signals to choose from, so it held more cash. The screened book trailed the registered book in every section outside the fit, except `price_position` in the first confirmation half (+2.1 points). Ranking same-day signals by any score, instead of screening them out, moved the book by no more than 1.6 points against the random-order median in either direction. The top-fifth cut also kept between 13% and 27% of signals depending on the window, because the score's percentile among earlier signals drifts.
- Both windows were already read, so this is design input, not evidence. With no pick, L734 (a forward fixed score beside the ticker order) is dropped. Nothing is sealed, and the book and the bench are unchanged.

## 6i. Spike lab (exploratory, before deletion)

**Question (owner, 2026-12-02).** "See if it is possible to take advantage of volatility: whether a high rate of change in price can be acted on if, on average, a short-term spike tends to quickly revert to the trend, for a sell and re-enter move." It serves the exit and hold rules. The book buys cheap names at short-term lows and lets rises run behind a ratcheting floor. The lab asks whether a fast spike inside a held trade is better sold and bought back.

**Episodes.** The primary's own mature episodes in both windows that the walk closed, held from the fill to the registered exit. Each episode is replayed on its daily adjusted closes. The registered fill, exit session and exit price do not change. A variant only adds sell-and-buy-back round trips inside the episode. Episodes still open at the end of the data are counted under `replay.not_replayed` and are not replayed. As a self-check, `replay.registered_return_mismatches` counts replayed episodes whose rebuilt fair-cost return differs from the walk's. It should be 0.

**Rule (fixed before the first run in `src/value_investor/strategy_book_spike_lab.py`).**

- **Trigger**, read at a close while held, strictly after the close of the fill or of the latest buy-back. Take the rise over `k` sessions, `close[t] / close[t-k] - 1`. Divide it by the standard deviation of the 60 daily returns ending at `t-k`, scaled by the square root of `k`. The trigger fires when the result reaches the variant's threshold. The yardstick ends before the rise, so the spike does not inflate its own volatility. The plain variant needs a 10% rise instead. Only closes up to `t` are read.
- **Sale** at the next session's close, the same way the walk fills its exits.
- **Buy-back** at the close after the first close at or below the reference, or at the close 10 sessions after the sale, whichever comes first. The reference is either the close `k` sessions before the trigger (the pre-spike close) or the 20-session average at the trigger.
- **Cap.** No sale is made on or after the registered exit session. If the buy-back would fall on or after that session, the variant stays out, so a thesis break or floor exit while the name is sold leaves it sold.
- **Costs.** The fill's buy and the final sell are the registered fair costs. Each completed round trip also pays the fair sell and buy costs plus an extra 0.1% (`EXTRA_ROUND_TRIP_COST`). These costs scale the wealth at the time of the trade. The **stress** basis adds 0.5% stamp duty on each buy-back, as a UK book would pay. With no trigger, a variant's return equals the registered return.

| Column | Trigger | Buy-back reference |
|---|---|---|
| `spike_k1_z2` | 1-session rise of 2 volatility units or more | Pre-spike close |
| `spike_k1_z3` | 1-session rise of 3 units or more | Pre-spike close |
| `spike_k3_z2` | 3-session rise of 2 units or more | Pre-spike close |
| `spike_k3_z3` | 3-session rise of 3 units or more | Pre-spike close |
| `spike_k5_z2` | 5-session rise of 2 units or more | Pre-spike close |
| `spike_k5_z3` | 5-session rise of 3 units or more | Pre-spike close |
| `spike_k5_pct10` | 5-session rise of 10% or more | Pre-spike close |
| `spike_k3_z3_sma20` | 3-session rise of 3 units or more | 20-session average at the trigger |

The lab reports the following for each variant, window and half, at the rehearsal cost and at the stress cost:

- **Triggers:** count, episodes triggered, and the share that reverted. A trigger reverted when the buy-back, or the registered exit if the variant stayed out, came below the sale price. The lab also splits the triggers by how they ended (bought back on reversion, after the wait, or stayed out), and gives the sessions out and the share of held sessions spent out.
- **Gain per trigger:** median and mean, measured as sale price over buy-back price after the round trip's costs.
- **Missed runners:** triggers bought back after the wait above the sale price, or where the variant stayed out and the exit was higher. The lab gives their count and cost.
- **Episodes:** fair-cost and matched-excess median and mean. The paired difference against the registered episode is given as mean, median, entry-week standard error and the shares better and worse, over all episodes and over triggered episodes only.
- **Capital-days return,** on two bases: with the sold days counted as idle cash, and over the invested days only.

**Choice rule (fixed before the first run).** The rule reads the stress cost. A variant is eligible when all of these hold:

- in all four halves (development first and second, confirmation first and second), its paired mean gain over the registered episode is above zero;
- in all four halves, its paired median is not below zero;
- in both whole windows, more than half of its triggers reverted.

The pick is the eligible variant with the largest smaller-of-the-two whole-window paired means. A cell suppressed for size counts as a failure. No eligible variant means no pick. Most episodes have no trigger, so the all-episode median is usually zero and the mean carries the test; the triggered-only median is reported beside it. Both windows are spent, so a pick is a candidate for the version review, not evidence. It seals nothing and does not change the book or the bench.

```bash
git checkout main && git pull
pip install -e .
ftse-strategy-book-rehearsal spike-lab --build ~/hsr-build --mid-build ~/hsr-mid-build \
  --sharadar-dir ~/sharadar
git checkout -b cursor/spike-lab-results
git add docs/data/strategy_book_spike_lab.json
git commit -m "Strategy-book spike lab: both-window scores"
git push -u origin cursor/spike-lab-results
```

It walks both windows once, like the other labs, with similar run time and memory, and `--batch-size` works the same way. Each batch's episodes are replayed while that batch's closes are loaded, which adds seconds: about 11,000 synthetic episodes took 6 seconds. It prints one row per window and variant, then the choice rule's result. It writes `docs/data/strategy_book_spike_lab.json` with aggregates only, and the privacy guard runs before the write. It needs the committed development block and the reveal, and it refuses once `deleted_at` is stamped, so run it before step 7. The rehearsal store and the other lab files are untouched.

**Result (run 2026-12-03, both windows reproduced): no pick.** Every variant failed all six checks: the paired mean was below zero in all four halves, and fewer than half the triggers reverted in both windows. The all-episode paired median was 0 everywhere, because most episodes had no trigger, so that check passed. All 7,915 closed episodes were replayed (3,802 in development, 4,113 in confirmation), and every rebuilt registered return matched the walk's. The registered episodes made a mean fair-cost return of +2.05% in development and +1.13% in confirmation, held for 56–57 sessions at the median.

| Variant | Triggers | Reverted | Bought back on reversion | Missed runners | Held time sold | Gain per trigger, median | Paired mean, triggered only | Paired mean, rehearsal cost | Paired mean, stress cost |
|---|---|---|---|---|---|---|---|---|---|
| `spike_k1_z2` | 4,781 / 4,444 | 49% / 49% | 28% / 27% | 48% / 48% | 19% / 16% | −0.45 / −0.45 | −1.16 / −1.37 | −0.82 / −0.93 | −1.41 / −1.42 |
| `spike_k1_z3` | 1,558 / 1,456 | 47% / 46% | 17% / 16% | 52% / 53% | 7% / 6% | −0.64 / −0.79 | −1.04 / −1.20 | −0.36 / −0.36 | −0.54 / −0.52 |
| `spike_k3_z2` | 3,427 / 3,305 | 46% / 46% | 13% / 12% | 53% / 53% | 15% / 14% | −0.71 / −0.76 | −1.06 / −1.46 | −0.63 / −0.83 | −1.05 / −1.19 |
| `spike_k3_z3` | 943 / 1,010 | 45% / 45% | 6% / 5% | 54% / 55% | 4% / 4% | −0.81 / −0.90 | −0.94 / −1.35 | −0.21 / −0.29 | −0.32 / −0.40 |
| `spike_k5_z2` | 2,653 / 2,647 | 46% / 46% | 8% / 6% | 53% / 53% | 12% / 11% | −0.64 / −0.73 | −1.04 / −1.27 | −0.52 / −0.61 | −0.85 / −0.90 |
| `spike_k5_z3` | 695 / 727 | 46% / 44% | 2% / 1% | 53% / 56% | 3% / 3% | −0.75 / −1.12 | −0.77 / −1.47 | −0.13 / −0.24 | −0.21 / −0.32 |
| `spike_k5_pct10` | 1,187 / 1,024 | 49% / 48% | 7% / 4% | 50% / 52% | 5% / 4% | −0.37 / −0.58 | −0.52 / −1.03 | −0.14 / −0.23 | −0.26 / −0.33 |
| `spike_k3_z3_sma20` | 945 / 1,011 | 44% / 47% | 21% / 20% | 48% / 49% | 4% / 4% | −0.82 / −0.65 | −1.08 / −1.32 | −0.24 / −0.29 | −0.36 / −0.40 |

Each cell is development (2000–2012) / confirmation (2013–2025). Returns are percentage points of episode return. Gain per trigger and the triggered-only paired mean are at the rehearsal cost. "Bought back on reversion" is the share of triggers bought back because the price fell to the reference. The rest were bought back after the 10-session wait or stayed out to the registered exit.

- **Spikes in held names did not revert; they ran on slightly more often than not.** In every variant and window, 44–49% of triggers ended below the sale price. Few sales got their buy-back price: the price fell back to the pre-spike close within 10 sessions after 1–28% of triggers, and after 6% or fewer for the 3- and 5-session 3-unit rises. Most trades were bought back after the wait at a higher price. About half of all triggers were missed runners, each costing a median 2.9–4.0 points at the rehearsal cost.
- **It loses at the US cost, without stamp duty.** All 32 half-window cells were negative at the rehearsal cost too, from −0.04 to −1.12 points. Stamp duty only deepens the loss, by 0.07–0.61 points. So the answer is no both in the US and in the UK, and costs do not decide it: the median trade lost before stamp duty, because the buy-back price was above the sale price. On episodes that triggered, the loss was about 0.5–1.5 points per episode at the rehearsal cost. The strictest variants (`spike_k5_z3`, `spike_k5_pct10`) lost least only because they traded least. They spent about 3–5% of held time sold.
- **The gain per trigger is skewed, but not enough.** The one-session and plain 10% variants had a positive mean gain per trigger in development (+0.5 to +3.7 points at the rehearsal cost), This came from a few large falls after a spike, almost all in the first development half (2000–2006). In confirmation the means were negative, and the medians were negative in both windows. The missed runners outweighed the rare large falls in every half.
- **Freeing capital does not rescue it.** The registered episodes earned 9.8% a capital-year in development and 5.5% in confirmation. Counting only the days invested, as if sold days cost no capital, every variant earned less at the stress cost: at best 9.0% and 4.1% (`spike_k5_z3`), and −1.7% for `spike_k1_z2` in confirmation.
- Both windows were already read, so this is design input, not evidence. With no pick and no variant near passing, L736 is dropped. The registered hold rules (let rises run behind the ratcheting floor) are unchanged. Nothing is sealed, and the book and the bench are unchanged.

## 7. Delete (by 2026-12-09 at the latest)

```bash
rm -rf ~/sharadar ~/hsr-build ~/hsr-mid-build
```

That removes the zips, both builds, every `signals_cache*.csv.gz`,
`daily.csv.gz`, the panels and the rehearsal scratch. The scratch also holds
the temporary daily-bar split (`_tapes-*` folders) while `develop` or `reveal`
runs; the runner deletes it at the end, but an interrupted run can leave one
behind, and this command removes it. If you used `--scratch`, delete that
directory too (including any `_tapes-*` folder in it). Also remove any copy in `~/Downloads` or the home folder
the download ran in, empty the Recycle Bin (or Trash), and delete any File
History, OneDrive, Time Machine or other backup or sync copy that holds these
directories.

## 8. Confirm deletion and stamp the store

```bash
ftse-historical-replay confirm-deleted
ftse-strategy-book-rehearsal confirm-deleted --check ~/sharadar --check ~/hsr-build --check ~/hsr-mid-build
git add docs/data/historical_screen_replay.json docs/data/historical_screen_replay_midcap.json \
  docs/data/strategy_book_us_rehearsal.json
git commit -m "Confirm deletion of the Sharadar month's licensed files"
git push
```

The first command stamps the screen-replay stores. The second copies that
stamp into `licensed_data.deleted_at` of the rehearsal store; it refuses if a
`--check` path still exists, or if the screen-replay stamp is older than the
rehearsal's first run (pass `--at <ISO time>` to give the time yourself). The
deletion warn clears on the next ops-monitor run.

## Ops-monitor

`check_strategy_book_us_rehearsal` reads the committed store and the lab stores daily and never
writes them. Both are excluded from GHA artifact commits.

| Title | Severity | When |
|---|---|---|
| Strategy-book US rehearsal: development block committed | info | A development block is in the store |
| Strategy-book US rehearsal: confirmation revealed | info | The reveal is in the store |
| Strategy-book US rehearsal: licensed data deletion due | warn | `first_used_at` is set and `deleted_at` is not |
| Strategy-book US rehearsal store unreadable | warn | The store is not valid JSON |
| Strategy-book exit lab: development-window scores committed | info | `strategy_book_exit_lab.json` exists (names the choice-rule pick) |
| Strategy-book exit lab round 2: development-window scores committed | info | `strategy_book_exit_lab_round2.json` exists (names the capital-days returns) |
| Strategy-book exit lab round 3: development-window scores committed | info | `strategy_book_exit_lab_round3.json` exists (names the choice-rule pick; seals nothing) |
| Strategy-book slot-ranking lab: scores committed | info | `strategy_book_ranking_lab.json` exists (names the registered order's slot-book return per window and the choice-rule pick) |
| Strategy-book sizing lab: scores committed | info | `strategy_book_sizing_lab.json` exists (names the registered book and the tracker alone per window, and the choice-rule pick; seals nothing) |
| Strategy-book slot-count lab: scores committed | info | `strategy_book_slot_count_lab.json` exists (names each count's random-order spread per window and the choice-rule pick; seals nothing) |
| Strategy-book score lab: scores committed | info | `strategy_book_score_lab.json` exists (names the check window's all-signal capital-days excess and hit rate, the eligible scores, the pick and its top-fifth screen gain; seals nothing) |
| Strategy-book spike lab: scores committed | info | `strategy_book_spike_lab.json` exists (names the eligible variants, the pick and its stress-cost paired mean per window; seals nothing) |

All are `auto_fixable=false`. None triggers rememo, ingest or engineering work.

## Performance

`develop` and `reveal` walk the book in batches of names (`--batch-size`,
default 400). Whole-book tables stay in memory in compact form: screen rows,
universe membership, sector breadth, statements, and a cross-name tape of
closes and basket candidates that matched baskets and the regime read. Daily
bars are split once per run, by ticker batch, into binary files under the
scratch directory (`_tapes-*`, deleted at the end of the run) and loaded one
batch at a time. A ticker's `sp500` and `sp400` specs share a book key, so
batches group tickers rather than universes. Whole episodes stream to the
scratch files as each batch finishes. The blocks equal a whole-book walk's for
any batch size: the tests compare batch sizes 10,000, 50 and 3 on the
synthetic fixture.

Before walking, the runner checks available memory with psutil when it is
installed (`pip install psutil`). When the estimate for the chosen batch size
is above what is available, it prints a warning and suggests a smaller
`--batch-size`.

`scripts/strategy_book_rehearsal_scale.py` writes synthetic build directories
and Sharadar-shaped tables of the real shape and runs the load, `develop` and
`reveal`, each in a fresh process. No licensed data is used. It reports peak
resident memory: `ru_maxrss` on Linux and macOS, psutil `peak_wset` on
Windows, and the tracemalloc peak otherwise.

```bash
python scripts/strategy_book_rehearsal_scale.py                    # default batch size
python scripts/strategy_book_rehearsal_scale.py --batch-size 100
```

Measured 2026-11-06 on a 4-core Linux VM (Python 3.12, pandas 3.1). The data
was 1,068 `sp500` names over 5,180,716 daily rows and 3,380 cap-rank names
over 12,699,270 daily rows, with 309 month-ends from 2000-01 to 2025-09.
Listings and delistings were staggered, and 150 names moved from the cap-rank
set into `sp500`. That is 4,448 names walked over 6,717 sessions.

| Run | Load | `develop` | `reveal` |
|---|---|---|---|
| Before batching (whole book) | 66 s, 3.7 GB | 328 s, 4.5 GB | 542 s, 5.1 GB |
| `--batch-size 400` (default) | 54 s, 1.7 GB | 256 s, 1.5 GB | 387 s, 1.7 GB |
| `--batch-size 100` | 55 s, 0.9 GB | 247 s, 1.3 GB | 371 s, 1.4 GB |
| `--batch-size 1000` | 56 s, 1.5 GB | 282 s, 2.5 GB | 412 s, 2.8 GB |

Each figure is the time and peak memory of that step alone. `develop` and
`reveal` include their own load. The store blocks from `--batch-size 100` and
`--batch-size 1000` are byte-identical to the whole-book run's, with 4,454 mature development and
4,265 mature confirmation primary episodes.

On a laptop with 8 GB of memory, the default is fine once other large
programs are closed. If the runner warns or Windows starts paging, use
`--batch-size 100`. Smaller batches cost almost no time. The synthetic run
skips the SEP cap-rank pass, which streams `stocks.csv.zip` in 2M-row chunks
twice. On Windows, check installed memory with
`systeminfo | findstr /C:"Total Physical"`.
