"""Tests for epoch-0 weekday cron ensure on learning admit."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.epoch0_weekday_cron import (
    EPOCH0_WEEKDAY_SLOTS,
    cron_keys_for_market,
    cron_keys_for_policy,
    ensure_epoch0_weekday_crons,
    unmapped_admitted_markets,
)
from value_investor.market_shard_admission import admit_market_to_learning


@pytest.fixture(autouse=True)
def _cron_import_state_tmp(tmp_path, monkeypatch):
    path = tmp_path / "cron_job_import_state.json"
    monkeypatch.setattr("value_investor.cron_job_org_state._STATE_PATH", path)


def test_cron_keys_for_known_markets():
    assert cron_keys_for_market("asx200") == ["library-epoch0-weekday-asx"]
    assert cron_keys_for_market("euro_depth") == ["library-epoch0-weekday-euro"]
    assert cron_keys_for_market("ftse_smallcap") == ["library-epoch0-weekday-euro"]
    assert cron_keys_for_market("sp500") == [
        "library-epoch0-weekday-us-edt",
        "library-epoch0-weekday-us-est",
    ]
    assert cron_keys_for_market("tsx60") == [
        "library-epoch0-weekday-us-edt",
        "library-epoch0-weekday-us-est",
    ]
    assert cron_keys_for_market("nasdaq100") == [
        "library-epoch0-weekday-us-edt",
        "library-epoch0-weekday-us-est",
    ]
    # No explicit session defaults → do not inherit London→euro.
    assert cron_keys_for_market("unknown_market") == []


def test_unmapped_admitted_markets_flags_fallback_session():
    policy = {
        "ladder": {"admitted_learning_markets": ["sp500", "cac40"]},
    }
    assert unmapped_admitted_markets(policy) == ["cac40"]


def test_cron_keys_for_policy_unions_admitted_timezones():
    policy = {
        "ladder": {"admitted_learning_markets": ["sp500", "asx200", "euro_depth"]},
    }
    assert cron_keys_for_policy(policy) == [
        "library-epoch0-weekday-us-edt",
        "library-epoch0-weekday-us-est",
        "library-epoch0-weekday-asx",
        "library-epoch0-weekday-euro",
    ]


def test_unmapped_admitted_markets_empty_for_current_roster():
    policy = {
        "ladder": {"admitted_learning_markets": ["sp500", "asx200", "euro_depth", "ftse_smallcap"]},
    }
    assert unmapped_admitted_markets(policy) == []


def test_ensure_dry_run_builds_payloads():
    result = ensure_epoch0_weekday_crons(
        keys=["library-epoch0-weekday-us-edt"],
        dry_run=True,
    )
    assert result["skipped"] is False
    assert result["dry_run"] is True
    assert len(result["results"]) == 1
    job = result["results"][0]["payload"]["job"]
    assert job["title"] == EPOCH0_WEEKDAY_SLOTS["library-epoch0-weekday-us-edt"]["title"]
    assert job["schedule"]["hours"] == [14]
    assert job["schedule"]["minutes"] == [15]
    assert "library-epoch0-weekday.yml" in job["url"]


def test_ensure_skips_without_secrets(monkeypatch):
    monkeypatch.delenv("CRONJOB_API_KEY", raising=False)
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    result = ensure_epoch0_weekday_crons(markets=["sp500"], dry_run=False)
    assert result["skipped"] is True
    assert result["reason"] == "CRONJOB_API_KEY not set"


def test_ensure_skips_without_workflow_pat(monkeypatch):
    monkeypatch.setenv("CRONJOB_API_KEY", "cron-test-key")
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    result = ensure_epoch0_weekday_crons(markets=["asx200"], dry_run=False)
    assert result["skipped"] is True
    assert result["reason"] == "WORKFLOW_DISPATCH_PAT not set"


def test_admit_market_ensures_crons_once():
    policy: dict = {"ladder": {"admitted_learning_markets": []}}
    with patch("value_investor.market_shard_admission._ensure_epoch0_crons_after_admit") as ensure:
        ensure.return_value = {"skipped": False, "keys": ["library-epoch0-weekday-asx"]}
        assert admit_market_to_learning(policy, "asx200") is True
        ensure.assert_called_once_with("asx200")
        assert admit_market_to_learning(policy, "asx200") is False
        ensure.assert_called_once_with("asx200")


def test_admit_market_can_skip_cron_ensure():
    policy: dict = {"ladder": {"admitted_learning_markets": []}}
    with patch("value_investor.market_shard_admission._ensure_epoch0_crons_after_admit") as ensure:
        assert admit_market_to_learning(policy, "sp500", ensure_crons=False) is True
        ensure.assert_not_called()


def test_refresh_dispatch_sync_cron_ensures_epoch0(tmp_path: Path):
    """sync_cron path must not write committed docs/data/library/policy.json."""
    from value_investor.library_ingest_dispatch import refresh_euro_ingest_dispatch
    from value_investor.storage import write_json

    policy_path = tmp_path / "policy.json"
    write_json(
        policy_path,
        {"ladder": {"admitted_learning_markets": ["sp500"]}},
        compact=False,
    )
    library_root = tmp_path / "library"
    library_root.mkdir()
    dispatch_path = tmp_path / "euro_ingest_dispatch.json"

    with (
        patch(
            "value_investor.library_ingest_dispatch.evaluate_euro_ingest_dispatch",
            return_value={"mode": "sprint", "cron_morning": True},
        ),
        patch("value_investor.euro_ingest_cron_sync.list_cron_jobs", return_value=[]),
        patch(
            "value_investor.euro_ingest_cron_sync.sync_euro_ingest_cron_jobs",
            return_value={"results": []},
        ),
        patch(
            "value_investor.epoch0_weekday_cron.ensure_epoch0_weekday_crons_for_policy",
            return_value={"skipped": False, "keys": ["library-epoch0-weekday-us-edt"]},
        ) as epoch0,
        patch("value_investor.market_status.write_market_status", return_value="status.json"),
    ):
        evaluation = refresh_euro_ingest_dispatch(
            sync_cron=True,
            reconcile_parallel=False,
            policy_path=policy_path,
            library_root=library_root,
            dispatch_path=dispatch_path,
        )
    assert evaluation["epoch0_cron_sync"]["keys"] == ["library-epoch0-weekday-us-edt"]
    epoch0.assert_called_once()
    assert dispatch_path.is_file()


def test_refresh_dispatch_does_not_relist_after_list_failure(tmp_path: Path, monkeypatch):
    from value_investor.library_ingest_dispatch import refresh_euro_ingest_dispatch
    from value_investor.storage import write_json

    monkeypatch.setenv("CRONJOB_API_KEY", "test-key")
    policy_path = tmp_path / "policy.json"
    write_json(policy_path, {"ladder": {"admitted_learning_markets": ["sp500"]}}, compact=False)
    (tmp_path / "library").mkdir()
    with (
        patch(
            "value_investor.library_ingest_dispatch.evaluate_euro_ingest_dispatch",
            return_value={"mode": "sprint", "cron_morning": True},
        ),
        patch(
            "value_investor.euro_ingest_cron_sync.list_cron_jobs",
            return_value=None,
        ),
        patch(
            "value_investor.epoch0_weekday_cron.ensure_epoch0_weekday_crons_for_policy"
        ) as epoch0,
        patch("value_investor.market_status.write_market_status", return_value="status.json"),
    ):
        evaluation = refresh_euro_ingest_dispatch(
            sync_cron=True,
            reconcile_parallel=False,
            policy_path=policy_path,
            library_root=tmp_path / "library",
            dispatch_path=tmp_path / "dispatch.json",
        )
    epoch0.assert_not_called()
    assert evaluation["cron_sync"].get("rate_limited") or "429" in str(
        evaluation["cron_sync"].get("error", "")
    )
    assert evaluation["epoch0_cron_sync"].get("skipped") or "unavailable" in str(
        evaluation["epoch0_cron_sync"].get("error", "")
    )


def test_ensure_without_update_existing_only_creates_missing(monkeypatch):
    from value_investor import epoch0_weekday_cron as module

    monkeypatch.setenv("CRONJOB_API_KEY", "key")
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_x")
    key = list(module.EPOCH0_WEEKDAY_SLOTS)[0]
    store = {key: 101}
    calls: list[tuple[str, str]] = []

    def fake_request(method, path, **_kwargs):
        calls.append((method, path))
        return {"jobId": 9}

    monkeypatch.setattr(module, "cronjob_request", fake_request)
    monkeypatch.setattr(
        module,
        "load_job_id_store",
        lambda: (store, {}, True, frozenset()),
    )
    monkeypatch.setattr(
        module,
        "list_jobs_for_spec_keys",
        lambda _keys, _api: pytest.fail("should not list when every key is mapped"),
    )
    result = module.ensure_epoch0_weekday_crons(keys=[key], update_existing=False)
    assert calls == []
    assert [row["action"] for row in result["results"]] == ["present"]


def test_euro_sync_patches_only_changed_jobs(monkeypatch):
    from value_investor import euro_ingest_cron_sync as module
    from value_investor.cron_job_org_state import write_import_state

    monkeypatch.setattr(module, "EURO_DISPATCH_TO_SPEC_KEY", module.EURO_DISPATCH_TO_SPEC_KEY)
    evaluation = {"mode": "sprint"}
    desired = {name: (name == "morning") for name in module.EURO_DISPATCH_TO_SPEC_KEY}
    monkeypatch.setattr(module, "cron_enabled_for_dispatch", lambda _evaluation: desired)

    job_ids = {spec: 1000 + i for i, spec in enumerate(module.EURO_SYNC_SPEC_KEYS)}
    applied = {
        spec: desired[slot]
        for slot, spec in module.EURO_DISPATCH_TO_SPEC_KEY.items()
        if slot != "evening"
    }
    write_import_state(
        {
            "schema_version": 3,
            "pat_fingerprint_mode": "placeholder",
            "payload_sha256": {},
            "enabled_applied": applied,
        }
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_api.load_job_id_store",
        lambda: (job_ids, {}, True, frozenset()),
    )

    calls: list[str] = []

    def fake_patch(*, job_id, enabled, api_key):  # noqa: ARG001
        calls.append(f"PATCH /jobs/{job_id} enabled={enabled}")

    monkeypatch.setattr("value_investor.cron_job_org_api.patch_job_enabled", fake_patch)
    result = module.sync_euro_ingest_cron_jobs(evaluation, api_key="key", jobs=[{"jobId": 1}])
    evening_key = module.EURO_DISPATCH_TO_SPEC_KEY["evening"]
    assert calls == [f"PATCH /jobs/{job_ids[evening_key]} enabled={desired['evening']}"]
    unchanged = sum(row.get("action") == "unchanged" for row in result["results"])
    assert unchanged == len(module.EURO_SYNC_SPEC_KEYS) - 1


def test_epoch0_weekday_workflow_uses_artifact_commit_retry() -> None:
    text = Path(".github/workflows/library-epoch0-weekday.yml").read_text(encoding="utf-8")
    assert "scripts/gha_commit_artifacts.sh" in text
    assert "stefanzweifel/git-auto-commit-action@v6" not in text
    assert "git pull --rebase --autostash" not in text
    assert "docs/data/paper_automation/markets/**/weekday_batch_log.json" in text
    assert 'GHA_COMMIT_ATTEMPTS: "30"' in text
    assert "timeout-minutes: 20" in text
