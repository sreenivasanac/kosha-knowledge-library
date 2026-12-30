/** /runs/:runId — Lean Phase 2B.1 Live Organizing Cockpit MVP (Design Plan v15.2 §4.2).
 *
 * Polls GET /api/runs/:id/live every 3s while active. Provides:
 * - Control bar: status badge (Pausing / Paused / Awaiting Gate / Agent Idle), Pause / Resume / Stop, spend & coverage strip.
 * - Gate 1–4 approval card with dictation-friendly free-text + destination chips (This run, smriti-memory, PLAYBOOK.md proposal).
 * - Persistent Steer composer rail with per-destination receipt trail (Queued -> Applied / Diff Proposed).
 * - Phase narrative timeline, tree diff/counts with inline folder comments, literal wire-prompt preview,
 *   and embedded cluster map + overlay PNG preview with link to interactive HTML lasso explorer.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams } from '@tanstack/react-router';
import { Check, ExternalLink, MessageSquarePlus, Pause, Play, Square } from 'lucide-react';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';
import { api, type ItemPage } from './api';
import { ago, usd } from './format';
import { PageHeader } from './PageHeader';
import { toast, toastError } from './store';
import {
  flattenCategories,
  runLiveQuery,
  showPath,
  taxonomyQuery,
  type FeedbackTarget,
  type OwnerFeedbackRow,
  type RunLiveState,
} from './taxonomy';
import { ErrorNote } from './ui';

const TARGET_CHIPS: { id: FeedbackTarget; label: string }[] = [
  { id: 'ade_steer', label: 'This run (ADE steer)' },
  { id: 'smriti_memory', label: 'smriti-memory' },
  { id: 'playbook', label: 'PLAYBOOK.md proposal' },
];

const GATE_LABELS: Record<string, string> = {
  gate_1: 'Gate 1 — Intent, Data Peek & Memory Diff',
  gate_2: 'Gate 2 — Frozen Draft L1–L4 Tree',
  gate_3a: 'Gate 3a — Literal Wire Prompts, Dry Run & Cap',
  gate_3b: 'Gate 3b — Routing Benchmark Winner & Cache Apply',
  gate_4: 'Gate 4 — Gap Folders, Blind Audit & /proposed',
};

function TargetChips({
  selected,
  onToggle,
  disabled,
}: {
  selected: FeedbackTarget[];
  onToggle: (t: FeedbackTarget) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Destination chips">
      {TARGET_CHIPS.map((c) => {
        const on = selected.includes(c.id);
        return (
          <button
            key={c.id}
            type="button"
            disabled={disabled}
            aria-pressed={on}
            onClick={() => onToggle(c.id)}
            className={cn(
              'min-h-[36px] rounded-full border px-3 py-1 text-xs font-medium transition-colors max-sm:min-h-[44px]',
              on ? 'border-primary bg-accent text-primary' : 'border-line bg-surface text-ink-2 hover:border-ink-3',
            )}
          >
            {on && <Check size={12} className="mr-1 inline" aria-hidden />}
            {c.label}
          </button>
        );
      })}
    </div>
  );
}

function StatusBadge({ live }: { live: RunLiveState }) {
  if (live.control_state === 'awaiting_gate') {
    return (
      <span className="rounded-full bg-accent px-2.5 py-0.5 text-xs font-semibold text-primary">
        Awaiting {live.active_gate ?? 'gate'}
      </span>
    );
  }
  if (live.control_state === 'pause_requested' || live.control_state === 'pausing') {
    return <span className="rounded-full bg-sunken px-2.5 py-0.5 text-xs font-semibold text-ink">Pausing…</span>;
  }
  if (live.control_state === 'paused') {
    return <span className="rounded-full bg-sunken px-2.5 py-0.5 text-xs font-semibold text-ink">Paused</span>;
  }
  if (live.control_state === 'stop_requested' || live.control_state === 'stopped') {
    return <span className="rounded-full bg-danger/15 px-2.5 py-0.5 text-xs font-semibold text-danger">Stopped</span>;
  }
  if (live.agent_idle) {
    return <span className="rounded-full bg-sunken px-2.5 py-0.5 text-xs font-semibold text-ink-2">Agent Idle</span>;
  }
  return <span className="rounded-full bg-sunken px-2.5 py-0.5 text-xs font-medium text-ink-2">{live.status}</span>;
}

export function RunCockpitPage() {
  const { runId: rawId } = useParams({ strict: false }) as { runId?: string };
  const runId = Number(rawId);
  const client = useQueryClient();

  const liveQ = useQuery({ ...runLiveQuery(runId), enabled: Number.isFinite(runId) && runId > 0 });
  const taxQ = useQuery({ ...taxonomyQuery(runId), enabled: Number.isFinite(runId) && runId > 0, refetchInterval: 5000 });
  const sampleItemsQ = useQuery({
    queryKey: ['run-cockpit-items', runId],
    queryFn: () => api<ItemPage>(`/api/items?run_id=${runId}&page=1&page_size=25`),
    enabled: Number.isFinite(runId) && runId > 0,
  });

  const [steerBody, setSteerBody] = useState('');
  const [steerTargets, setSteerTargets] = useState<FeedbackTarget[]>(['ade_steer']);
  const [contextRef, setContextRef] = useState<{ kind: 'item' | 'folder'; id: number; label: string } | null>(null);

  const [gateNote, setGateNote] = useState('');
  const [gateTargets, setGateTargets] = useState<FeedbackTarget[]>(['ade_steer']);
  const [showOverlay, setShowOverlay] = useState(false);

  const toggleTarget = (list: FeedbackTarget[], setList: (v: FeedbackTarget[]) => void) => (t: FeedbackTarget) => {
    const next = list.includes(t) ? list.filter((x) => x !== t) : [...list, t];
    setList(next.length ? next : ['ade_steer']);
  };

  const controlMut = useMutation({
    mutationFn: (action: 'pause' | 'resume' | 'stop') =>
      api(`/api/runs/${runId}/control`, { method: 'POST', body: { action } }),
    onSuccess: (_, action) => {
      toast(`Run ${action} requested`);
      void client.invalidateQueries({ queryKey: ['run-live', runId] });
    },
    onError: toastError,
  });

  const gateMut = useMutation({
    mutationFn: ({ gate, decision }: { gate: string; decision: 'approve' | 'request_revision' }) =>
      api(`/api/runs/${runId}/gates/${gate}/decide`, {
        method: 'POST',
        body: { decision, body: gateNote.trim() || undefined, targets: gateTargets },
      }),
    onSuccess: (_, vars) => {
      setGateNote('');
      toast(vars.decision === 'approve' ? `Approved ${vars.gate}` : `Requested revision on ${vars.gate}`);
      void client.invalidateQueries({ queryKey: ['run-live', runId] });
    },
  });

  const feedbackMut = useMutation({
    mutationFn: () =>
      api<OwnerFeedbackRow>(`/api/runs/${runId}/feedback`, {
        method: 'POST',
        body: { body: steerBody.trim(), targets: steerTargets, context_ref: contextRef ?? undefined },
      }),
    onSuccess: () => {
      setSteerBody('');
      setContextRef(null);
      toast('Feedback queued for agent');
      void client.invalidateQueries({ queryKey: ['run-live', runId] });
    },
  });

  if (!Number.isFinite(runId) || runId <= 0) {
    return (
      <div className="mx-auto max-w-5xl p-6">
        <p className="text-sm text-danger">Invalid run id.</p>
      </div>
    );
  }

  const live = liveQ.data;
  const flatCats = flattenCategories(taxQ.data?.categories ?? []);
  const latestMap = live?.maps[0];
  const mapImgUrl = showOverlay && latestMap?.overlay_png_url ? latestMap.overlay_png_url : latestMap?.png_url;

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-5 sm:px-6">
      <PageHeader title={live ? `Run #${live.run} · ${live.name}` : `Run #${runId}`}>
        {live && (
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge live={live} />
            {live.control_state === 'paused' || live.control_state === 'pause_requested' ? (
              <Button
                size="sm"
                variant="outline"
                className="min-h-[44px] sm:min-h-9"
                disabled={controlMut.isPending}
                onClick={() => controlMut.mutate('resume')}
              >
                <Play size={14} className="mr-1.5" /> Resume
              </Button>
            ) : (
              <Button
                size="sm"
                variant="outline"
                className="min-h-[44px] sm:min-h-9"
                disabled={controlMut.isPending || live.control_state === 'stopped'}
                onClick={() => controlMut.mutate('pause')}
              >
                <Pause size={14} className="mr-1.5" /> Pause
              </Button>
            )}
            <Button
              size="sm"
              variant="outline"
              className="min-h-[44px] text-danger sm:min-h-9"
              disabled={controlMut.isPending || live.control_state === 'stopped'}
              onClick={() => controlMut.mutate('stop')}
            >
              <Square size={14} className="mr-1.5" /> Stop
            </Button>
            <Link
              to="/proposed"
              search={{ run: runId }}
              className="inline-flex min-h-[44px] items-center rounded-md border border-line px-3 text-sm font-medium hover:bg-sunken sm:min-h-9"
            >
              Open /proposed
            </Link>
            {live.has_trace && (
              <a
                href={`/api/runs/${runId}/trace`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-[44px] items-center gap-1 rounded-md border border-line px-3 text-sm text-primary hover:bg-sunken sm:min-h-9"
              >
                Trace <ExternalLink size={13} />
              </a>
            )}
          </div>
        )}
      </PageHeader>

      {liveQ.error && <ErrorNote error={liveQ.error} />}
      {liveQ.isPending && (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
          <Skeleton className="h-80" />
          <Skeleton className="h-80" />
        </div>
      )}

      {live && (
        <>
          {/* Live spend & coverage strip */}
          <dl className="grid grid-cols-2 gap-4 rounded-lg border border-line bg-surface p-4 sm:grid-cols-5">
            <div>
              <dt className="text-xs text-ink-3">Coverage</dt>
              <dd className="text-lg font-semibold tabular-nums">
                {Math.round(live.coverage * 100)}% ({live.placed.toLocaleString()}/{live.items.toLocaleString()})
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-3">Uncategorized</dt>
              <dd className="text-lg font-semibold tabular-nums">{(live.unplaced + live.unscored).toLocaleString()}</dd>
            </div>
            <div>
              <dt className="text-xs text-ink-3">Categories</dt>
              <dd className="text-lg font-semibold tabular-nums">{live.categories}</dd>
            </div>
            <div>
              <dt className="text-xs text-ink-3">Spend / Budget</dt>
              <dd className="text-lg font-semibold tabular-nums">
                {usd(live.spend_usd)} / {live.budget_usd != null ? usd(live.budget_usd) : '—'}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-3">Last Agent Activity</dt>
              <dd className="text-sm font-medium">{live.last_agent_seen_at ? ago(live.last_agent_seen_at) : '—'}</dd>
            </div>
          </dl>

          {/* Active Gate Approval Card */}
          {live.control_state === 'awaiting_gate' && live.active_gate && (
            <section className="space-y-3 rounded-lg border-2 border-primary bg-surface p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-base font-semibold text-primary">
                  {GATE_LABELS[live.active_gate] ?? live.active_gate}
                </h2>
                <span className="text-xs text-ink-3">Web-session approval required</span>
              </div>
              <Textarea
                rows={3}
                className="w-full"
                placeholder="Optional thinking / steer note (dictation-friendly)…"
                value={gateNote}
                onChange={(e) => setGateNote(e.target.value)}
                disabled={gateMut.isPending}
              />
              <TargetChips selected={gateTargets} onToggle={toggleTarget(gateTargets, setGateTargets)} disabled={gateMut.isPending} />
              {gateMut.error && <ErrorNote error={gateMut.error} />}
              <div className="flex flex-wrap gap-2">
                <Button
                  className="min-h-[44px] sm:min-h-9"
                  disabled={gateMut.isPending}
                  onClick={() => gateMut.mutate({ gate: live.active_gate!, decision: 'approve' })}
                >
                  {gateNote.trim() ? 'Approve with steer note' : 'Approve gate'}
                </Button>
                <Button
                  variant="outline"
                  className="min-h-[44px] sm:min-h-9"
                  disabled={gateMut.isPending}
                  onClick={() => gateMut.mutate({ gate: live.active_gate!, decision: 'request_revision' })}
                >
                  Request revision
                </Button>
              </div>
            </section>
          )}

          {/* Side-by-side cockpit: Left Executive Narrative, Right Sticky Steer Rail */}
          <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">
            <div className="space-y-5">
              {/* Phase Timeline */}
              <section className="space-y-3 rounded-lg border border-line bg-surface p-4">
                <h2 className="font-semibold">Phase Timeline</h2>
                {live.phase_summary.length === 0 ? (
                  <p className="text-sm text-ink-3">No milestones recorded yet.</p>
                ) : (
                  <ol className="space-y-2">
                    {live.phase_summary.map((m, idx) => (
                      <li key={idx} className="rounded-md border-l-2 border-primary bg-sunken/50 px-3 py-2 text-sm">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium">{m.phase}</span>
                          <span className="text-xs text-ink-3">{ago(m.at)}</span>
                        </div>
                        <p className="mt-0.5 text-ink-2">{m.summary}</p>
                      </li>
                    ))}
                  </ol>
                )}
              </section>

              {/* Cluster Map + Overlay PNG Preview */}
              {latestMap && (
                <section className="space-y-3 rounded-lg border border-line bg-surface p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="font-semibold">Cluster Map ({latestMap.points.toLocaleString()} items)</h2>
                    <div className="flex flex-wrap items-center gap-2">
                      {latestMap.overlay_png_url && (
                        <Button
                          size="sm"
                          variant={showOverlay ? 'default' : 'outline'}
                          className="min-h-[36px]"
                          onClick={() => setShowOverlay((v) => !v)}
                        >
                          {showOverlay ? 'Showing Overlay' : 'Show Overlay'}
                        </Button>
                      )}
                      {latestMap.html_url && (
                        <a
                          href={latestMap.html_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-sm text-primary hover:underline"
                        >
                          Interactive Lasso HTML <ExternalLink size={13} />
                        </a>
                      )}
                    </div>
                  </div>
                  {mapImgUrl && (
                    <img
                      src={mapImgUrl}
                      alt={`Cluster map ${latestMap.map_id}`}
                      className="w-full rounded-md border border-line bg-sunken"
                    />
                  )}
                </section>
              )}

              {/* Literal Wire Prompt Preview */}
              {live.latest_prompt_preview && (
                <section className="space-y-2 rounded-lg border border-line bg-surface p-4">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <h2 className="font-semibold">Literal System-1 Wire Prompt Preview</h2>
                    <span className="font-mono text-xs text-ink-3">
                      {live.latest_prompt_preview.provider}/{live.latest_prompt_preview.model} · {live.latest_prompt_preview.kind} · est{' '}
                      {usd(live.latest_prompt_preview.est_usd)}
                    </span>
                  </div>
                  <pre className="max-h-64 overflow-auto rounded-md bg-sunken p-3 font-mono text-xs text-ink">
                    {live.latest_prompt_preview.excerpt}
                  </pre>
                </section>
              )}

              {/* Tree Diff & Counts with Inline Folder Comment Triggers */}
              <section className="space-y-3 rounded-lg border border-line bg-surface p-4">
                <h2 className="font-semibold">Category Tree ({flatCats.length})</h2>
                {flatCats.length === 0 ? (
                  <p className="text-sm text-ink-3">No categories in this run yet.</p>
                ) : (
                  <ul className="divide-y divide-line">
                    {flatCats.map((c) => (
                      <li key={c.id} className="flex items-center justify-between gap-2 py-1.5 text-sm">
                        <span className="min-w-0 flex-1 truncate" style={{ paddingLeft: c.depth * 14 }}>
                          <span className={cn(c.node.count > 150 && 'font-semibold text-primary')}>
                            {showPath(c.path)}
                          </span>
                          <span className="ml-2 text-xs tabular-nums text-ink-3">{c.node.count}</span>
                        </span>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-8 px-2 text-xs text-ink-2"
                          onClick={() => setContextRef({ kind: 'folder', id: c.id, label: showPath(c.path) })}
                        >
                          <MessageSquarePlus size={13} className="mr-1" /> Comment
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              {/* Sample Items with Inline Item Comment Triggers */}
              {sampleItemsQ.data && sampleItemsQ.data.items.length > 0 && (
                <section className="space-y-3 rounded-lg border border-line bg-surface p-4">
                  <h2 className="font-semibold">Recent Items in Run (Inline Comment)</h2>
                  <ul className="divide-y divide-line">
                    {sampleItemsQ.data.items.map((item) => (
                      <li key={item.id} className="flex items-start justify-between gap-3 py-2 text-sm">
                        <div className="min-w-0 flex-1">
                          <p className="truncate font-medium">
                            #{item.id} · {item.author.name ?? item.author.handle ?? 'Unknown'}
                          </p>
                          <p className="line-clamp-2 text-ink-2">{item.title ?? item.body ?? ''}</p>
                        </div>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-8 shrink-0 px-2 text-xs text-ink-2"
                          onClick={() =>
                            setContextRef({
                              kind: 'item',
                              id: item.id,
                              label: `Item #${item.id}`,
                            })
                          }
                        >
                          <MessageSquarePlus size={13} className="mr-1" /> Comment
                        </Button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </div>

            {/* Sticky Steer Composer Rail + Receipt Trail */}
            <aside className="space-y-4 rounded-lg border border-line bg-surface p-4 lg:sticky lg:top-4">
              <div className="space-y-1">
                <h2 className="font-semibold">Your Thinking &amp; Steer</h2>
                <p className="text-xs text-ink-3">
                  Dictate thoughts anytime. Choose where each note routes; canonical smriti-memory files stay local on your Mac.
                </p>
              </div>
              {contextRef && (
                <div className="flex items-center justify-between gap-2 rounded-md bg-accent px-2.5 py-1.5 text-xs text-primary">
                  <span className="truncate">
                    Commenting on {contextRef.kind}: <strong>{contextRef.label}</strong>
                  </span>
                  <button type="button" className="underline" onClick={() => setContextRef(null)}>
                    Clear
                  </button>
                </div>
              )}
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (steerBody.trim() && !feedbackMut.isPending) feedbackMut.mutate();
                }}
              >
                <Textarea
                  rows={4}
                  className="w-full"
                  placeholder="Dictate guidance, taxonomy feedback, or a durable rule…"
                  value={steerBody}
                  onChange={(e) => setSteerBody(e.target.value)}
                  disabled={feedbackMut.isPending}
                />
                <TargetChips selected={steerTargets} onToggle={toggleTarget(steerTargets, setSteerTargets)} disabled={feedbackMut.isPending} />
                {feedbackMut.error && <ErrorNote error={feedbackMut.error} />}
                <Button type="submit" className="w-full min-h-[44px] sm:min-h-9" disabled={!steerBody.trim() || feedbackMut.isPending}>
                  {feedbackMut.isPending ? 'Sending…' : 'Send steer note'}
                </Button>
              </form>

              <div className="space-y-2 border-t border-line pt-3">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-3">Receipt Trail</h3>
                {live.feedback.length === 0 ? (
                  <p className="text-xs text-ink-3">No steer notes yet.</p>
                ) : (
                  <ul className="space-y-2">
                    {live.feedback.map((fb) => (
                      <li key={fb.id} className="space-y-1 rounded-md border border-line bg-sunken/40 p-2.5 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium">
                            #{fb.id} · {fb.status === 'acknowledged' ? 'Applied' : 'Queued'}
                          </span>
                          <span className="text-ink-3">{ago(fb.created_at)}</span>
                        </div>
                        {fb.context_ref?.label && (
                          <p className="text-primary">
                            Re: {fb.context_ref.kind} {fb.context_ref.label}
                          </p>
                        )}
                        <p className="whitespace-pre-wrap text-ink">{fb.body}</p>
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {fb.targets.map((t) => (
                            <span key={t} className="rounded bg-surface px-1.5 py-0.5 text-[11px] text-ink-2">
                              {t}
                              {fb.receipts[t] ? `: ${fb.receipts[t]}` : ''}
                            </span>
                          ))}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </aside>
          </div>
        </>
      )}
    </div>
  );
}
