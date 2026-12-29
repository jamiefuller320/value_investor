# Forward-walk observe twin (no committed copy)

`tests/test_strategy_book_regime_wait_shadow.py` loads `src/value_investor/strategy_book_observe.py`
a second time via `importlib` so forward-walk identity compares the installed package module to a
fresh twin without maintaining a duplicate fixture that drifts when observe changes.

Fast PR-CI coverage: `tests/test_strategy_book_observe_forward_walk_twin.py`.

Slow forward-walk hash identity (`test_forward_walk_matches_main_observe_at_pin`) is marked
`committed_data` and runs on **CI Main Nightly** only; PR CI excludes that marker.