"""The committed version-review log stays countable for deferred triggers."""

from __future__ import annotations

import json
from pathlib import Path

LOG = Path("docs/data/strategy_book_version_reviews.json")


def test_completed_count_matches_logged_reviews():
    payload = json.loads(LOG.read_text(encoding="utf-8"))
    reviews = payload["reviews"]
    assert payload["completed_count"] == len(reviews)
    for row in reviews:
        assert str(row.get("id") or "").strip()
        assert str(row.get("completed_at") or "").strip()
