"""Shared pytest fixtures, plus a guard against tests writing committed docs/ data."""

from __future__ import annotations

import inspect
import os
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from pinned_time import weekday_noon_utc

REPO_ROOT = Path(__file__).resolve().parent.parent
_DOCS_STATUS_KEY = pytest.StashKey[set[str] | None]()

# Name tokens for tests in test_research_filings.py that hit live IR/SEC/ASX
# endpoints. Eng preflight and PR/push CI (ci.yml) exclude ``live_network`` so
# the suite does not burn budget / hang a shard on CDN stalls. Nightly also
# excludes them; daily ops-monitor probes allowlist reachability instead.
_LIVE_NETWORK_NAME_TOKENS = (
    "live_fetch",
    "has_fetchable_ir",
    "annual_live",
    "interim_live",
    "live_sec",
    "trading_update_live",
    "h1_live",
    "_live_",  # e.g. f6k_live / leftover live helpers not covered above
    "sec_edgar_body_accepts_issuer_alias",
    "resolve_asx_publisher_document_url_fmg_marketindex_iwb_inline",
    "results_pdf_fetches",
)

_LIVE_FETCH_CALL_TOKENS = (
    "fetch_filing_body(",
    "_live_fetch_filing_body(",
    "_first_fetchable_allowlist_body(",
)


def _research_filings_unpatched_live_fetch(item: pytest.Item) -> bool:
    """True when the test body calls a live fetch helper without patching it."""
    obj = getattr(item, "obj", None)
    if obj is None:
        return False
    try:
        src = inspect.getsource(obj)
    except (OSError, TypeError):
        return False
    if not any(token in src for token in _LIVE_FETCH_CALL_TOKENS):
        return False
    # Decorator / in-body patch of fetch_filing_body → not a live CI fetch.
    header, _, body = src.partition("\ndef ")
    if "fetch_filing_body" in header and ("@patch" in header or "patch(" in header):
        return False
    if "monkeypatch" in src and "fetch_filing_body" in src:
        if any(
            needle in src
            for needle in (
                "filings.fetch_filing_body",
                "setattr(fetch_filing_body",
                'setattr("fetch_filing_body"',
                "setattr('fetch_filing_body'",
            )
        ):
            return False
        # Common pattern: monkeypatch.setattr("value_investor.research.filings.fetch_filing_body", ...)
        if "monkeypatch.setattr" in src and "fetch_filing_body" in src:
            return False
    if "patch(" in body and "fetch_filing_body" in body:
        return False
    return True


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "live_network: hits live IR/SEC/ASX endpoints (skipped in eng preflight + PR/push CI; nightly keeps them)",
    )
    config.addinivalue_line(
        "markers",
        "committed_data: reads committed docs/data invariants (daily ci-data-invariants on main)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    mark = pytest.mark.live_network
    for item in items:
        if "test_research_filings.py" not in item.nodeid:
            continue
        name = item.name
        if any(token in name for token in _LIVE_NETWORK_NAME_TOKENS):
            item.add_marker(mark)
            continue
        if _research_filings_unpatched_live_fetch(item):
            item.add_marker(mark)


def _docs_status() -> set[str] | None:
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all", "--", "docs"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {line for line in out.splitlines() if line.strip()}


def _guard_active(config: pytest.Config) -> bool:
    return not hasattr(config, "workerinput") and not os.environ.get("FTSE_SKIP_DOCS_WRITE_GUARD")


def pytest_sessionstart(session: pytest.Session) -> None:
    if _guard_active(session.config):
        session.stash[_DOCS_STATUS_KEY] = _docs_status()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _guard_active(session.config):
        return
    before = session.stash.get(_DOCS_STATUS_KEY, None)
    after = _docs_status()
    if before is None or after is None:
        return
    new = sorted(after - before)
    if not new:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    lines = [
        "Tests wrote to committed docs/ paths (run them from tmp_path, e.g. the "
        "isolated_cwd fixture, or pass explicit paths):",
        *(f"  {row}" for row in new),
    ]
    if reporter is not None:
        reporter.write_sep("=", "docs/ write guard", red=True)
        for line in lines:
            reporter.write_line(line)
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


_REPO_DOCS = (REPO_ROOT / "docs").resolve()


def _is_repo_docs_path(path: Path | str) -> bool:
    return Path(path).resolve().is_relative_to(_REPO_DOCS)


@pytest.fixture(autouse=True)
def _isolated_ingest_backlog_path(monkeypatch, tmp_path: Path) -> None:
    """Route default ingest backlog I/O off committed ``docs/data/ingest_backlog.json``.

    ``run_ingest_improvement_pass`` binds ``DEFAULT_BACKLOG_PATH`` at def time, so
    monkeypatching the module constant does not change the default kwarg; inject
    ``backlog_path`` via a thin wrapper instead.
    """
    backlog = tmp_path / "ingest_backlog.json"
    import value_investor.research.ingest_improvement as ingest_improvement

    original_pass = ingest_improvement.run_ingest_improvement_pass

    def _pass_with_isolated_backlog(*args, **kwargs):
        kwargs.setdefault("backlog_path", backlog)
        return original_pass(*args, **kwargs)

    monkeypatch.setattr(
        ingest_improvement, "run_ingest_improvement_pass", _pass_with_isolated_backlog
    )
    import sys

    for _name, module in list(sys.modules.items()):
        if getattr(module, "run_ingest_improvement_pass", None) is original_pass:
            monkeypatch.setattr(module, "run_ingest_improvement_pass", _pass_with_isolated_backlog)


@pytest.fixture(autouse=True)
def _forbid_library_screen_into_repo_docs(monkeypatch, request):
    """Fail the offending test when a real library screen targets committed docs/.

    Callers bind ``run_library_screen`` at import time, so every loaded module
    holding the original is patched; tests that mock it themselves still win.
    """
    import sys

    from value_investor import library_screen

    original = library_screen.run_library_screen

    def guarded(root, market_id, *args, **kwargs):
        if _is_repo_docs_path(root):
            raise AssertionError(
                f"{request.node.nodeid} ran run_library_screen({market_id!r}) against "
                f"committed {root}; pass a tmp_path library root"
            )
        return original(root, market_id, *args, **kwargs)

    for name, module in list(sys.modules.items()):
        owned = (
            name == "value_investor"
            or name.startswith("value_investor.")
            or name.rpartition(".")[2].startswith("test_")
        )
        if owned and getattr(module, "run_library_screen", None) is original:
            monkeypatch.setattr(module, "run_library_screen", guarded)


COMMITTED_SOURCE_HOST_HEALTH = REPO_ROOT / "docs" / "data" / "source_host_health.json"


@pytest.fixture(autouse=True)
def _isolated_source_host_health(request, monkeypatch, tmp_path_factory):
    """Point the source-host registry at a per-test file; live tests skip blocked hosts.

    Fetch paths record HTTP 401/403/451 there, so mocked refusals never touch the
    committed registry. A ``live_network`` test that reaches ``fetch_filing_body``
    for a host the committed registry lists as blocked is skipped with that entry
    as the reason: the block stays visible in ops-monitor, nightly stays green.
    """
    from value_investor.research import filings, source_host_health

    registry = tmp_path_factory.mktemp("source_host_health") / "source_host_health.json"
    monkeypatch.setenv(source_host_health.ENV_PATH, str(registry))
    if request.node.get_closest_marker("live_network") is None:
        return

    original = filings.fetch_filing_body

    def guarded(url, *args, **kwargs):
        effective = filings._resolve_ir_allowlist_fetch_url(str(url or ""))
        reason = source_host_health.skip_reason(effective, path=COMMITTED_SOURCE_HOST_HEALTH)
        if reason:
            pytest.skip(f"source host blocked: {reason}")
        return original(url, *args, **kwargs)

    monkeypatch.setattr(filings, "fetch_filing_body", guarded)
    module = getattr(request, "module", None)
    if module is not None and getattr(module, "fetch_filing_body", None) is original:
        monkeypatch.setattr(module, "fetch_filing_body", guarded)


@pytest.fixture(autouse=True)
def _isolate_gap_fill_and_publish_hook_globals():
    """Reset gap-fill prepare wrappers and publish settrace so shard order is irrelevant."""
    from gap_fill_hook_isolation import reset_test_hook_globals

    reset_test_hook_globals()
    yield
    reset_test_hook_globals()


@pytest.fixture(autouse=True)
def _guard_live_fetch_hunter_urls_without_live_network(request, monkeypatch):
    """Block ops-monitor-style IR probe fetches unless ``live_network`` or a mock."""
    if request.node.get_closest_marker("live_network") is not None:
        return

    from value_investor.source_allowlist_reachability import LiveFetchBlockedError

    def _blocked(*_args, **_kwargs):
        raise LiveFetchBlockedError(
            "live_fetch_hunter_urls ran without @pytest.mark.live_network or an explicit "
            "live_fetch mock (see source_allowlist_reachability / ops_monitor tests)"
        )

    monkeypatch.setenv("FTSE_TEST_BLOCK_HUNTER_LIVE_FETCH", "1")
    monkeypatch.setattr(
        "value_investor.hunter_auto_merge.live_fetch_hunter_urls",
        _blocked,
    )


@pytest.fixture(autouse=True)
def _no_ambient_companies_house_key(request, monkeypatch):
    """Drop a real COMPANIES_HOUSE_API_KEY from the environment for offline tests.

    With a key present (agent VMs, eng preflight), UK filing paths search Companies
    House live and cache the hit into committed docs/data/companies_house_numbers.json.
    Tests that need a key set their own with ``monkeypatch.setenv``.
    """
    if request.node.get_closest_marker("live_network") is None:
        monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _block_live_cron_job_org_http(monkeypatch):
    """Fail closed if any test reaches cron-job.org without explicit urlopen patching."""
    import urllib.request

    real_urlopen = urllib.request.urlopen

    def guarded_urlopen(request, *args, **kwargs):
        url = getattr(request, "full_url", None) or getattr(request, "url", None) or str(request)
        if "api.cron-job.org" in str(url):
            raise AssertionError(
                "Live cron-job.org HTTP is blocked in tests. "
                "Patch urllib.request.urlopen or the caller's _cronjob_request / list_jobs."
            )
        return real_urlopen(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", guarded_urlopen)


@pytest.fixture(autouse=True)
def _isolated_cron_job_org_committed_state(monkeypatch, tmp_path_factory):
    """Keep cron-job.org committed state files off repo docs/ops during tests."""
    from value_investor import cron_job_org_state as cron_state

    cron_dir = tmp_path_factory.mktemp("cron_job_org")
    state_path = cron_dir / "cron_job_import_state.json"
    job_ids_path = cron_dir / "cron_job_org_job_ids.json"
    repo_job_ids = REPO_ROOT / "docs/ops/cron_job_org_job_ids.json"
    if repo_job_ids.is_file():
        job_ids_path.write_text(repo_job_ids.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        job_ids_path.write_text(
            '{"schema_version":1,"pending_keys":[],"job_ids":{}}\n',
            encoding="utf-8",
        )
    repo_state = REPO_ROOT / "docs/ops/cron_job_import_state.json"
    if repo_state.is_file():
        state_path.write_text(repo_state.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        state_path.write_text(
            '{"schema_version":3,"payload_sha256":{},"enabled_applied":{}}\n',
            encoding="utf-8",
        )
    monkeypatch.setattr(cron_state, "_STATE_PATH", state_path)
    monkeypatch.setattr(cron_state, "_JOB_IDS_PATH", job_ids_path)
    cron_state.cron_spec_title_to_key.cache_clear()
    from value_investor.cron_job_import_specs import cron_import_title_to_key

    cron_import_title_to_key.cache_clear()


@pytest.fixture(autouse=True)
def _isolated_ingest_backlog_committed_path(monkeypatch, tmp_path_factory):
    """Keep ingest backlog writes off committed docs/data/ingest_backlog.json.

    ``run_ingest_improvement_pass`` completes with ``record_ingest_backlog_after_pass``
    unlinking the default path when there is no runtime cutoff.
    """
    from value_investor import ingest_backlog
    from value_investor.research import ingest_improvement

    backlog_path = tmp_path_factory.mktemp("ingest_backlog") / "ingest_backlog.json"
    committed = ingest_backlog.DEFAULT_BACKLOG_PATH.resolve()
    real_record = ingest_backlog.record_ingest_backlog_after_pass
    real_load = ingest_backlog.load_ingest_backlog

    def guarded_record(*, path: Path = ingest_backlog.DEFAULT_BACKLOG_PATH, **kwargs):
        effective = backlog_path if Path(path).resolve() == committed else path
        return real_record(path=effective, **kwargs)

    def guarded_load(path: Path = ingest_backlog.DEFAULT_BACKLOG_PATH):
        effective = backlog_path if Path(path).resolve() == committed else path
        return real_load(effective)

    monkeypatch.setattr(ingest_backlog, "record_ingest_backlog_after_pass", guarded_record)
    monkeypatch.setattr(ingest_backlog, "load_ingest_backlog", guarded_load)
    monkeypatch.setattr(ingest_improvement, "record_ingest_backlog_after_pass", guarded_record)
    monkeypatch.setattr(ingest_improvement, "load_ingest_backlog", guarded_load)


@pytest.fixture
def pinned_weekday_noon_utc() -> datetime:
    return weekday_noon_utc()


@pytest.fixture
def isolated_cwd(tmp_path, monkeypatch):
    """Run from tmp_path so code using repo-relative docs/data defaults writes there."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def board_not_written(monkeypatch):
    """Dashboard bundle builds write the human-tasks board to docs/data; build it only."""
    from value_investor import human_task_cards

    monkeypatch.setattr(
        human_task_cards,
        "write_human_tasks_board",
        lambda *, data_dir=None, checklist_path=None: human_task_cards.build_human_tasks_board(
            data_dir=data_dir, checklist_path=checklist_path
        ),
    )


def _iter_stale_publish_dashboard_functions():
    """Yield publish_dashboard callables imported before a publish module reload."""
    import sys
    import types

    seen: set[int] = set()
    for mod in sys.modules.values():
        if not isinstance(mod, types.ModuleType):
            continue
        for attr in vars(mod).values():
            if not isinstance(attr, types.FunctionType):
                continue
            if attr.__name__ != "publish_dashboard" or attr.__module__ != "value_investor.publish":
                continue
            key = id(attr)
            if key in seen:
                continue
            seen.add(key)
            yield attr


@pytest.fixture
def stub_price_charts(monkeypatch):
    """publish_dashboard must not hit Yahoo for synthetic AAA.L / BBB.L (hangs CI).

    ``test_publish_cli_import_succeeds_after_circular_import`` reloads
    ``value_investor.publish``; test modules that did ``from publish import
    publish_dashboard`` keep the pre-reload function object whose globals still
    reference the real ``ensure_price_charts``.
    """

    def noop_charts(**kwargs):
        return []

    def noop_copy(**kwargs):
        return None

    monkeypatch.setattr("value_investor.price_charts.ensure_price_charts", noop_charts)
    import value_investor.publish as publish_mod

    monkeypatch.setattr(publish_mod, "ensure_price_charts", noop_charts)
    monkeypatch.setattr(publish_mod, "copy_charts_to_dashboard", noop_copy)
    for func in _iter_stale_publish_dashboard_functions():
        monkeypatch.setitem(func.__globals__, "ensure_price_charts", noop_charts)
        monkeypatch.setitem(func.__globals__, "copy_charts_to_dashboard", noop_copy)
