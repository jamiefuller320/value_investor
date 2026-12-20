# `strategy_book_observe_at_forward_walk_pin.py`

Frozen copy of `src/value_investor/strategy_book_observe.py` at commit
`1f6d983f4e57bdf0e7decbe78dac5cf196ec3b7e` (main when the regime-wait shadow branch
started). Used by `tests/test_strategy_book_regime_wait_shadow.py` to prove the sealed
forward walk is unchanged when `session_hooks` is empty, without `git fetch` on shallow
CI checkouts.

Regenerate only when forward observe semantics intentionally change:

```bash
git show 1f6d983:src/value_investor/strategy_book_observe.py \
  > tests/fixtures/strategy_book_observe_at_forward_walk_pin.py
```