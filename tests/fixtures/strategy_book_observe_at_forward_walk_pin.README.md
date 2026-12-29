# `strategy_book_observe_at_forward_walk_pin.py`

Frozen copy of `src/value_investor/strategy_book_observe.py`. Used by
`tests/test_strategy_book_regime_wait_shadow.py` to prove the live observe module
matches a vendored twin when `session_hooks` is empty (no `git fetch` on shallow CI
checkouts). Episode inputs stay pinned via `FORWARD_WALK_PIN_COMMIT` in the test module.

Last synced with main observe: `f0f4dc702959` (2026-12-29; slot-ranking / forward observe
updates after `1f6d983`).

Regenerate only when forward observe semantics intentionally change:

```bash
cp src/value_investor/strategy_book_observe.py \
  tests/fixtures/strategy_book_observe_at_forward_walk_pin.py
```