# Strategy book bench seal draft — `skip_entry_regime_below` (version review 1)

**Book:** `owner-strategy-book-v0`  
**Status:** Draft for owner consideration at **version review 1** — not sealed.  
**Prerequisite:** **One free bench slot** (four slots are full). Retire one incumbent at the review or wait for the registration retirement bar.

Until sealed, forward development evidence lives in the **regime-wait shadow**
only ([strategy-book-regime-wait-shadow.md](strategy-book-regime-wait-shadow.md)).
Shadow marks do not count toward a future bench promotion bar; a sealed column
scores from its seal date forward.

## What the owner may sign (at most one bench seal, no promotion required)

1. **Retirement (if needed):** name the column leaving the bench.
2. **Seal** `skip_entry_regime_below` with this rule text (hash in `bench_seals`):

> skip_entry_regime_below is a filter challenger with a paired recovery entry. On each primary signal when the signal-session market regime is below (fewer than 50% of charted names in that market closed above their own 200-session average on that session, same definition as registration section 8), the filter does not keep that entry. The observe paired column regime_wait_bench opens no episode on that signal and re-arms on the first later session in the same market where regime is above, using only closes on or before that session. On that recovery session, if the name still meets the same entry conditions as the forward primary (value screen, short-term-low price rule, and gates when applied), it opens one regime_wait_bench episode linked to the original signal. If the market has not recovered within 126 chart sessions after the original signal, the pending re-arm expires and is dropped. Scored under section 8 bench rules: 48 counted mature episodes on the filter kept set, 2.5 entry-week standard errors, both halves same sign, capital-days return not below the primary's; the paired board also reports below-regime signal cohort wait-minus-primary fair-cost deltas.

3. **Scoring start:** from the seal date forward (default registration bar).
4. **Eng after signature:** add to `REVIEW_BENCH` / `bench_seals`, wire bench column (not the shadow path).

## What this act may not do

- Promote any challenger or change primary entry, exit, or gates
- Add a fifth slot without retiring one
- Treat shadow history as bench promotion evidence

## L146 / L145

| ID | Relation |
|----|----------|
| **L146** | Related (index stress deployment); not closed by sealing this filter alone. |
| **L145** | Related (exit stress overlay); complementary, not closed. |