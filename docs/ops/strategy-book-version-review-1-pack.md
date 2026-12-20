# Strategy book version review 1 pack — fail-to-launch deadline (owner, 2026-12-19)

**Decision asked of the owner:** at version review 1, should the primary exit keep the **63-session
fail-to-launch deadline**, or should it be removed (keeping the checkpoint ladder and the
252-session time cap)?

This pack prepares evidence only. It does **not** change `owner-strategy-book-v0`, any
`registration_id`, sealed JSON, strategy-book code, or `docs/data/strategy_book_version_reviews.json`.

**Why now.** Owner, 2026-12-19: selling an unlaunched trade at session 63 regardless of price
“makes no sense” to them. The forward book’s first primary fills landed on **2026-11-11**
(`docs/data/strategy_book_observe.json`). Unlaunched opens from that cohort reach session 63
before the thickness gate is likely to fire, so fail-to-launch sales may land around
**mid-February 2027** unless the owner calls an earlier review.

**Human task:** `adhoc-strategy-book-version-review-1-deadline` in
[`human-tasks-checklist.md`](human-tasks-checklist.md#ad-hoc-when-triggered).

**Plan rule 4 (versions, not ideas):** thickness gate first (48 counted mature episodes, at most
6 per ISO entry week), then at most one promotion every 26 weeks; bench bar 2.5 standard errors,
same sign both halves, capital-days not worse than primary
([`strategy-reorientation-plan.md`](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04),
[`strategy-book-registration.md`](strategy-book-registration.md#8-scoring)).

**Prepared 2026-12-19** from main at `fb2e900a232`. Stores cited below are committed aggregates;
later refreshes move forward numbers.

---

## 1. The question

Should **owner-strategy-book-v0** promote to a new `registration_id` whose primary exit is:

- **Keep (status quo):** checkpoint ladder **with** fail-to-launch at session 63 and the 252-session
  time cap; or
- **Change:** checkpoint ladder **without** the fail-to-launch deadline (still subject to launch,
  floor, thesis breaks, reviews on the `ladder_no_deadline` clock, and the 252-session time cap)?

At most **one** such change per review. Anything else (for example the exit-lab pick
`lab_laddertier_tier`) would be a different promotion question and is not on the ballot here
except as background.

---

## 2. What the rule does today

**Primary exit (signed).** After a fill, the trade **launches** on the first close at or above
+10% over the fill. Launched trades exit on the ratcheting floor. An episode that has **not**
launched when the session index after the fill reaches **63** signals `fail_to_launch` at that
session’s close, whatever the price. A trade still open at session **252** signals `time_cap`.
Thesis breaks (section 5) apply throughout. Leaving the buy tier does **not** close the primary
episode.

**Worked failure (registration).** Fill 100. Best close in 63 sessions is 107.9. On session 63
the close is 96: fail-to-launch signals. Next close 95.6 is the sale — fair-cost loss about
4.95% before costs, matching the registration arithmetic
([`strategy-book-registration.md`](strategy-book-registration.md#4-exit)).

**Replay context (not forward evidence).** On the pre-signature replay across graduated markets,
about **three quarters** of fail-to-launch sales were below the entry fill; median fail-to-launch
return about **−6.5%** fair-cost on that replay window.

**Forward today.** `docs/data/strategy_book_observe.json` (`generated_at` 2026-12-18,
`data_commit` `5db9d255d60eba8e603c89d7fd3ef3254cfca92d`): **0** mature primary episodes,
**0** fail-to-launch closes, **71** open primary episodes, **79.8%** of capital-days in
episodes that have not launched (`boards.capital_view.unlaunched_capital_share`).

---

## 3. Candidates

| ID | Name | What it is | Evidence status |
|---|---|---|---|
| **Primary** | Ladder + 63-session deadline + 252 cap | Signed primary on `owner-strategy-book-v0` | Forward, US/UK replay, archive |
| **A** | `ladder_no_deadline` | Sealed **comparison column** on the same entries: primary ladder **without** fail-to-launch; unlaunched trades follow `draft_v0_exit` review timing (63-session reviews from recovery classification, sale at the fourth review), **not** a sale at the entry price. **Keeps the 252-session time cap.** Thesis breaks unchanged. | Scored forward (column episodes) and in US/UK/archive `paired_exits` with paired capital-days fields (see §5) |
| **B** | `lab_laddertier_tier` | Exit lab round 2 **pick**: after launch, ladder; **before** launch, hold until the name **leaves the buy tier** (no 63-session deadline). **Not** sealed, **not** forward-scored, development US signals only (2000–2012). Store marks `exploratory` / `evidence: false`. | `docs/data/strategy_book_exit_lab_round2.json` only |

---

## 4. Evidence tables

Percents are fair-cost episode return or matched excess unless noted. “Paired Δ” is
variant **minus** primary on the same entries, so a positive figure means the variant did better.
The rehearsal, replay and observe stores record `mean_difference` as primary minus comparison
(`strategy_book_observe._paired_board`); their signs are flipped here. The exit-lab stores record
`mean_difference_vs_primary` as variant minus primary and are shown as stored. **t** is mean
difference ÷ standard error where both are stored.

### 4.1 US point-in-time rehearsal

Store: `docs/data/strategy_book_us_rehearsal.json`. Parent rules:
`owner-strategy-book-v0`. Development **2000-01–2012-12**; confirmation **2013-01–2025-09**.
The **confirmation window was revealed once** for this rehearsal (`reveal.at` 2026-11-07;
`status: revealed`). It was already used for the value screen (hsr-v1) and is held for other
instruments; confirmation here is **reused**, not an untouched holdout.

| Window | Column | Mature *n* | Entry weeks | FC med | FC mean | ME med | CDR | Slot ann. | Slot MDD | Slot rand. med. | FTL *n* | FTL med | Below fill | Time cap *n* | Paired Δ mean | SE | *t* | Share prim. better |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Development | Primary | 3802 | 565 | +1.95% | +2.05% | −0.11% | 9.72% | 11.1% | −39.6% | 11.6% | 1121 | −2.22% | 58.4% | 34 | — | — | — | — |
| Development | **A** | 3802 | 567 | — | — | — | — | — | — | — | — | — | — | — | +1.52% | 0.19% | +7.92 | 10.5% |
| Confirmation | Primary | 4113 | 561 | +1.73% | +1.13% | −0.10% | 5.42% | 5.47% | −26.4% | 5.51% | 1253 | −2.89% | 61.5% | 21 | — | — | — | — |
| Confirmation | **A** | 4113 | 563 | — | — | — | — | — | — | — | — | — | — | — | +0.45% | 0.22% | +2.02 | 13.6% |
| Development | **B** | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| Confirmation | **B** | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — |

**B (lab only, development signals).** From `docs/data/strategy_book_exit_lab_round2.json`
`boards.whole` (same 3802 mature as lab primary): FC med **+3.50%**, ME med **+0.35%**, CDR
**11.39%**, held sessions med **48**, turns/slot-year **3.45**, slot ann. **9.63%**, slot MDD
**−36.2%**, FTL **0**, paired Δ vs primary **+1.26%** (SE 0.23%, **t** +5.44), variant better
**22.5%**. Exploratory only; not scored on confirmation or forward.

### 4.2 UK/Europe replay v1

Store: `docs/data/strategy_book_uk_replay_v1.json`. Development and single **holdout** reveal
(owner 2026-11-15).

| Window | Column | Mature *n* | Entry weeks | FC med | FC mean | ME med | CDR | Slot ann. | Slot MDD | Slot rand. med. | FTL *n* | FTL med | Below fill | Time cap *n* | Paired Δ mean | SE | *t* | Share prim. better |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Development | Primary | 556 | 174 | +1.81% | +2.47% | +0.30% | 11.34% | 6.94% | −5.81% | 6.53% | 188 | −2.52% | 60.6% | 5 | — | — | — | — |
| Development | **A** | 556 | 169 | — | — | — | — | — | — | — | — | — | — | — | +0.55% | 0.38% | +1.47 | 16.5% |
| Holdout | Primary | 470 | 187 | +0.63% | +0.82% | +0.26% | 5.15% | 2.86% | −21.1% | 2.74% | 91 | −3.29% | 61.5% | 0 | — | — | — | — |
| Holdout | **A** | 470 | 187 | — | — | — | — | — | — | — | — | — | — | — | +0.48% | 0.46% | +1.05 | 8.3% |

### 4.3 Archive replay (survivorship-biased, report-only)

Store: `docs/data/strategy_book_replay.json`, label `archive_buy_tier_only`. Only **30** mature
episodes (short entry window); treat as smoke test, not measurement.

| Column | Mature *n* | FC med | ME med | CDR | Slot ann. | Slot rand. med. | FTL *n* | FTL med | Below fill | Paired Δ mean | SE | *t* | Share prim. better |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Primary | 30 | +5.98% | +1.06% | 24.75% | 20.3% | 29.6% | 13 | −6.82% | 69.2% | — | — | — | — |
| **A** | 30 | — | — | — | — | — | — | — | — | +0.48% | 0.33% | +1.43 | 16.7% |

### 4.4 Forward book (`strategy_book_observe.json`)

| Column | Mature *n* | Counted toward gate | FTL closes | Paired Δ | Notes |
|---|---:|---:|---:|---|---|
| Primary | 0 | 0 | 0 | — | 95 primary episodes; first fill **2026-11-11**; scoring **2026-12-18** |
| **A** | 0 | — | — | — | 95 column episodes; paired board empty until mature |
| **B** | — | — | — | — | Not forward-scored |

**Earliest likely fail-to-launch (primary).** Example: `FOUR.L`, fill **2026-11-11**, still open
and unlaunched; `held_sessions` **25** on scoring date → **38** sessions remain to index 63
(market calendars differ by listing). Order-of-magnitude: **mid-February 2027** for the November
cohort if price never reaches +10%.

**Thickness gate (forward).** `boards.thickness_gate`: mature **0**, counted **0**, **6** distinct
entry ISO weeks so far, `span_sessions` **25** (need **63**), `ready` false. With the **6**
episodes-per-week count cap, existing six weeks contribute at most **35** counted episodes once
mature (5+6+6+6+6+6), below the **48** minimum — **at least two more entry weeks** are needed
even if fill volume continues.

### 4.5 Exit labs — deadline-related variants (compact)

Development US signals **2000–2012** only; `evidence: false` on all lab stores. Primary row in
each lab matches rehearsal development (3802 mature). **choice.failed** lists why each variant
did not win the lab pick.

| Round | Variant | Paired Δ mean | *t* | CDR (var.) | FTL *n* | `choice.failed` |
|---|---|---:|---:|---:|---:|---|
| 1 | `lab_ladder_newlow252` | +1.08% | 4.07 | 12.16% | 0 | `matched_excess_below_primary` |
| 1 | `lab_trail15_none` (no unlaunched deadline) | +4.94% | 8.63 | 13.01% | 0 | `matched_excess_below_primary` |
| 1 | `lab_trail15_deadline63` | +2.13% | 6.02 | 12.18% | 1101 | `matched_excess_below_primary` |
| 2 | **`lab_laddertier_tier` (pick)** | +1.26% | 5.44 | 11.39% | 0 | *(eligible pick)* |
| 2 | `lab_tier_deadline63` | +1.67% | 4.04 | 10.68% | 1101 | `capital_days_not_above_primary_second_half`, `matched_excess_below_primary` |
| 2 | `lab_ladder_deadline32` | −0.49% | −2.25 | 11.03% | 1979 | `paired_mean_not_above_zero_first_half`, `paired_mean_not_above_zero_second_half`, `matched_excess_below_primary` |
| 2 | `lab_ladder_stop8_deadline63` | +0.11% | 0.54 | 12.07% | 525 | `paired_mean_not_above_zero_first_half`, `matched_excess_below_primary` |
| 3 | `lab_trail15_both` | — | — | — | — | `matched_excess_below_primary` |

Sources: `docs/data/strategy_book_exit_lab.json`, `_round2.json`, `_round3.json`.

---

## 5. Capital-adjusted view

**Caveat (registration §8).** A higher **per-episode** median on the same entries is not the same
as better **capital use**. Longer holds tie up the 20-slot reference book; `capital_days_return`
and the slot-book path matter for promotion. Bench bar explicitly requires capital-days **not lower**
than the primary on 48 counted mature forward episodes (2.5 SE, both halves).

**What the stores show for removing the deadline (A vs primary).**

- **Paired episode lead:** **A** beats the primary on every source. US development **+1.52%** mean
  per episode (**t** ≈ **+7.9**); confirmation **+0.45%** (**t** ≈ **+2.0**); UK development
  **+0.55%**, UK holdout **+0.48%**, archive **+0.48%** (each under 1.5 SE). The primary is ahead
  on only **8–17%** of entries (`share_primary_better`); the median difference is zero, so most
  entries end the same way under both rules and the lead comes from trades the deadline sold that
  later recovered or launched.
- **Capital-adjusted, lab only.** The nearest sealed-lab shapes without a pre-launch deadline
  earned more per capital-day than the primary on US development: `lab_ladder_newlow252` CDR
  **12.16%** and `lab_trail15_none` **13.01%** against the primary's **9.72%**; the round-2 pick
  `lab_laddertier_tier` **11.39%**. Within one exit family the deadline also lowers capital-day
  return: trailing 15% with the 63-session deadline **12.18%**, without it **13.01%**
  (`lab_trail15_none`) or **13.91%** (`lab_trail15_newlow252`). These failed the lab pick on
  `matched_excess_below_primary` (median matched excess), not on capital-days. Development window
  only; `evidence: false`.
- **Capital path for primary** is in each store’s `capital` block (CDR, 20-slot book).
- **Paired capital-days (`ladder_no_deadline` vs primary, same mature entries).** Walker boards
  now publish `primary_capital_days_return`, `column_capital_days_return`, and
  `capital_days_difference` (**column minus primary**) on each `paired_exits` board
  (`strategy_book_observe._paired_board`; US/UK windows copy the same keys). Values use each
  column’s own `capital_return` and `held_calendar_days` (open = latest close). Slot-book paths
  for the column alone are still not in the committed aggregates.

| Source | Paired *n* | Primary CDR (paired set) | A CDR (paired set) | CDR Δ (A − primary) | FC mean Δ (A − primary) | A `unlaunched_capital_share` |
|---|---:|---:|---:|---:|---:|---:|
| US development | 3802 | n/a | n/a | n/a | +1.52% | n/a |
| US confirmation | 4113 | n/a | n/a | n/a | +0.45% | n/a |
| UK development | 556 | n/a | n/a | n/a | +0.55% | n/a |
| UK holdout | 470 | n/a | n/a | n/a | +0.48% | n/a |
| Archive `archive_buy_tier_only` (recomputed from `strategy_book_replay_episodes.json.gz`, scoring 2026-10-30) | 30 | 14.82% | 15.16% | **+0.34%** | +0.48% | 64.5% |
| Forward observe (2026-12-18; 0 mature) | 0 | — | — | — | — | — |

*US/UK rows cannot be filled.* Both stores were scored before the paired capital fields existed
and keep aggregates only, not episode rows. The US rehearsal's licensed Sharadar inputs were
deleted on 2026-12-06 (`licensed_data.deleted_at`), so it cannot be rerun. The UK replay allows
one reveal and refuses to rewrite development (`ReplayRefused` / `RevealRefused`); filling the
UK rows would need a new rescore-only phase over its encrypted fetch cache, if that cache still
exists. The nearest US capital evidence is the exit labs' development-window CDR (§5 above:
no-deadline lab shapes 12.2–13.9% against the primary's 9.7%). **Archive** row reproduced in this pack’s worktree with `PYTHONPATH=src` and
`build_boards` on the gzipped replay episodes.

**Reading:** on the archive smoke test, **A** earns slightly more per capital-day (**+0.34 pp**
annualised on stake-days) on the same 30 entries where the episode mean favours **A** by **+0.48 pp**
fair-cost — consistent in sign, smaller in magnitude because longer **A** holds add stake-days.
Thirty survivorship-biased episodes are a smoke test, not evidence. Forward episodes will carry
these fields from now on, so the thickness-gate review gets the column's capital view directly.

**Forward capital (primary only, immature).** CDR **−10.27%** annualised on stake-days so far;
20-slot reference **−45.0%** annualised (27 trades taken) — dominated by open marks and short
span; not evidence for any exit choice.

---

## 6. Risks of each choice

**Keep the 63-session deadline.**

- Sells unlaunched trades that might later launch or recover; owner concern for the Nov-2026 cohort.
- Median fail-to-launch outcomes are negative in replay and rehearsal; sales cluster below fill.
- Releases capital for new signals in a cash-limited slot book.

**Remove the deadline (promote A-like rule).**

- **Dead capital / slot crowding:** forward already spends **~80%** of capital-days unlaunched;
  removing the deadline extends that unless launch or other exits free slots.
- **Time cap backstop:** 252-session cap still forces an exit; reviews and thesis breaks still apply.
  `ladder_no_deadline` adds review-path exits before that for persistent unlaunched trades.
- **Episode vs capital trade-off:** paired tests favour **A** on mean episode return, and lab shapes
  without the deadline also show higher CDR. Sealed **A**'s own capital-days figure exists only on
  the 30-episode archive (+0.34 pp); US/UK cannot be recomputed (§5).

**Promote lab B (`lab_laddertier_tier`) instead.**

- Different rule (buy-tier exit before launch); left-tier sales dominate exits in the lab.
- Not forward-tested; would need a new sealed registration and a fresh scoring epoch.

**Do nothing before sales.**

- Demo mirror sends **primary** `pending_exit` orders, including fail-to-launch
  ([`strategy-book-demo-mirror.md`](strategy-book-demo-mirror.md)); practice account would mirror
  those sales unless the registration changes.

---

## 7. Timing options (neutral)

1. **Early version review (owner exception).** Rule 4 normally waits for the thickness gate.
   The owner may call an **ad-hoc review** before mid-February 2027, record the exception in
   `docs/data/strategy_book_version_reviews.json` when logging the decision, and promote at most
   one change if satisfied by evidence (still subject to bench/sibling bars for challengers).

2. **Wait for the thickness gate.** Continue primary until `boards.thickness_gate.ready` is true,
   accepting fail-to-launch sales on the forward book in the meantime (and demo mirror fills).

3. **Defer promotion; operational mitigation only.** Not a registration change: owner acknowledges
   forward fail-to-launch sales as scoring events for v0 history while deciding later. (Does not
   stop the rule or the demo mirror.)

4. **Reject change; keep v0.** Close the question for this review cycle; revisit in 26 weeks or
   when a sibling triggers early review.

**Thickness gate timing estimate (working).**

- Requirements: **≥48** counted mature episodes (≤**6** per ISO entry week), and **≥63** chart
  sessions from first fill to latest session (`strategy-book-registration.md` §9).
- As of **2026-12-18**: **6** entry weeks, **0** mature, **35** max countable from fills already
  in the book once they age 63 sessions.
- **First fail-to-launch** on the 2026-11-11 cohort: about **38** sessions after scoring → roughly
  **mid-February 2027** (listing-dependent).
- **Gate ready:** needs **≥8** entry weeks at the cap before counted mature can reach 48; the
  **last** of those weeks must itself be 63+ sessions old. If two further entry weeks arrive in
  late December / January and weekly fill volume stays similar to November, a reasonable
  **earliest** gate-ready window is **late Q2 2027** (not before counted mature reaches 48 and
  span_sessions ≥ 63). If entry volume falls, later.

---

## 8. What promotion would mean mechanically

| Step | Effect |
|---|---|
| Owner signs review | One row added to `docs/data/strategy_book_version_reviews.json` (this agent does **not** write it) |
| New `registration_id` | Frozen v0 with full history; primary exit on the new id is the promoted rule (e.g. ladder without fail-to-launch, 252 cap retained) |
| Comparison columns | New registration defines new `ladder_no_deadline` / controls as needed; old paired columns stay on v0 |
| Bench | Up to four challengers re-sealed at review; 2.5 SE bar on 48 counted mature forward episodes |
| Demo mirror | Follows **primary** of the active registration — would mirror the new exit after cutover |
| One change only | Cannot also promote a sibling or a second bench variant in the same review |

---

## 9. Owner decision

Review this pack, [`strategy-book-registration.md`](strategy-book-registration.md) §4 and §8, and
the cited stores. Tick one primary-path option and sign.

**Date:** **2026-12-20** (owner, Europe/London). Logged in
`docs/data/strategy_book_version_reviews.json` (`review-1`, `completed_count` 1).

**Primary exit for the next `registration_id`:**

- [x] **Keep** fail-to-launch at session 63 (remain on `owner-strategy-book-v0` until a later review)
- [ ] **Remove** fail-to-launch; promote **`ladder_no_deadline`-equivalent** primary (ladder + 252 cap + review path for unlaunched)
- [ ] **Other** (describe; must still be at most one sealed change): _______________

**Timing:**

- [x] Early review before ~mid-February 2027 (recorded exception to plan rule 4; thickness gate not ready)
- [ ] Wait for thickness gate (~estimate late Q2 2027 per §7)
- [ ] Decide after forward fail-to-launch closes are visible but before promotion

**Capital evidence:**

- [x] Accept episode paired evidence only for this decision (offline paired means; no forward promotion bar met)
- [ ] Wait for forward **`paired_exits.ladder_no_deadline` capital-days fields** at the thickness gate (§5) before signing promotion

**Notes:** No promotion at this review. **Revisit mid-February 2027** once the first forward
fail-to-launch closes land on the November 2026 cohort; compare against the
`ladder_no_deadline` column on the same entries and the candidate counterfactual ledger
([`strategy-book-candidate-counterfactual-ledger.md`](strategy-book-candidate-counterfactual-ledger.md),
merged #1650) for recycled-slot earnings. Deferred idea **N308** queued with trigger **2027-02-15** on
`owner-strategy-book-v0`.

---

## Appendix A — forward descriptive snippet (reproducible)

Point-in-time read of `docs/data/strategy_book_observe.json` at the pack’s store commit.

```python
import json
from collections import Counter
from datetime import date

obs = json.load(open("docs/data/strategy_book_observe.json"))
print("generated_at", obs["generated_at"], "data_commit", obs["data_commit"])
tg = obs["boards"]["thickness_gate"]
print("thickness_gate", tg)
prim = [e for e in obs["episodes"] if (e.get("column") or "primary") == "primary"]
print("primary episodes", len(prim), "open", sum(1 for e in prim if e.get("status") == "open"))
by_week = Counter()
for e in prim:
    fs = e.get("fill_session")
    if not fs:
        continue
    d = date.fromisoformat(str(fs)[:10])
    y, w, _ = d.isocalendar()
    by_week[f"{y}-W{w:02d}"] += 1
print("fills by ISO week", dict(sorted(by_week.items())))
print("max counted if all mature", sum(min(6, c) for c in by_week.values()))
unlaunched = [
    e for e in prim if e.get("status") == "open" and not e.get("launched")
]
unlaunched.sort(key=lambda e: e.get("fill_session") or "")
if unlaunched:
    e = unlaunched[0]
    print(
        "earliest open unlaunched",
        e.get("ticker"),
        e.get("fill_session"),
        "held_sessions",
        e.get("held_sessions"),
    )
```

---

## Appendix B — figures not in committed stores

Use this list when weighing promotion of **A** (`ladder_no_deadline`).

| Figure | Primary | Candidate A | Candidate B |
|---|---|---|---|
| Absolute FC / ME medians (US/UK/archive forward) | Yes | **No** (paired only) | Lab dev only |
| `capital_days_return` | Yes (not forward-mature) | Archive (30) now; forward from this change; US/UK not recomputable | Lab dev only |
| 20-slot book ann. / MDD / random median | Yes (not forward-mature) | **No** | Lab dev only |
| `held_sessions` median / calendar days mean | US/UK/archive: **No**; exit-lab primary: Yes | **No** | Lab dev only |
| `turns_per_slot_year` | **No** (except lab) | **No** | Lab dev only |
| Fail-to-launch count/median/share below fill | Yes | **No** (implicitly 0 by rule) | 0 in lab |
| Forward mature / paired | — | Waits on 63-session maturity | Not scored |

**Single computation recommended before promoting A:** capital-view boards for the
`ladder_no_deadline` column aligned with `docs/data/strategy_book_observe.json` and rehearsal
episodes.