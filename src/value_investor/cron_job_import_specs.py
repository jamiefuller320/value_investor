"""Cron-job.org import job specs (titles and keys for harvest + import script)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from value_investor.paper_auto_scheduling import (
    WEEKDAY_PAPER_CATCHUP_UTC_HOUR,
    WEEKDAY_PAPER_CATCHUP_UTC_MINUTE,
    WEEKDAY_PAPER_UTC_HOUR,
    WEEKDAY_PAPER_UTC_MINUTE,
)
from value_investor.workflow_dispatch_coalesce import (
    COALESCE_PROXY_WORKFLOW,
    SERIAL_COALESCE_WORKFLOWS,
)

REPO = os.environ.get("REPO", "jamiefuller320/value_investor")
REF = os.environ.get("REF", "main")


@dataclass(frozen=True)
class CronJobSpec:
    key: str
    title: str
    workflow: str
    body: dict[str, Any]
    hours: list[int]
    minutes: list[int]
    wdays: list[int]
    mdays: list[int] = (-1,)
    months: list[int] = (-1,)

    @property
    def url(self) -> str:
        dispatch_file = (
            COALESCE_PROXY_WORKFLOW if self.workflow in SERIAL_COALESCE_WORKFLOWS else self.workflow
        )
        return f"https://api.github.com/repos/{REPO}/actions/workflows/{dispatch_file}/dispatches"

    @property
    def dispatch_body(self) -> dict[str, Any]:
        if self.workflow not in SERIAL_COALESCE_WORKFLOWS:
            return dict(self.body)
        inner = dict(self.body.get("inputs") or {})
        return {
            "ref": REF,
            "inputs": {
                "target_workflow": self.workflow,
                "inputs_json": json.dumps(inner),
                "source": f"cron-job.org:{self.key}",
            },
        }


# Learning-phase FTSE live deepen: full buy-tier slot + higher body budget.
# Revisit when GHA minutes become scarce (see deferred-ideas / ingest docs).
_INGEST_LOOP_INPUTS = {
    "inputs": {
        "max_targets": "62",
        "max_bodies": "40",
        "max_runtime_seconds": "3600",
    }
}
# Saturday night pre-Sunday deepen: same deepen volume, but drain capped at 6 so
# chains finish before Sunday quiet bundle (~06:20 UTC).
_INGEST_LOOP_SATURDAY_INPUTS = {
    "inputs": {
        "max_targets": "62",
        "max_bodies": "40",
        "max_runtime_seconds": "3600",
        "max_drain_generations": "6",
    }
}
_LEGACY_INGEST_TITLES_TO_DISABLE = (
    "FTSE ingest loop (Mon/Wed/Fri morning)",
    "FTSE ingest loop (Mon/Wed/Fri afternoon)",
    "FTSE ingest loop (Mon/Wed/Fri)",
    # Superseded by Mon–Sat peak + daily off-peak library ingest titles (Aug 2026).
    "Euro ingest loop (weekday morning)",
    "Euro ingest loop (weekday afternoon)",
    "Euro ingest loop (weekday mid-afternoon)",
    "Euro ingest loop (weekday evening)",
    "Library ingest maintenance (parity markets)",
    "Library ingest maintenance (parity markets afternoon)",
    "Library ingest sprint (parallel morning)",
    "Library ingest sprint (parallel afternoon)",
    "Library ingest sprint (parallel mid-afternoon)",
    "Library ingest sprint (parallel evening)",
)

# cron-job.org: 0=Sun … 6=Sat; -1 = every day.
# Peak slots skip Sunday morning (quiet bundle: orchestrator ~06:20, catch-ups through ~12:30).
_LIBRARY_INGEST_PEAK_WDAYS = [1, 2, 3, 4, 5, 6]
_LIBRARY_INGEST_OFFPEAK_WDAYS = [-1]
_EURO_INGEST_LOOP_INPUTS = {
    "inputs": {
        "market": "euro_depth",
        "max_targets": "24",
        "max_runtime_seconds": "5400",
    }
}
_LIBRARY_SPRINT_INPUTS = {
    "inputs": {
        "max_targets": "24",
        "max_runtime_seconds": "4200",
    }
}
_LIBRARY_MAINTENANCE_INPUTS = {
    "inputs": {
        "max_targets": "62",
        "max_bodies": "40",
        "max_runtime_seconds": "7200",
    }
}


def _near_close_specs() -> list[CronJobSpec]:
    """One cron-job.org job per send minute, covering every near-close slot."""
    from value_investor.strategy_book_demo_mirror import NEAR_CLOSE_SLOTS_UTC

    by_minute: dict[int, list[int]] = {}
    for hour, minute in NEAR_CLOSE_SLOTS_UTC:
        by_minute.setdefault(minute, []).append(hour)
    return [
        CronJobSpec(
            key=f"strategy-book-demo-near-close-{minute:02d}",
            title=f"FTSE strategy book demo near-close (weekday :{minute:02d} slots)",
            workflow="strategy-book-demo-near-close.yml",
            body={"ref": REF},
            hours=sorted(hours),
            minutes=[minute],
            wdays=[1, 2, 3, 4, 5],
        )
        for minute, hours in sorted(by_minute.items())
    ]


def job_specs() -> list[CronJobSpec]:
    from value_investor.epoch0_weekday_cron import EPOCH0_WEEKDAY_SLOTS, EPOCH0_WEEKDAY_WORKFLOW

    epoch0_specs = [
        CronJobSpec(
            key=key,
            title=str(spec["title"]),
            workflow=EPOCH0_WEEKDAY_WORKFLOW,
            body={"ref": REF, "inputs": {"force": "false"}},
            hours=list(spec["hours"]),
            minutes=list(spec["minutes"]),
            wdays=list(spec["wdays"]),
        )
        for key, spec in EPOCH0_WEEKDAY_SLOTS.items()
    ]
    return [
        CronJobSpec(
            key="orchestrator-sunday",
            title="FTSE orchestrator (Sunday)",
            workflow="automation-orchestrator.yml",
            body={"ref": REF, "inputs": {"suite": "sunday", "force": "false"}},
            hours=[6],
            minutes=[20],
            wdays=[0],
        ),
        CronJobSpec(
            key="orchestrator-weekday-paper",
            title="FTSE orchestrator (weekday paper)",
            workflow="automation-orchestrator.yml",
            body={"ref": REF, "inputs": {"suite": "weekday_paper", "force": "false"}},
            hours=[WEEKDAY_PAPER_UTC_HOUR],
            minutes=[WEEKDAY_PAPER_UTC_MINUTE],
            wdays=[1, 2, 3, 4, 5],
        ),
        # GMT mornings: 08:25 UTC is before London 09:15 settle. This slot is the
        # post-settle pass. The orchestrator skips it once after_settle is committed.
        CronJobSpec(
            key="orchestrator-weekday-paper-catchup",
            title="FTSE orchestrator (weekday paper catch-up)",
            workflow="automation-orchestrator.yml",
            body={"ref": REF, "inputs": {"suite": "weekday_paper", "force": "false"}},
            hours=[WEEKDAY_PAPER_CATCHUP_UTC_HOUR],
            minutes=[WEEKDAY_PAPER_CATCHUP_UTC_MINUTE],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="ingest-loop-morning",
            title="FTSE ingest loop (weekday morning)",
            workflow="ingest-loop.yml",
            body={"ref": REF, **_INGEST_LOOP_INPUTS},
            hours=[7],
            minutes=[5],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="ingest-loop-afternoon",
            title="FTSE ingest loop (weekday afternoon)",
            workflow="ingest-loop.yml",
            body={"ref": REF, **_INGEST_LOOP_INPUTS},
            hours=[10],
            minutes=[5],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="ingest-loop-saturday-evening",
            title="FTSE ingest loop (Saturday pre-Sunday deepen)",
            workflow="ingest-loop.yml",
            body={"ref": REF, **_INGEST_LOOP_SATURDAY_INPUTS},
            hours=[20],
            minutes=[5],
            wdays=[6],
        ),
        CronJobSpec(
            key="ingest-loop-saturday-late",
            title="FTSE ingest loop (Saturday pre-Sunday catch-up)",
            workflow="ingest-loop.yml",
            body={"ref": REF, **_INGEST_LOOP_SATURDAY_INPUTS},
            hours=[23],
            minutes=[5],
            wdays=[6],
        ),
        CronJobSpec(
            key="t212-catalogue-refresh",
            title="Trading 212 catalogue refresh (Monday)",
            workflow="t212-catalogue-refresh.yml",
            body={"ref": REF},
            hours=[5],
            minutes=[0],
            wdays=[1],
        ),
        CronJobSpec(
            key="analysis-review",
            title="FTSE analysis review (Sunday)",
            workflow="analysis-review.yml",
            body={"ref": REF},
            hours=[10],
            minutes=[35],
            wdays=[0],
        ),
        CronJobSpec(
            key="paper-learning-review",
            title="FTSE paper learning review (Sunday)",
            workflow="paper-learning-review.yml",
            body={"ref": REF},
            hours=[10],
            minutes=[45],
            wdays=[0],
        ),
        CronJobSpec(
            key="learning-director-review",
            title="FTSE learning director review (Sunday)",
            workflow="learning-director-review.yml",
            body={"ref": REF},
            hours=[10],
            minutes=[55],
            wdays=[0],
        ),
        CronJobSpec(
            key="ops-monitor-early",
            title="FTSE ops monitor early hub (daily)",
            workflow="ops-monitor.yml",
            body={"ref": REF},
            hours=[2],
            minutes=[30],
            wdays=[-1],
        ),
        CronJobSpec(
            key="overnight-auto-review",
            title="FTSE overnight auto-review (daily)",
            workflow="overnight-auto-review.yml",
            body={"ref": REF},
            hours=[2],
            minutes=[45],
            wdays=[-1],
        ),
        CronJobSpec(
            key="ops-monitor",
            title="FTSE ops monitor (daily)",
            workflow="ops-monitor.yml",
            body={"ref": REF},
            hours=[7],
            minutes=[45],
            wdays=[-1],
        ),
        CronJobSpec(
            key="ops-monitor-catchup",
            title="FTSE ops monitor catch-up (daily)",
            workflow="ops-monitor.yml",
            body={"ref": REF},
            hours=[13],
            minutes=[15],
            wdays=[-1],
        ),
        CronJobSpec(
            key="strategy-book-forward-europe",
            title="FTSE strategy book forward (weekday Europe close)",
            workflow="strategy-book-forward.yml",
            body={"ref": REF},
            hours=[17],
            minutes=[45],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="strategy-book-forward",
            title="FTSE strategy book forward (weekday US close)",
            workflow="strategy-book-forward.yml",
            body={"ref": REF},
            hours=[21],
            minutes=[30],
            wdays=[1, 2, 3, 4, 5],
        ),
        *_near_close_specs(),
        CronJobSpec(
            key="memo-model-comparison",
            title="Memo model comparison (weekday)",
            workflow="memo-model-comparison.yml",
            body={"ref": REF, "inputs": {"action": "generate"}},
            hours=[10],
            minutes=[40],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="project-traffic-midday",
            title="FTSE project traffic (weekday midday)",
            workflow="project-traffic.yml",
            body={"ref": REF},
            hours=[12],
            minutes=[30],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="project-traffic-eod",
            title="FTSE project traffic (weekday EOD)",
            workflow="project-traffic.yml",
            body={"ref": REF},
            hours=[17],
            minutes=[30],
            wdays=[1, 2, 3, 4, 5],
        ),
        CronJobSpec(
            key="gha-secret-hygiene",
            title="GHA secret hygiene (daily)",
            workflow="gha-secret-hygiene.yml",
            body={"ref": REF, "inputs": {"force": "false", "lookback_hours": "36"}},
            hours=[6],
            minutes=[20],
            wdays=[-1],
        ),
        CronJobSpec(
            key="ci-main-nightly",
            title="FTSE CI main nightly (daily)",
            workflow="ci-main-nightly.yml",
            body={"ref": REF},
            hours=[7],
            minutes=[30],
            wdays=[-1],
        ),
        CronJobSpec(
            key="ci-data-invariants",
            title="FTSE CI committed data invariants (daily)",
            workflow="ci-data-invariants.yml",
            body={"ref": REF},
            hours=[6],
            minutes=[15],
            wdays=[-1],
        ),
        CronJobSpec(
            key="data-backup",
            title="FTSE data backup (Sunday)",
            workflow="data-backup.yml",
            body={"ref": REF},
            hours=[12],
            minutes=[30],
            wdays=[0],
        ),
        CronJobSpec(
            key="library-cold-dual-write",
            title="FTSE library cold dual-write (daily)",
            workflow="library-cold-dual-write.yml",
            body={"ref": REF},
            hours=[4],
            minutes=[45],
            wdays=[-1],
        ),
        CronJobSpec(
            key="library-cold-dual-write-catchup",
            title="FTSE library cold dual-write catch-up (3h while incomplete)",
            workflow="library-cold-dual-write.yml",
            body={
                "ref": REF,
                "inputs": {"catchup_only_if_incomplete": "true"},
            },
            hours=[0, 3, 6, 9, 12, 15, 18, 21],
            minutes=[0],
            wdays=[-1],
        ),
        CronJobSpec(
            key="engineering-queue",
            title="FTSE engineering queue (hourly weekdays)",
            workflow="engineering-queue.yml",
            body={"ref": REF},
            hours=list(range(24)),
            minutes=[15],
            wdays=[1, 2, 3, 4, 5],
        ),
        # Cold-store archive: GitHub schedule drifted 3-9h past the 05:00 quiet-window
        # close, so nothing was written; external cron is primary (L515).
        CronJobSpec(
            key="universe-filing-archive-pack",
            title="Universe filing archive pack (nightly quiet slot)",
            workflow="universe-filing-archive-pack.yml",
            body={"ref": REF},
            hours=[22],
            minutes=[0],
            wdays=[-1],
        ),
        # Dashboard bridge: GitHub */10 schedule drifts 2–5h; external cron is primary.
        # All days — Sunday human-task / lifecycle acks must not sit pending until Monday.
        CronJobSpec(
            key="dashboard-bridge",
            title="FTSE dashboard bridge (every 10m)",
            workflow="dashboard-bridge.yml",
            body={"ref": REF},
            hours=list(range(24)),
            minutes=[0, 10, 20, 30, 40, 50],
            wdays=[-1],
        ),
        CronJobSpec(
            key="euro-ingest-loop-morning",
            title="Euro ingest loop (Mon-Sat morning)",
            workflow="euro-ingest-loop.yml",
            body={"ref": REF, **_EURO_INGEST_LOOP_INPUTS},
            hours=[7],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="euro-ingest-loop-afternoon",
            title="Euro ingest loop (Mon-Sat afternoon)",
            workflow="euro-ingest-loop.yml",
            body={"ref": REF, **_EURO_INGEST_LOOP_INPUTS},
            hours=[10],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="euro-ingest-loop-midafternoon",
            title="Euro ingest loop (daily mid-afternoon)",
            workflow="euro-ingest-loop.yml",
            body={"ref": REF, **_EURO_INGEST_LOOP_INPUTS},
            hours=[13],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="euro-ingest-loop-evening",
            title="Euro ingest loop (daily evening)",
            workflow="euro-ingest-loop.yml",
            body={"ref": REF, **_EURO_INGEST_LOOP_INPUTS},
            hours=[16],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="orchestrator-ladder-weekday",
            title="FTSE orchestrator (weekday ladder)",
            workflow="automation-orchestrator.yml",
            body={"ref": REF, "inputs": {"suite": "ladder_only", "force": "false"}},
            hours=[6],
            minutes=[50],
            wdays=[1, 2, 3, 4, 5],
        ),
        *epoch0_specs,
        CronJobSpec(
            key="library-ingest-maintenance",
            title="Library ingest maintenance (Mon-Sat morning)",
            workflow="library-ingest-maintenance.yml",
            body={"ref": REF, **_LIBRARY_MAINTENANCE_INPUTS},
            hours=[7],
            minutes=[30],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-maintenance-afternoon",
            title="Library ingest maintenance (Mon-Sat afternoon)",
            workflow="library-ingest-maintenance.yml",
            body={"ref": REF, **_LIBRARY_MAINTENANCE_INPUTS},
            hours=[10],
            minutes=[30],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-maintenance-midafternoon",
            title="Library ingest maintenance (daily mid-afternoon)",
            workflow="library-ingest-maintenance.yml",
            body={"ref": REF, **_LIBRARY_MAINTENANCE_INPUTS},
            hours=[13],
            minutes=[30],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-maintenance-evening",
            title="Library ingest maintenance (daily evening)",
            workflow="library-ingest-maintenance.yml",
            body={"ref": REF, **_LIBRARY_MAINTENANCE_INPUTS},
            hours=[16],
            minutes=[30],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-morning",
            title="Library ingest sprint (Mon-Sat morning)",
            workflow="library-ingest-sprint.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[7],
            minutes=[45],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-afternoon",
            title="Library ingest sprint (Mon-Sat afternoon)",
            workflow="library-ingest-sprint.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[10],
            minutes=[45],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-midafternoon",
            title="Library ingest sprint (daily mid-afternoon)",
            workflow="library-ingest-sprint.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[13],
            minutes=[45],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-evening",
            title="Library ingest sprint (daily evening)",
            workflow="library-ingest-sprint.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[16],
            minutes=[45],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-2-morning",
            title="Library ingest sprint 2 (Mon-Sat morning)",
            workflow="library-ingest-sprint-2.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[8],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-2-afternoon",
            title="Library ingest sprint 2 (Mon-Sat afternoon)",
            workflow="library-ingest-sprint-2.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[11],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_PEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-2-midafternoon",
            title="Library ingest sprint 2 (daily mid-afternoon)",
            workflow="library-ingest-sprint-2.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[14],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
        CronJobSpec(
            key="library-ingest-sprint-2-evening",
            title="Library ingest sprint 2 (daily evening)",
            workflow="library-ingest-sprint-2.yml",
            body={"ref": REF, **_LIBRARY_SPRINT_INPUTS},
            hours=[17],
            minutes=[15],
            wdays=list(_LIBRARY_INGEST_OFFPEAK_WDAYS),
        ),
    ]


@lru_cache
def cron_import_title_to_key() -> dict[str, str]:
    """Map cron-job.org job title → import spec key."""
    return {str(s.title): str(s.key) for s in job_specs()}


__all__ = [
    "CronJobSpec",
    "REF",
    "REPO",
    "cron_import_title_to_key",
    "job_specs",
]
