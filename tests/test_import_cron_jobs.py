"""Tests for cron-job.org import helper."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def test_import_cron_jobs_dry_run_overnight_auto_review():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "overnight-auto-review", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE overnight auto-review (daily)"
    assert payload["schedule"]["hours"] == [2]
    assert payload["schedule"]["minutes"] == [45]
    assert "overnight-auto-review.yml" in payload["url"]


def test_import_cron_jobs_dry_run_library_cold_dual_write_catchup():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--job",
            "library-cold-dual-write-catchup",
            "--dry-run",
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert "catch-up" in payload["title"].lower()
    assert payload["schedule"]["hours"] == [0, 3, 6, 9, 12, 15, 18, 21]
    body = json.loads(payload["extendedData"]["body"])
    assert body["inputs"]["catchup_only_if_incomplete"] == "true"


def test_import_cron_jobs_dry_run_library_cold_dual_write():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--job",
            "library-cold-dual-write",
            "--dry-run",
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE library cold dual-write (daily)"
    assert payload["schedule"]["hours"] == [4]
    assert payload["schedule"]["minutes"] == [45]
    assert payload["schedule"]["wdays"] == [-1]
    assert "library-cold-dual-write.yml" in payload["url"]


def test_import_ingest_crons_includes_ops_backup_jobs():
    trigger = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    for job_key in (
        "ops-monitor-early",
        "overnight-auto-review",
        "library-cold-dual-write",
        "library-cold-dual-write-catchup",
    ):
        assert f"--job {job_key}" in trigger
    for workflow_path in (
        ".github/workflows/ops-monitor.yml",
        ".github/workflows/overnight-auto-review.yml",
        ".github/workflows/library-cold-dual-write.yml",
    ):
        assert workflow_path in trigger


def test_import_cron_jobs_dry_run_data_backup():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "data-backup", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE data backup (Sunday)"
    assert payload["requestMethod"] == 1
    assert payload["schedule"]["hours"] == [12]
    assert payload["schedule"]["minutes"] == [30]
    assert "data-backup.yml" in payload["url"]


def test_import_cron_jobs_dry_run_ci_data_invariants():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "ci-data-invariants", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE CI committed data invariants (daily)"
    assert payload["schedule"]["hours"] == [6]
    assert payload["schedule"]["minutes"] == [15]
    assert "ci-data-invariants.yml" in payload["url"]


def test_import_cron_jobs_dry_run_ci_main_nightly():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "ci-main-nightly", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE CI main nightly (daily)"
    assert payload["schedule"]["hours"] == [7]
    assert payload["schedule"]["minutes"] == [30]
    assert "ci-main-nightly.yml" in payload["url"]


def test_import_cron_jobs_dry_run_engineering_queue():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "engineering-queue", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE engineering queue (hourly weekdays)"
    assert payload["schedule"]["hours"] == list(range(24))
    assert payload["schedule"]["minutes"] == [15]
    assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5]
    assert "engineering-queue.yml" in payload["url"]


def test_import_cron_jobs_dry_run_dashboard_bridge():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "dashboard-bridge", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE dashboard bridge (every 10m)"
    assert payload["schedule"]["hours"] == list(range(24))
    assert payload["schedule"]["minutes"] == [0, 10, 20, 30, 40, 50]
    assert payload["schedule"]["wdays"] == [-1]
    assert "dashboard-bridge.yml" in payload["url"]


def test_import_cron_jobs_dry_run_ingest_loop_morning():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "ingest-loop-morning", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE ingest loop (weekday morning)"
    assert payload["schedule"]["hours"] == [7]
    assert payload["schedule"]["minutes"] == [5]
    assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5]
    body = json.loads(payload["extendedData"]["body"])
    assert body["inputs"]["target_workflow"] == "ingest-loop.yml"
    inner = json.loads(body["inputs"]["inputs_json"])
    assert inner["max_targets"] == "62"
    assert inner["max_bodies"] == "40"
    assert inner["max_runtime_seconds"] == "3600"
    assert "serial-workflow-coalesce-dispatch.yml" in payload["url"]


def test_import_cron_jobs_dry_run_ingest_loop_afternoon():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "ingest-loop-afternoon", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE ingest loop (weekday afternoon)"
    assert payload["schedule"]["hours"] == [10]
    assert payload["schedule"]["minutes"] == [5]
    body = json.loads(payload["extendedData"]["body"])
    inner = json.loads(body["inputs"]["inputs_json"])
    assert inner["max_targets"] == "62"
    assert inner["max_bodies"] == "40"


def test_import_cron_jobs_dry_run_ingest_loop_saturday_pre_sunday():
    script = Path("scripts/import_cron_jobs.py")
    for key, hour, title in (
        ("ingest-loop-saturday-evening", 20, "FTSE ingest loop (Saturday pre-Sunday deepen)"),
        ("ingest-loop-saturday-late", 23, "FTSE ingest loop (Saturday pre-Sunday catch-up)"),
    ):
        proc = subprocess.run(
            [sys.executable, str(script), "--job", key, "--dry-run", "--json"],
            check=True,
            capture_output=True,
            text=True,
        )
        rows = json.loads(proc.stdout)
        assert len(rows) == 1, key
        payload = rows[0]["payload"]["job"]
        assert payload["title"] == title
        assert payload["schedule"]["hours"] == [hour]
        assert payload["schedule"]["minutes"] == [5]
        assert payload["schedule"]["wdays"] == [6]
        body = json.loads(payload["extendedData"]["body"])
        inner = json.loads(body["inputs"]["inputs_json"])
        assert inner["max_targets"] == "62"
        assert inner["max_drain_generations"] == "6"
        assert "serial-workflow-coalesce-dispatch.yml" in payload["url"]


def test_import_cron_jobs_dry_run_disable_legacy_ingest():
    import os

    script = Path("scripts/import_cron_jobs.py")
    env = os.environ.copy()
    env.pop("CRONJOB_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, str(script), "--disable-legacy-ingest", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    rows = json.loads(proc.stdout)
    titles = {row["title"] for row in rows}
    assert "FTSE ingest loop (Mon/Wed/Fri morning)" in titles
    assert "Euro ingest loop (weekday morning)" in titles
    assert "Library ingest sprint (parallel morning)" in titles
    assert all(row["action"] == "would_disable" for row in rows)


def test_import_cron_jobs_library_ingest_7day_peak_and_offpeak():
    script = Path("scripts/import_cron_jobs.py")
    peak_keys = (
        "euro-ingest-loop-morning",
        "euro-ingest-loop-afternoon",
        "library-ingest-sprint-morning",
        "library-ingest-maintenance",
    )
    offpeak_keys = (
        "euro-ingest-loop-midafternoon",
        "euro-ingest-loop-evening",
        "library-ingest-sprint-evening",
        "library-ingest-maintenance-evening",
    )
    peak_wdays = [1, 2, 3, 4, 5, 6]
    offpeak_wdays = [-1]

    for key in peak_keys:
        proc = subprocess.run(
            [sys.executable, str(script), "--job", key, "--dry-run", "--json"],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)[0]["payload"]["job"]
        assert payload["schedule"]["wdays"] == peak_wdays, key
        assert "weekday" not in payload["title"].lower()

    for key in offpeak_keys:
        proc = subprocess.run(
            [sys.executable, str(script), "--job", key, "--dry-run", "--json"],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)[0]["payload"]["job"]
        assert payload["schedule"]["wdays"] == offpeak_wdays, key
        assert "daily" in payload["title"].lower()

    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--job",
            "library-ingest-maintenance-midafternoon",
            "--dry-run",
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    maint = json.loads(proc.stdout)[0]["payload"]["job"]
    assert maint["schedule"]["hours"] == [13]
    assert maint["schedule"]["minutes"] == [30]
    assert maint["schedule"]["wdays"] == offpeak_wdays
    assert "serial-workflow-coalesce-dispatch.yml" in maint["url"]
    body = json.loads(maint["extendedData"]["body"])
    assert body["inputs"]["target_workflow"] == "library-ingest-maintenance.yml"
    assert body["ref"] == "main"


def test_import_cron_jobs_epoch0_weekday_local_open_slots():
    script = Path("scripts/import_cron_jobs.py")
    expected = {
        "library-epoch0-weekday-asx": (0, 45),
        "library-epoch0-weekday-euro": (8, 45),
        "library-epoch0-weekday-us-edt": (14, 15),
        "library-epoch0-weekday-us-est": (15, 15),
    }
    for key, (hour, minute) in expected.items():
        proc = subprocess.run(
            [sys.executable, str(script), "--job", key, "--dry-run", "--json"],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)[0]["payload"]["job"]
        assert payload["schedule"]["hours"] == [hour], key
        assert payload["schedule"]["minutes"] == [minute], key
        assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5], key
        assert "library-epoch0-weekday.yml" in payload["url"]
        assert "08:25" not in payload["title"]


def test_import_cron_jobs_dry_run_learning_director_review():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "learning-director-review", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE learning director review (Sunday)"
    assert payload["requestMethod"] == 1
    assert payload["schedule"]["hours"] == [10]
    assert payload["schedule"]["minutes"] == [55]
    assert payload["schedule"]["wdays"] == [0]
    assert "learning-director-review.yml" in payload["url"]
    body = json.loads(payload["extendedData"]["body"])
    assert body["ref"] == "main"


def test_import_cron_jobs_dry_run_ops_monitor():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "ops-monitor", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE ops monitor (daily)"
    assert payload["requestMethod"] == 1
    assert payload["schedule"]["hours"] == [7]
    assert payload["schedule"]["minutes"] == [45]
    assert payload["schedule"]["wdays"] == [-1]
    assert "ops-monitor.yml" in payload["url"]


def test_import_cron_jobs_dry_run_memo_model_comparison_weekday():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [sys.executable, str(script), "--job", "memo-model-comparison", "--dry-run", "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "Memo model comparison (weekday)"
    assert payload["schedule"]["hours"] == [10]
    assert payload["schedule"]["minutes"] == [40]
    assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5]
    assert "memo-model-comparison.yml" in payload["url"]
    body = json.loads(payload["extendedData"]["body"])
    assert body["ref"] == "main"
    assert body["inputs"]["action"] == "generate"


def test_import_cron_jobs_dry_run_project_traffic_weekday():
    script = Path("scripts/import_cron_jobs.py")
    expected = {
        "project-traffic-midday": (12, 30, "FTSE project traffic (weekday midday)"),
        "project-traffic-eod": (17, 30, "FTSE project traffic (weekday EOD)"),
    }
    for key, (hour, minute, title) in expected.items():
        proc = subprocess.run(
            [sys.executable, str(script), "--job", key, "--dry-run", "--json"],
            check=True,
            capture_output=True,
            text=True,
        )
        rows = json.loads(proc.stdout)
        assert len(rows) == 1, key
        payload = rows[0]["payload"]["job"]
        assert payload["title"] == title
        assert payload["schedule"]["hours"] == [hour], key
        assert payload["schedule"]["minutes"] == [minute], key
        assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5], key
        assert "project-traffic.yml" in payload["url"]
        body = json.loads(payload["extendedData"]["body"])
        assert body["ref"] == "main"


def _load_import_cron_jobs_module(name: str):
    import importlib.util
    import sys

    path = Path("scripts/import_cron_jobs.py")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _patch_import_cron_job_id_store(
    mod,
    monkeypatch,
    tmp_path: Path,
    *,
    job_ids: dict[str, int] | None = None,
    pending_keys: list[str] | None = None,
) -> Path:
    """Point a loaded import_cron_jobs module at an isolated job-id JSON + module globals."""
    ids = dict(job_ids or {})
    pending = list(pending_keys or [])
    store_path = tmp_path / "cron_job_org_job_ids.json"
    store_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pending_keys": pending,
                "job_ids": {str(k): int(v) for k, v in ids.items()},
                "legacy_job_ids": {},
                "legacy_all_disabled": True,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_JOB_IDS_JSON", store_path)
    monkeypatch.setattr(mod, "KNOWN_JOB_IDS", dict(ids))
    monkeypatch.setattr(mod, "KNOWN_LEGACY_JOB_IDS", {})
    monkeypatch.setattr(mod, "LEGACY_ALL_DISABLED", True)
    monkeypatch.setattr(mod, "PENDING_JOB_ID_KEYS", frozenset(pending))
    return store_path


def test_cronjob_429_wait_seconds_retry_after_and_bare():
    mod = _load_import_cron_jobs_module("import_cron_jobs_wait_test")

    assert mod._cronjob_429_wait_seconds(retry_after="42") == 42.0
    assert mod._cronjob_429_wait_seconds(retry_after="999") == 120.0  # capped
    assert mod._cronjob_429_wait_seconds(retry_after="nope") == 2.0
    assert mod._cronjob_429_wait_seconds(bare=True) == 2.0
    assert mod._is_bare_429(detail="", retry_after=None) is True
    assert mod._is_bare_429(detail="", retry_after="5") is False


def test_cronjob_request_retries_once_with_retry_after_then_succeeds(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    mod = _load_import_cron_jobs_module("import_cron_jobs_retry_test")

    calls = {"n": 0}
    sleeps: list[float] = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"jobs":[]}'

    def fake_urlopen(request, timeout=60):  # noqa: ARG001
        calls["n"] += 1
        if calls["n"] < 2:
            raise urllib.error.HTTPError(
                url=request.full_url,
                code=429,
                msg="Too Many Requests",
                hdrs={"Retry-After": "1"},
                fp=io.BytesIO(b""),
            )
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    out = mod._cronjob_request("GET", "/jobs", api_key="k")
    assert out == {"jobs": []}
    assert calls["n"] == 2
    assert sleeps == [1.0]


def test_cronjob_request_aborts_after_two_bare_429s(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    mod = _load_import_cron_jobs_module("import_cron_jobs_abort_test")

    calls = {"n": 0}
    sleeps: list[float] = []

    def fake_urlopen(request, timeout=60):  # noqa: ARG001
        calls["n"] += 1
        raise urllib.error.HTTPError(
            url=request.full_url,
            code=429,
            msg="Too Many Requests",
            hdrs={},
            fp=io.BytesIO(b""),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    try:
        mod._cronjob_request("GET", "/jobs", api_key="k")
        raise AssertionError("expected CronJobRateLimitedError")
    except mod.CronJobRateLimitedError as exc:
        msg = str(exc)
        assert "cool off" in msg.lower() or "Cool off" in msg
        assert "do not parallel-retry" in msg
    assert calls["n"] == 2
    assert sleeps == [2.0]  # one short wait, then abort on second 429


def test_cronjob_request_non_429_still_raises_runtime(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    mod = _load_import_cron_jobs_module("import_cron_jobs_500_test")

    def fake_urlopen(request, timeout=60):  # noqa: ARG001
        raise urllib.error.HTTPError(
            url=request.full_url,
            code=500,
            msg="Server Error",
            hdrs={},
            fp=io.BytesIO(b"boom"),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        mod._cronjob_request("GET", "/jobs", api_key="k")
        raise AssertionError("expected RuntimeError")
    except RuntimeError as exc:
        assert "500" in str(exc)
        assert not isinstance(exc, mod.CronJobRateLimitedError)


def test_import_job_uses_known_job_id_without_list(monkeypatch):
    mod = _load_import_cron_jobs_module("import_cron_jobs_known_id_test")

    patched: list[str] = []

    def fake_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        patched.append(f"{method} {path}")
        return {}

    def boom_list(api_key):  # noqa: ARG001
        raise AssertionError("GET /jobs must be skipped when known jobId is seeded")

    monkeypatch.setattr(mod, "_cronjob_request", fake_request)
    monkeypatch.setattr(mod, "_list_jobs", boom_list)
    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["dashboard-bridge"]
    assert mod.KNOWN_JOB_IDS["dashboard-bridge"] == 8513740
    monkeypatch.setattr(mod, "_load_committed_payload_hashes", lambda: {})
    existing = mod._seed_known_jobs([spec])
    result = mod.import_job(
        spec,
        api_key="k",
        gh_pat="p",
        existing_by_title=existing,
    )
    assert result["action"] == "updated"
    assert result["jobId"] == 8513740
    assert patched == ["PATCH /jobs/8513740"]


def test_main_skips_list_for_dashboard_bridge_only(monkeypatch, tmp_path):
    mod = _load_import_cron_jobs_module("import_cron_jobs_main_skip_list_test")
    state_path = tmp_path / "cron_job_import_state.json"
    state_path.write_text(
        '{"schema_version":2,"pat_fingerprint_mode":"placeholder","payload_sha256":{}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_IMPORT_STATE_JSON", state_path)

    monkeypatch.setenv("CRONJOB_API_KEY", "cron-key")
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_test")
    list_calls = {"n": 0}

    def boom_list(api_key):  # noqa: ARG001
        list_calls["n"] += 1
        raise AssertionError("list should be skipped")

    def fake_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        assert method == "PATCH"
        assert path == "/jobs/8513740"
        return {}

    monkeypatch.setattr(mod, "_list_jobs", boom_list)
    monkeypatch.setattr(mod, "_cronjob_request", fake_request)
    monkeypatch.setattr(mod, "_load_committed_payload_hashes", lambda: {})
    rc = mod.main(["--job", "dashboard-bridge"])
    assert rc == 0
    assert list_calls["n"] == 0


def test_main_exits_3_on_rate_limited_list(monkeypatch, tmp_path):
    mod = _load_import_cron_jobs_module("import_cron_jobs_main_429_test")
    state_path = tmp_path / "cron_job_import_state.json"
    state_path.write_text(
        '{"schema_version":2,"pat_fingerprint_mode":"placeholder","payload_sha256":{}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_IMPORT_STATE_JSON", state_path)
    # import_cron_jobs reads docs/ops job_ids at exec_module time; isolate from committed main.
    _patch_import_cron_job_id_store(
        mod,
        monkeypatch,
        tmp_path,
        job_ids={},
        pending_keys=["orchestrator-sunday"],
    )

    monkeypatch.setenv("CRONJOB_API_KEY", "cron-key")
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_test")

    list_calls = {"n": 0}

    def boom_list(api_key):  # noqa: ARG001
        list_calls["n"] += 1
        raise mod.CronJobRateLimitedError("GET", "/jobs", detail="")

    def boom_patch(*_args, **_kwargs):
        raise AssertionError("must not PATCH when list returns 429")

    monkeypatch.setattr(mod, "_cronjob_request", boom_patch)
    monkeypatch.setattr(mod, "_list_jobs", boom_list)
    # Force GET /jobs so the rate-limit path is exercised (known jobIds skip the list).
    monkeypatch.setattr(mod, "_all_selected_have_known_ids", lambda _specs: False)
    rc = mod.main(["--job", "orchestrator-sunday"])
    assert rc == mod.EXIT_RATE_LIMITED
    assert list_calls["n"] == 1


def test_t212_catalogue_refresh_import_spec():
    mod = _load_import_cron_jobs_module("import_cron_jobs_t212_spec_test")
    spec = next(s for s in mod._job_specs() if s.key == "t212-catalogue-refresh")
    assert spec.workflow == "t212-catalogue-refresh.yml"
    assert spec.hours == [5]
    assert spec.minutes == [0]
    assert spec.wdays == [1]


def test_spare_sprint_crons_stay_enabled_when_backlog_is_empty(monkeypatch):
    mod = _load_import_cron_jobs_module("import_cron_jobs_spare_enabled_test")
    specs = {row.key: row for row in mod._job_specs()}
    spare_keys = (
        "library-ingest-sprint-morning",
        "library-ingest-sprint-afternoon",
        "library-ingest-sprint-midafternoon",
        "library-ingest-sprint-evening",
        "library-ingest-sprint-2-morning",
        "library-ingest-sprint-2-afternoon",
        "library-ingest-sprint-2-midafternoon",
        "library-ingest-sprint-2-evening",
    )

    def spare_must_not_read_the_euro_gate():
        raise AssertionError("spare enablement must not consult the euro ingest gate")

    monkeypatch.setattr(mod, "_euro_dispatch_enabled", spare_must_not_read_the_euro_gate)
    for key in spare_keys:
        assert mod._job_enabled(specs[key]) is True
        payload = mod._build_job_payload(specs[key], "github_pat_dry_run_placeholder")
        assert payload["job"]["enabled"] is True

    monkeypatch.setattr(
        mod,
        "_euro_dispatch_enabled",
        lambda: {"morning": False, "maintenance": True, "maintenance_evening": True},
    )
    assert mod._job_enabled(specs["euro-ingest-loop-morning"]) is False
    assert mod._job_enabled(specs["library-ingest-maintenance"]) is True
    assert mod._job_enabled(specs["library-ingest-maintenance-evening"]) is True


def test_cron_job_org_job_ids_cover_import_workflow_jobs():
    import re

    mod = _load_import_cron_jobs_module("import_cron_jobs_job_ids_wf_test")

    wf = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    keys = re.findall(r"--job\s+(\S+)", wf)
    missing = [k for k in keys if k not in mod.KNOWN_JOB_IDS and k not in mod.PENDING_JOB_ID_KEYS]
    assert not missing, f"missing committed jobIds for import workflow keys: {missing}"


def test_cron_job_org_job_ids_cover_all_import_specs():
    mod = _load_import_cron_jobs_module("import_cron_jobs_job_ids_all_test")

    specs = [s.key for s in mod._job_specs()]
    uncovered = [
        k for k in specs if k not in mod.KNOWN_JOB_IDS and k not in mod.PENDING_JOB_ID_KEYS
    ]
    assert not uncovered, f"spec keys missing from job_ids and pending_keys: {uncovered}"


def test_import_patches_when_stale_last_applied_fingerprint(monkeypatch):
    mod = _load_import_cron_jobs_module("import_cron_jobs_stale_fp_test")
    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["dashboard-bridge"]
    stale = "0" * 64
    assert stale != mod._committed_fingerprint_placeholder(spec)
    monkeypatch.setattr(mod, "_load_committed_payload_hashes", lambda: {spec.key: stale})

    patched: list[str] = []

    def fake_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        patched.append(f"{method} {path}")
        return {}

    monkeypatch.setattr(mod, "_cronjob_request", fake_request)
    existing = mod._seed_known_jobs([spec])
    result = mod.import_job(
        spec,
        api_key="k",
        gh_pat="github_pat_test",
        existing_by_title=existing,
    )
    assert result["action"] == "updated"
    assert patched == ["PATCH /jobs/8513740"]
    assert result["applied_payload_sha256"] == mod._committed_fingerprint_placeholder(spec)


def test_partial_run_saves_fingerprint_before_429_and_rerun_skips(monkeypatch, tmp_path):
    mod = _load_import_cron_jobs_module("import_cron_jobs_partial_429_test")
    state_path = tmp_path / "cron_job_import_state.json"
    state_path.write_text(
        '{"schema_version":2,"pat_fingerprint_mode":"placeholder","payload_sha256":{}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_IMPORT_STATE_JSON", state_path)
    monkeypatch.setenv("CRONJOB_API_KEY", "cron-key")
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_test")

    second_id = mod.KNOWN_JOB_IDS["ops-monitor-early"]
    calls: list[str] = []

    def fake_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        calls.append(f"{method} {path}")
        if method == "PATCH" and path == f"/jobs/{second_id}":
            raise mod.CronJobRateLimitedError("PATCH", path, detail="bare 429")
        return {}

    monkeypatch.setattr(mod, "_cronjob_request", fake_request)
    mod.CronApiCallCounter.count = 0

    rc = mod.main(
        [
            "--job",
            "dashboard-bridge",
            "--job",
            "ops-monitor-early",
            "--job",
            "overnight-auto-review",
        ]
    )
    assert rc == mod.EXIT_RATE_LIMITED
    after_abort = json.loads(state_path.read_text(encoding="utf-8"))
    first_fp = mod._committed_fingerprint_placeholder(
        next(s for s in mod._job_specs() if s.key == "dashboard-bridge")
    )
    assert after_abort["payload_sha256"]["dashboard-bridge"] == first_fp
    assert "ops-monitor-early" not in after_abort["payload_sha256"]

    calls.clear()
    mod.CronApiCallCounter.count = 0

    def fake_request_rerun(method, path, *, api_key, payload=None):  # noqa: ARG001
        calls.append(f"{method} {path}")
        if path.endswith(f"/{mod.KNOWN_JOB_IDS['dashboard-bridge']}"):
            raise AssertionError("dashboard-bridge must be skipped via last-applied hash")
        if method == "PATCH" and path == f"/jobs/{second_id}":
            return {}
        return {}

    monkeypatch.setattr(mod, "_cronjob_request", fake_request_rerun)
    rc2 = mod.main(
        [
            "--job",
            "dashboard-bridge",
            "--job",
            "ops-monitor-early",
            "--job",
            "overnight-auto-review",
        ]
    )
    assert rc2 == 0
    assert not any(
        "dashboard-bridge" in c or c.endswith(str(mod.KNOWN_JOB_IDS["dashboard-bridge"]))
        for c in calls
    )
    assert f"PATCH /jobs/{second_id}" in calls


def test_main_writes_last_applied_state_after_successful_patch(monkeypatch, tmp_path):
    mod = _load_import_cron_jobs_module("import_cron_jobs_state_write_test")
    state_path = tmp_path / "cron_job_import_state.json"
    state_path.write_text(
        '{"schema_version":2,"pat_fingerprint_mode":"placeholder","payload_sha256":{}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_IMPORT_STATE_JSON", state_path)
    monkeypatch.setenv("CRONJOB_API_KEY", "cron-key")
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_test")

    def fake_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        assert method == "PATCH"
        return {}

    monkeypatch.setattr(mod, "_cronjob_request", fake_request)
    monkeypatch.setattr(mod, "_list_jobs", lambda api_key: [])  # noqa: ARG001

    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["dashboard-bridge"]
    expected = mod._committed_fingerprint_placeholder(spec)
    rc = mod.main(["--job", "dashboard-bridge"])
    assert rc == 0
    data = json.loads(state_path.read_text(encoding="utf-8"))
    assert data["payload_sha256"]["dashboard-bridge"] == expected


def test_remote_job_matches_get_jobs_schedule_shape_scalar_expires_at():
    mod = _load_import_cron_jobs_module("import_cron_jobs_remote_schedule_test")
    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["ingest-loop-morning"]
    built = mod._build_job_payload(spec, "github_pat_test")
    dispatch_body = json.loads(built["job"]["extendedData"]["body"])
    built_sched = built["job"]["schedule"]
    # Shape from cron-job.org GET /jobs (list): scalar expiresAt, no extendedData.
    remote = {
        "title": spec.title,
        "jobId": 9990001,
        "url": built["job"]["url"],
        "enabled": built["job"]["enabled"],
        "requestMethod": built["job"]["requestMethod"],
        "schedule": {
            "timezone": built_sched["timezone"],
            "expiresAt": 0,
            "hours": built_sched["hours"],
            "minutes": built_sched["minutes"],
            "mdays": [-1],
            "months": [-1],
            "wdays": built_sched["wdays"],
        },
    }
    assert (
        mod._remote_job_matches_built_payload(remote, built=built, dispatch_body=dispatch_body)
        is False
    )


def test_import_job_does_not_crash_on_get_jobs_list_entry(monkeypatch):
    mod = _load_import_cron_jobs_module("import_cron_jobs_get_list_entry_test")
    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["ingest-loop-morning"]
    built = mod._build_job_payload(spec, "github_pat_test")
    built_sched = built["job"]["schedule"]
    remote = {
        "title": spec.title,
        "jobId": 9990001,
        "url": built["job"]["url"],
        "enabled": built["job"]["enabled"],
        "requestMethod": built["job"]["requestMethod"],
        "schedule": {
            "timezone": "UTC",
            "expiresAt": 0,
            "hours": built_sched["hours"],
            "minutes": built_sched["minutes"],
            "mdays": [-1],
            "months": [-1],
            "wdays": built_sched["wdays"],
        },
    }
    fp = mod._committed_fingerprint_placeholder(spec)

    def boom_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        raise AssertionError(f"unexpected API call {method} {path}")

    monkeypatch.setattr(mod, "_cronjob_request", boom_request)
    result = mod.import_job(
        spec,
        api_key="k",
        gh_pat="github_pat_test",
        existing_by_title={spec.title: remote},
        committed_hashes={spec.key: fp},
    )
    assert result["action"] == "skipped"
    assert result["jobId"] == 9990001


def test_import_skips_patch_when_committed_fingerprint_matches(monkeypatch):
    mod = _load_import_cron_jobs_module("import_cron_jobs_skip_fp_test")
    specs = {s.key: s for s in mod._job_specs()}
    spec = specs["dashboard-bridge"]
    fp = mod._committed_fingerprint_placeholder(spec)
    monkeypatch.setattr(mod, "_load_committed_payload_hashes", lambda: {spec.key: fp})

    def boom_request(method, path, *, api_key, payload=None):  # noqa: ARG001
        raise AssertionError(f"unexpected API call {method} {path}")

    monkeypatch.setattr(mod, "_cronjob_request", boom_request)
    existing = mod._seed_known_jobs([spec])
    result = mod.import_job(
        spec,
        api_key="k",
        gh_pat="github_pat_test",
        existing_by_title=existing,
    )
    assert result["action"] == "skipped"
    assert mod.CronApiCallCounter.count == 0


def test_import_ingest_crons_workflow_has_no_push_legacy_flag():
    wf = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    push_section = wf.split("workflow_dispatch:")[0]
    assert "--disable-legacy-ingest" not in push_section
    assert "disable_legacy_ingest" in wf


def test_import_cron_jobs_dry_run_weekday_paper_catchup():
    script = Path("scripts/import_cron_jobs.py")
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--job",
            "orchestrator-weekday-paper-catchup",
            "--dry-run",
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    payload = rows[0]["payload"]["job"]
    assert payload["title"] == "FTSE orchestrator (weekday paper catch-up)"
    assert payload["schedule"]["timezone"] == "UTC"
    assert payload["schedule"]["hours"] == [11]
    assert payload["schedule"]["minutes"] == [25]
    assert payload["schedule"]["wdays"] == [1, 2, 3, 4, 5]
    assert "automation-orchestrator.yml" in payload["url"]
    body = json.loads(payload["extendedData"]["body"])
    assert body["inputs"]["suite"] == "weekday_paper"
    assert body["inputs"]["force"] == "false"
