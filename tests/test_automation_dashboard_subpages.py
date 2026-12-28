"""Automation tab Daily hub sub-pages + illumination + Accept/Discuss contracts."""

from __future__ import annotations

from pathlib import Path

APP_JS = Path("docs/app.js")
STYLES = Path("docs/styles.css")
OPS_MONITOR = Path("docs/ops/ops-monitor.md")
BRIDGE = Path("docs/ops/dashboard-bridge.md")


def test_automation_subnav_and_hash_routes() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderAutomationSubnav(" in text
    assert "function normalizeAutomationSection(" in text
    assert "function syncAutomationHash(" in text
    assert "function jumpToAutomationSection(" in text
    assert 'data-automation-section="' in text
    assert 'aria-label="Automation sections"' in text
    assert "automation-subnav" in text
    assert (
        'AUTOMATION_SECTION_IDS = ["daily", "tracks", "human", "queue", "ops", "archive", "settings"]'
        in text
    )
    assert 'history.replaceState(null, "", "#automation")' in text
    assert "`#automation/${section}`" in text or "#automation/" in text
    # Hash parser branch for automation
    parse_fn = text.split("function parseDashboardHash()", 1)[1].split(
        "\nfunction syncLifecycleHash", 1
    )[0]
    assert 'tab === "automation"' in parse_fn
    assert "normalizeAutomationSection" in parse_fn


def test_render_automation_uses_section_panes() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    fn = text.split("function renderAutomation(data)", 1)[1].split("\nlet lifecycleMarketId", 1)[0]
    assert "renderAutomationSubnav(" in fn
    assert "renderDailyHubPanel(" in fn
    assert 'data-automation-pane="daily"' in fn
    assert 'data-automation-pane="tracks"' in fn
    assert 'data-automation-pane="human"' in fn
    assert 'data-automation-pane="queue"' in fn
    assert 'data-automation-pane="ops"' in fn
    assert 'data-automation-pane="settings"' in fn
    assert "renderUiReconcileTable(" in fn
    assert "renderColdStoreArchiveStatusPanel(" in fn
    assert "cold-store-archive-status" in text
    assert "function renderColdStoreArchivePage(" in text
    assert 'data-automation-pane="archive"' in text
    assert 'id="cold-store-archive-page"' in text
    assert "#automation/archive" in text or 'data-automation-section="archive"' in text
    assert '["universe_filing_archive_status", "data/universe_filing_archive_status.json"]' in text
    css = STYLES.read_text(encoding="utf-8")
    assert ".cold-store-archive-status" in css
    assert ".cold-store-archive-grid" in css
    assert ".cold-store-archive-page" in css
    assert ".cold-store-archive-list" in css


def test_daily_hub_accept_discuss_ux() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderDailyRecommendationBlock(" in text
    assert "function acceptDailyRecommendation(" in text
    assert "function discussDailyRecommendation(" in text
    assert "function dailyDiscussPastePhrase(" in text
    assert "function showDailyDiscussPastePhrase(" in text
    assert "function copyTextToClipboard(" in text
    assert 'data-daily-accept="' in text
    assert 'data-daily-discuss="' in text
    assert "discuss daily recommendation" in text
    assert "daily-discuss-paste-phrase" in text
    assert "Copy paste phrase" in text
    assert "Paste into Project chat" in text
    # Canonical short phrase (backticks around rec id).
    assert "discuss daily recommendation \\`" in text or "discuss daily recommendation `" in text
    assert "daily_discuss_inbox.json" in text or "daily-discuss" in text
    assert 'queueDailyBridgeAction("daily-discuss"' in text or '"daily-discuss"' in text
    assert "daily-focus-ack" in text
    assert "human-task-ack" in text
    css = STYLES.read_text(encoding="utf-8")
    assert ".daily-discuss-paste" in css
    assert ".daily-discuss-paste-phrase" in css


def test_daily_hub_accept_discuss_optimistic_disable() -> None:
    """Accept/Discuss must lock buttons before any bridge await; Accept persists via overlay."""
    text = APP_JS.read_text(encoding="utf-8")
    assert "const pendingDailyAccepts" in text
    assert "const pendingDailyDiscuss" in text
    assert "const inflightDailyRecActions" in text
    assert "function applyOptimisticDailyAccept(" in text
    assert "function syncDailyFocusOverlay(" in text
    assert "function disableDailyRecRowButtons(" in text
    assert "function dailyRecRowState(" in text
    assert "let dailyFocusBase" in text

    accept_fn = text.split("async function acceptDailyRecommendation(", 1)[1].split(
        "\nasync function discussDailyRecommendation(", 1
    )[0]
    # Disable + overlay before any network / bridge await.
    assert "disableDailyRecRowButtons(button" in accept_fn
    assert "applyOptimisticDailyAccept(payload)" in accept_fn
    assert accept_fn.index("disableDailyRecRowButtons(button") < accept_fn.index(
        "queueDailyBridgeAction"
    )
    assert accept_fn.index("applyOptimisticDailyAccept(payload)") < accept_fn.index(
        "queueDailyBridgeAction"
    )
    # Human-task Accept path: optimistic board ack before bridge await (same as card ack).
    assert "applyOptimisticHumanTaskAck(htPayload)" in accept_fn
    assert accept_fn.index("applyOptimisticHumanTaskAck(htPayload)") < accept_fn.index(
        "DashboardBridge.init()"
    )
    assert "inflightDailyRecActions" in accept_fn

    discuss_fn = text.split("async function discussDailyRecommendation(", 1)[1].split(
        "\nfunction renderAutomationSettingsSection(", 1
    )[0]
    assert "disableDailyRecRowButtons(button" in discuss_fn
    assert 'rememberPendingDailyDiscuss(payload, "inflight")' in discuss_fn
    assert discuss_fn.index("disableDailyRecRowButtons(button") < discuss_fn.index(
        "copyTextToClipboard"
    )
    assert discuss_fn.index('rememberPendingDailyDiscuss(payload, "inflight")') < discuss_fn.index(
        "queueDailyBridgeAction"
    )
    # After success Discuss stays locked; Accept re-enabled (copy buttons still work).
    assert 'rememberPendingDailyDiscuss(payload, "queued")' in discuss_fn
    assert "enableDailyRecRowButtons(button, { accept: true, discuss: false })" in discuss_fn
    # Must not re-enable Discuss after queue (old bug).
    assert "button.disabled = false" not in discuss_fn.split("catch", 1)[0]

    render_fn = text.split("function renderDashboard(data)", 1)[1].split(
        "\nasync function loadOptionalDashboardJson", 1
    )[0]
    assert "syncDailyFocusOverlay(data)" in render_fn

    sidecar_fn = text.split("async function applyDashboardSidecars(data)", 1)[1].split(
        "\nfunction isLocalDashboardServe(", 1
    )[0]
    assert "dailyFocusBase = data.daily_focus" in sidecar_fn
    assert "syncDailyFocusOverlay(data)" in sidecar_fn


def test_daily_hub_accept_overlay_closes_task_until_durable() -> None:
    """Session pending Accept marks the daily hub task closed across soft reloads."""
    import json
    from subprocess import check_output

    text = APP_JS.read_text(encoding="utf-8")
    # Extract only Daily-hub overlay helpers (not human-task board merge).
    fn_start = text.index("function dailyRecOverlayKey(payload)")
    fn_end = text.index("function setHumanTaskAckStatus(taskId, text)")
    helpers = text[fn_start:fn_end]
    script = (
        "let dailyFocusBase = null;\n"
        "const pendingDailyAccepts = Object.create(null);\n"
        "const pendingDailyDiscuss = Object.create(null);\n"
        "const inflightDailyRecActions = Object.create(null);\n"
        # Stub view refresh — overlay tests only need remember/apply/prune/state.
        "function refreshDailyHubView() {}\n"
        "function renderAutomation() {}\n"
        + helpers
        + """
const base = {
  local_date: "2026-09-28",
  closed_today: [],
  tasks: [
    {
      task_ref: "focus-2",
      recommendation_id: "rec-aaa",
      closed: false,
      title: "Focus 2",
    },
    {
      task_ref: "human:task-x",
      recommendation_id: "rec-bbb",
      closed: false,
      title: "Human X",
    },
  ],
  open_task_count: 2,
};
dailyFocusBase = base;
rememberPendingDailyAccept({
  recommendation_id: "rec-aaa",
  task_ref: "focus-2",
  local_date: "2026-09-28",
});
const overlaid = applyPendingDailyOverlays(base);
const open = overlaid.tasks.filter((t) => !t.closed);
const data = {
  daily_focus: base,
  daily_focus_acks: { acks: [] },
};
syncDailyFocusOverlay(data);
// Soft-reload clobber simulation: replace hub with pristine open tasks, re-sync.
data.daily_focus = {
  ...base,
  tasks: base.tasks.map((t) => ({ ...t, closed: false })),
};
syncDailyFocusOverlay(data);
const row = dailyRecRowState("rec-aaa");
rememberPendingDailyDiscuss({ recommendation_id: "rec-bbb", local_date: "2026-09-28" }, "queued");
const discussRow = dailyRecRowState("rec-bbb");
// Durable catch-up prunes pending.
data.daily_focus_acks = {
  acks: [{
    task_ref: "focus-2",
    recommendation_id: "rec-aaa",
    decision: "accept",
    status: "open",
    local_date: "2026-09-28",
  }],
};
dailyFocusBase = {
  ...base,
  tasks: [
    { task_ref: "focus-2", recommendation_id: "rec-aaa", closed: true },
    { task_ref: "human:task-x", recommendation_id: "rec-bbb", closed: false },
  ],
  closed_today: ["focus-2"],
};
prunePendingDailyAcceptsAgainstDurable(data);
console.log(JSON.stringify({
  overlaidClosed: overlaid.tasks.map((t) => !!t.closed),
  openRefs: open.map((t) => t.task_ref),
  syncedClosed: data.daily_focus.tasks.map((t) => !!t.closed),
  acceptDisabled: row.acceptDisabled,
  discussDisabledAfterAccept: row.discussDisabled,
  discussQueuedAcceptDisabled: discussRow.acceptDisabled,
  discussQueuedDiscussDisabled: discussRow.discussDisabled,
  pendingAfterPrune: Object.keys(pendingDailyAccepts),
}));
"""
    )
    payload = json.loads(check_output(["node", "-e", script], text=True))
    assert payload["overlaidClosed"] == [True, False]
    assert payload["openRefs"] == ["human:task-x"]
    assert payload["syncedClosed"] == [True, False]
    assert payload["acceptDisabled"] is True
    assert payload["discussDisabledAfterAccept"] is True
    assert payload["discussQueuedAcceptDisabled"] is False
    assert payload["discussQueuedDiscussDisabled"] is True
    assert payload["pendingAfterPrune"] == []


def test_illumination_chips_prefer_amber() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderIllumChips(" in text
    assert "illum-attn" in text
    assert "illum-new" in text
    assert "badge-watch" in text
    assert "badge-buy" in text
    # Amber-over-green rule documented in helper
    chip_fn = text.split("function renderIllumChips(", 1)[1].split(
        "\nfunction renderAutomationSubnav", 1
    )[0]
    assert "attention" in chip_fn
    assert chip_fn.index("attention") < chip_fn.index("new_info")


def test_sidecars_include_daily_hub_artifacts() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert '["daily_focus", "data/daily_focus.json"]' in text
    assert '["ui_state_reconciliation", "data/ui_state_reconciliation.json"]' in text
    assert '["daily_focus_acks", "data/daily_focus_acks.json"]' in text
    assert '["daily_discuss_inbox", "data/daily_discuss_inbox.json"]' in text
    assert '["daily_hub_history", "data/daily_hub_history.json"]' in text


def test_daily_hub_history_session_and_status_chips() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderDailyHubHistorySession(" in text
    assert "function renderDailyHubStatusChips(" in text
    assert "function renderDailyHubAssessment(" in text
    assert "function formatDailyHubAssessmentProse(" in text
    assert "function isDailyHubStale(" in text
    assert "function londonLocalDate(" in text
    assert "Accept followed" in text
    assert "Discuss resolved" in text
    assert "Accept-streak hint" in text
    assert "Ready to progress" in text or ">Ready<" in text
    assert "daily-hub-history" in text
    assert "daily-hub-today" in text
    assert "daily-hub-assessment" in text
    assert "daily-assess-prose" in text
    assert "Waiting for" in text
    assert (
        "not stated"
        not in text.split("function renderDailyHubAssessment(", 1)[1].split(
            "\nfunction renderDailyHubHistorySession(", 1
        )[0]
    )
    panel = text.split("function renderDailyHubPanel(", 1)[1].split(
        "\n/** Canonical Project-chat pickup phrase", 1
    )[0]
    assert "renderDailyHubHistorySession(data)" in panel
    assert "isDailyHubStale(hub)" in panel
    assert "counts.market_warnings" in panel
    assert "Market warning triage" in panel
    assert "formatDailyHubAssessmentProse(assess, status" in panel
    card = text.split("function renderDailyHubTaskCard(", 1)[1].split(
        "\nfunction renderDailyHubPanel(", 1
    )[0]
    assert "renderDailyHubAssessment(task)" in card
    assert "renderDailyHubReviewDetail(task)" in card
    assert "function normalizeDailyRecOption(" in text
    assert "data-daily-option" in text
    assert "function applyDailyRecOption(" in text
    assert "compact: true" in card
    css = STYLES.read_text(encoding="utf-8")
    assert ".daily-hub-history" in css
    assert ".daily-hub-accept-streak" in css
    assert ".daily-hub-assessment" in css
    assert ".daily-assess-prose" in css
    assert ".daily-hub-review-detail" in css
    assert ".daily-rec-option-list" in css


def test_daily_hub_accept_passes_focus_ack_decision() -> None:
    """Reconcile dismiss requires Accept to forward accept_action.payload.decision."""
    text = APP_JS.read_text(encoding="utf-8")
    focus_block = text.split('} else if (action === "focus-ack") {', 1)[1].split(
        '} else if (action === "link_only") {', 1
    )[0]
    assert "actionPayload.decision" in focus_block
    assert 'focusDecision === "dismiss"' in focus_block
    assert "Dismissed for today" in focus_block
    assert "function healClearedReconcileTasks(" in text
    assert "reconcile:daily_hub_local_date_matches_today" in text
    assert "hub_local_date_matches_today" in text
    assert "healClearedReconcileTasks(base)" in text

    text = APP_JS.read_text(encoding="utf-8")
    card = text.split("function renderDailyHubTaskCard(", 1)[1].split(
        "\nfunction renderDailyHubPanel(", 1
    )[0]
    assert "triage_action" in card
    assert "prefer_discuss" in card
    assert "no dismiss" in card
    assert "badge-sell" in card
    html = Path("docs/index.html").read_text(encoding="utf-8")
    assert 'src="app.js?v=' in html
    assert "Market warning triage" in OPS_MONITOR.read_text(encoding="utf-8")
    assert "zero_body_stuck" in OPS_MONITOR.read_text(encoding="utf-8")
    assert "Expansive assessment" in OPS_MONITOR.read_text(encoding="utf-8")
    assert "Client heal" in OPS_MONITOR.read_text(encoding="utf-8")
    assert "cancel-in-progress: true" in Path(".github/workflows/pages.yml").read_text(
        encoding="utf-8"
    )


def test_overview_pulse_links_daily_hub() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderDailyHubPulseStrip(" in text
    assert "Open daily hub" in text
    overview = text.split("function renderOverview(data)", 1)[1].split(
        "\nfunction renderLearningCompletenessCard", 1
    )[0]
    assert "renderDailyHubPulseStrip(data)" in overview
    pulse = text.split("function renderDailyHubPulseStrip(", 1)[1].split(
        "\nfunction renderOverview(", 1
    )[0]
    assert "isDailyHubStale(hub)" in pulse
    assert "candidates" in pulse


def test_css_automation_subnav_and_daily_rec() -> None:
    css = STYLES.read_text(encoding="utf-8")
    assert ".automation-subnav" in css
    assert ".illum-chip" in css
    assert ".daily-rec-block" in css
    assert ".daily-hub-pulse" in css


def test_n200_pipeline_health_on_queue_and_analysis() -> None:
    """N200 phase/volume/per-lever readout on Automation Queue + Analysis model switcher."""
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderN200PipelineHealthSection(" in text
    assert "function resolveN200PipelineHealth(" in text
    assert "function n200LeverBadge(" in text
    assert '["n200_tech_timing_observe", "data/n200_tech_timing_observe.json"]' in text
    assert '["n201_value_mom_observe", "data/n201_value_mom_observe.json"]' in text
    assert "per_lever" in text
    assert "Entry lever" in text
    assert "Exit lever" in text
    assert "independent of path p&l" in text.lower()
    queue_fn = text.split("function renderQueueHealthMonitor(", 1)[1].split("\nfunction ", 1)[0]
    assert "renderN200PipelineHealthSection(" in queue_fn
    assert "n200_pipeline_health" in queue_fn
    assert "renderN201PipelineHealthSection(" in queue_fn
    assert "n201_pipeline_health" in queue_fn
    assert "renderN210PipelineHealthSection(" in queue_fn
    assert "n210_pipeline_health" in queue_fn
    assert "renderN206PipelineHealthSection(" in queue_fn
    assert "n206_pipeline_health" in queue_fn
    assert "function renderAnalysisObserveForModel(" in text
    assert "renderN200PipelineHealthSection(data, { compact: false })" in text
    assert "renderN210PipelineHealthSection(data, { compact: false })" in text
    assert "INVESTMENT_MODELS" in text
    assert "function renderInvestmentModelSwitcher(" in text
    assert "not alpha" in text.lower() or "not a promote" in text.lower()
    assert "mechanism throughput" in text.lower() or "Throughput only" in text or "Lever ≠ path"
    css = STYLES.read_text(encoding="utf-8")
    assert ".n200-pipeline-health-section" in css
    assert ".n200-pipeline-grid" in css
    assert ".n200-lever-verdict" in css
    assert ".investment-model-switcher" in css
    assert ".n201-pipeline-health-section" in css
    assert ".n210-pipeline-health-section" in css
    ops = OPS_MONITOR.read_text(encoding="utf-8")
    assert "N200 pipeline health" in ops
    assert "per-lever" in ops
    assert "model switcher" in ops
    assert "n210_pipeline_health" in ops
    n200_doc = Path("docs/ops/n200-tech-timing-observe.md").read_text(encoding="utf-8")
    assert "## Dashboard" in n200_doc
    assert "build_n200_pipeline_health_projection" in n200_doc
    assert "per_lever_scoreboards" in n200_doc
    assert "independent of path P&L" in n200_doc
    assert "model switcher" in n200_doc
    n201_doc = Path("docs/ops/n201-value-mom-observe.md").read_text(encoding="utf-8")
    assert "## Dashboard" in n201_doc
    assert "model switcher" in n201_doc
    n210_doc = Path("docs/ops/n210-ai-judgment-observe.md").read_text(encoding="utf-8")
    assert "## Dashboard" in n210_doc
    assert "build_n210_pipeline_health_projection" in n210_doc
    assert "model switcher" in n210_doc
    assert "not assessment primary" in n210_doc.lower()
    n206_doc = Path("docs/ops/n206-plain-ey-observe.md").read_text(encoding="utf-8")
    assert "## Dashboard" in n206_doc
    assert "model switcher" in n206_doc
    assert "influences_live" in n206_doc
    assert ".n206-pipeline-health-section" in css


def test_investment_model_switcher_catalog_and_hash() -> None:
    """Model switcher exposes A/N200/N201/N210 with live vs observe labels and hash wiring."""
    text = APP_JS.read_text(encoding="utf-8")
    assert 'id: "strand-a"' in text
    assert 'id: "n200"' in text
    assert 'id: "n201"' in text
    assert 'id: "n206"' in text
    assert 'id: "n210"' in text
    assert 'mode: "live"' in text
    assert 'mode: "observe"' in text
    assert "function normalizeInvestmentModel(" in text
    assert "function isInvestmentModelHashToken(" in text
    assert "function jumpToInvestmentModel(" in text
    assert "function renderInvestmentModelCompanionStrip(" in text
    assert "function renderN201PipelineHealthSection(" in text
    assert "function resolveN201PipelineHealth(" in text
    assert "function renderN206PipelineHealthSection(" in text
    assert "function resolveN206PipelineHealth(" in text
    assert "function renderN210PipelineHealthSection(" in text
    assert "function resolveN210PipelineHealth(" in text
    assert '["n206_plain_ey_observe", "data/n206_plain_ey_observe.json"]' in text
    assert '["n210_ai_judgment_observe", "data/n210_ai_judgment_observe.json"]' in text
    assert "#analysis/observe/" in text
    assert "one live capital path" in text.lower() or "Sole live" in text
    assert "launch-queue waiter" in text
    assert "not assessment primary" in text.lower()
    html = Path("docs/index.html").read_text(encoding="utf-8")
    assert 'src="app.js?v=' in html
    assert "function renderObservePathScoreboardPanel(" in text


def test_per_model_lifecycle_monitor_bound_to_own_stores() -> None:
    """N200/N201/N210 lifecycle monitors bind sealed stores; Strand A points at live Lifecycle tab."""
    text = APP_JS.read_text(encoding="utf-8")
    assert "function renderModelLifecycleMonitor(" in text
    assert "function renderStrandALifecycleMonitor(" in text
    assert "function renderObserveLifecycleMonitor(" in text
    assert "function renderObserveLifecycleEpisodeRows(" in text
    assert "function _formatObserveLeverCell(" in text
    assert "function renderObserveLifecycleMarkers(" in text
    assert "lever.verdict" in text
    observe_fn = text.split("function renderAnalysisObserveForModel(", 1)[1].split(
        "\nfunction renderAnalysis(", 1
    )[0]
    assert 'renderModelLifecycleMonitor(data, "n200")' in observe_fn
    assert 'renderModelLifecycleMonitor(data, "n201")' in observe_fn
    assert 'renderModelLifecycleMonitor(data, "n210")' in observe_fn
    assert 'renderModelLifecycleMonitor(data, "strand-a")' in observe_fn
    # Own-store binding — not a shared A board with a label swap.
    assert "n200_tech_timing_observe" in text
    assert "n201_value_mom_observe" in text
    assert "n210_ai_judgment_observe" in text
    assert "data-lifecycle-model=" in text
    assert "not Strand A" in text or "not Strand A’s" in text or "not Strand A's" in text
    assert "never auto-promote" in text.lower() or "Never auto" in text
    assert "launch-queue waiter" in text
    assert "open_episodes_sample" in text
    css = STYLES.read_text(encoding="utf-8")
    assert ".model-lifecycle-monitor" in css
    assert ".model-lifecycle-stage-grid" in css
    n200_doc = Path("docs/ops/n200-tech-timing-observe.md").read_text(encoding="utf-8")
    assert "lifecycle monitor" in n200_doc.lower()
    n201_doc = Path("docs/ops/n201-value-mom-observe.md").read_text(encoding="utf-8")
    assert "lifecycle monitor" in n201_doc.lower()
    n210_doc = Path("docs/ops/n210-ai-judgment-observe.md").read_text(encoding="utf-8")
    assert "lifecycle monitor" in n210_doc.lower()


def test_ops_runbook_documents_daily_hub() -> None:
    ops = OPS_MONITOR.read_text(encoding="utf-8")
    assert "## Daily hub" in ops
    assert "#automation/daily" in ops
    assert "Europe/London" in ops
    assert "04:00" in ops
    assert "02:30 UTC" in ops
    assert "daily_hub_history.json" in ops
    assert "daily_hub_local_date_matches_today" in ops
    assert "## UI state reconciliation" in ops
    assert "UI state reconciliation drift" in ops
    bridge = BRIDGE.read_text(encoding="utf-8")
    assert "daily-focus-ack" in bridge
    assert "daily-discuss" in bridge


def test_ops_monitor_early_cron_and_gate() -> None:
    wf = Path(".github/workflows/ops-monitor.yml").read_text(encoding="utf-8")
    assert 'cron: "30 2 * * *"' in wf
    assert 'cron: "45 7 * * *"' in wf
    assert "hour >= 6" in wf
    cron_specs = Path("src/value_investor/cron_job_import_specs.py").read_text(encoding="utf-8")
    assert 'key="ops-monitor-early"' in cron_specs
    assert "hours=[2]" in cron_specs
    assert "minutes=[30]" in cron_specs
    job_ids = Path("docs/ops/cron_job_org_job_ids.json").read_text(encoding="utf-8")
    assert '"ops-monitor-early": 8550657' in job_ids
    orch = Path("docs/ops/orchestrator-cron.md").read_text(encoding="utf-8")
    assert "30 2 * * *" in orch
    assert "Early hub" in orch or "early hub" in orch.lower()
    commit = Path("scripts/gha_commit_ops_monitor.sh").read_text(encoding="utf-8")
    assert "docs/data/daily_hub_history.json" in commit
