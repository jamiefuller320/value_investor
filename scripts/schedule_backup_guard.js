// Skip a GitHub `schedule` backup run when the cron-job.org primary already
// covered its slot, or when a primary run of the same workflow is still active.
//
// GitHub starts these backups 3-6 hours late. Sharing the primary's
// concurrency group, a late backup superseded the queued primary (GitHub keeps
// one pending run per group), and a backup that did start re-ran a slot the
// primary had already worked. Callers put schedule runs in a separate
// `<group>-backup` concurrency group and run this guard before any work.
'use strict';

const EARLY_MINUTES = 15;
const ACTIVE = new Set(['in_progress', 'queued', 'waiting', 'pending', 'requested']);

// Latest UTC H:M at or before `now` for `M H * * *` or `M */3 * * *` catch-up crons.
function slotFor(cron, now) {
  const fields = String(cron || '').trim().split(/\s+/);
  if (fields.length !== 5) {
    return null;
  }
  const [minF, hourF] = fields;
  if (/^\d+$/.test(minF) && hourF === '*/3') {
    const h = now.getUTCHours();
    const slotHour = h - (h % 3);
    return new Date(Date.UTC(
      now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(),
      slotHour, 0,
    ));
  }
  if (!/^\d+$/.test(minF) || !/^\d+$/.test(hourF)) {
    return null;
  }
  const slot = new Date(Date.UTC(
    now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(),
    Number(hourF), Number(minF),
  ));
  if (slot > now) {
    slot.setUTCDate(slot.getUTCDate() - 1);
  }
  return slot;
}

function skipReason(runs, { runId, slot }) {
  const others = runs.filter((r) => r.id !== runId && r.event !== 'schedule');
  const active = others.find((r) => ACTIVE.has(r.status));
  if (active) {
    return `${active.event} run ${active.id} is ${active.status}`;
  }
  if (!slot) {
    return '';
  }
  const since = slot.getTime() - EARLY_MINUTES * 60 * 1000;
  // A primary that failed or was cancelled did not cover its slot.
  const primary = others.find(
    (r) => r.event === 'workflow_dispatch'
      && Date.parse(r.created_at) >= since
      && r.status === 'completed'
      && r.conclusion === 'success',
  );
  if (primary) {
    return `workflow_dispatch run ${primary.id} (${primary.created_at}) covered the ${slot.toISOString()} slot`;
  }
  return '';
}

async function guard({ github, context, core, workflowId, now = new Date() }) {
  if (context.eventName !== 'schedule') {
    core.setOutput('skip', 'false');
    return false;
  }
  const slot = slotFor(context.payload.schedule, now);
  const { data } = await github.rest.actions.listWorkflowRuns({
    owner: context.repo.owner,
    repo: context.repo.repo,
    workflow_id: workflowId,
    per_page: 50,
  });
  const reason = skipReason(data.workflow_runs || [], { runId: context.runId, slot });
  if (reason) {
    core.info(`Skipping GitHub schedule backup: ${reason}`);
    core.setOutput('skip', 'true');
    return true;
  }
  core.info('No primary run covered this slot — the GitHub schedule backup runs');
  core.setOutput('skip', 'false');
  return false;
}

module.exports = guard;
module.exports.slotFor = slotFor;
module.exports.skipReason = skipReason;
