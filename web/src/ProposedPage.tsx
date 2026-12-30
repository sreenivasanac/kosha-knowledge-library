/** /proposed: a trial run beside the library as it is now. Approve a category's posts in one press, less the few that do not belong. */
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useSearch } from '@tanstack/react-router';
import { Check, ChevronDown, ChevronLeft, ChevronRight, RotateCcw, X } from 'lucide-react';
import { useRef, useState, type ReactNode } from 'react';
import { AlertDialogDescription } from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Skeleton } from '@/components/ui/skeleton';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { cn } from '@/lib/utils';
import { change, undo } from './actions';
import { api, ApiError, invalidateLibrary, queryClient, type Item, type ItemPage } from './api';
import { percent } from './Categories';
import { DOUBTFUL_BELOW } from './constants';
import { shortDate, usd } from './format';
import { PageHeader } from './PageHeader';
import type { ProposedOpen as Open, ProposedSearch, ProposedShow as Show } from './nav';
import { allPicked, canGoBack, destinationOf, exceptionsOf, isPicked, keptOutside, pick, pickAll, pickedCount, sendAll, sendOne, type Destination } from './review';
import { closeOverlay, getState, openOverlay, setState, toast, toastError } from './store';
import { categoryToken, flattenCategories, runsQuery, showPath, taxonomyQuery, type FlatCategory, type ItemCategory, type PromotePreview, type Run } from './taxonomy';
import { ErrorNote, Hint, Keys, Modal, useBindings, usePageHandlers } from './ui';

type Go = (patch: ProposedSearch) => void;

const PAGE = 25;
/** The largest page the server sends, for collecting every id of a view. */
const ALL_PAGE = 100;

const n = (v: number) => v.toLocaleString();
const share = (part: number, whole: number) => (whole ? `${Math.round((part / whole) * 100)}%` : '0%');

/** What the run changes, as facts beside the library's own numbers. Only the ones that bear on promoting it. */
function Summary({ run, active }: { run: Run; active?: Run }) {
  const fact = (label: string, value: ReactNode, now?: ReactNode) => (
    <div className="min-w-24">
      <dt className="text-sm text-ink-3">{label}</dt>
      <dd className="font-semibold tabular-nums">{value}</dd>
      {now != null && <dd className="text-sm tabular-nums text-ink-3">now {now}</dd>}
    </div>
  );
  return (
    <dl className="mb-4 grid grid-cols-2 gap-x-6 gap-y-3 border-y border-line py-3 sm:flex sm:flex-wrap sm:gap-x-10">
      {fact('Filed', share(run.placed, run.total), active && share(active.placed, active.total))}
      {fact('Uncategorized', n(run.uncategorized), active && n(active.uncategorized))}
      {fact('Doubtful', n(run.doubtful), active && n(active.doubtful))}
      <div className="min-w-24">
        <dt className="text-sm text-ink-3">Cost</dt>
        <dd className="font-semibold tabular-nums">{usd(run.spend_usd)}</dd>
        <dd className="flex flex-wrap gap-3">
          <Link to="/runs/$runId" params={{ runId: String(run.id) }} className="inline-flex items-center text-sm text-primary hover:underline max-sm:min-h-11">
            Live cockpit
          </Link>
          {run.has_trace && (
            <a href={`/api/runs/${run.id}/trace`} target="_blank" rel="noopener noreferrer" className="inline-flex items-center text-sm text-primary hover:underline max-sm:min-h-11">
              See each step
            </a>
          )}
        </dd>
      </div>
    </dl>
  );
}

/** Where a post was before this run. Nothing when it stays put. */
function DiffBadge({ item }: { item: Item }) {
  const d = item.diff;
  if (!d || d.status === 'same') return null;
  const was = showPath(d.previous ?? []);
  const text = { moved: `From ${was}`, second: `Stays in ${was}`, added: 'Was uncategorized', removed: 'Now uncategorized' }[d.status];
  return <span className="w-fit max-w-full truncate rounded-sm bg-accent px-1.5 py-0.5 text-xs font-medium text-primary">{text}</span>;
}

/** The run's posts beside the library as it is. `arrivedIn`: only what the run put in that category, which is what its +number counts;
 *  or the changed posts it put in none. */
const trialItems = (run: number, active: number, q: string, page: number, size = PAGE, arrivedIn?: number | 'none') => ({
  queryKey: ['items', 'trial', run, q, page, size, arrivedIn],
  queryFn: () => api<ItemPage>(`/api/items?${new URLSearchParams({ q, run_id: String(run), diff_against: String(active), page: String(page), page_size: String(size), ...(arrivedIn === 'none' ? { no_arrival: 'true' } : arrivedIn && { arrived_in: String(arrivedIn) }) })}`),
});

/** The post itself: enough to judge it, and a click shows all of it. */
function PostText({ item }: { item: Item }) {
  const [open, setOpen] = useState(false);
  return (
    <button className="block w-full text-left" aria-expanded={open} onClick={() => setOpen(!open)}>
      <span className="flex items-center gap-2 text-sm">
        <span className="truncate font-medium">{item.author.name ?? item.author.handle ?? 'Unknown author'}</span>
        <span className="shrink-0 text-ink-3">{shortDate(item.posted_at)}</span>
      </span>
      <span className={cn('mt-0.5 break-words text-sm text-ink-2', open ? 'block whitespace-pre-wrap' : 'line-clamp-2')}>{`${item.title ? `${item.title}. ` : ''}${item.body ?? ''}`}</span>
    </button>
  );
}

/** "26 to 50 of 132", with the way to the next page. Nothing when it all fits on one. */
function Pager({ page, total, go }: { page: number; total: number; go: Go }) {
  const pages = Math.ceil(total / PAGE);
  if (pages <= 1) return null;
  return (
    <nav aria-label="Pages of posts" className="flex items-center gap-1 border-t border-line px-4 py-2 text-sm text-ink-2">
      <span className="flex-1 tabular-nums">
        {n((page - 1) * PAGE + 1)} to {n(Math.min(page * PAGE, total))} of {n(total)}
      </span>
      <Hint label="Previous page" action="page.prev">
        <Button variant="outline" size="icon" className="max-sm:size-11" aria-label="Previous page" disabled={page <= 1} onClick={() => go({ page: page - 1 })}>
          <ChevronLeft size={15} />
        </Button>
      </Hint>
      <Hint label="Next page" action="page.next">
        <Button variant="outline" size="icon" className="max-sm:size-11" aria-label="Next page" disabled={page >= pages} onClick={() => go({ page: page + 1 })}>
          <ChevronRight size={15} />
        </Button>
      </Hint>
    </nav>
  );
}

/** The frame both kinds of right side share: a head with the title, then the posts. */
function Pane({ title, about, back, children }: { title: string; about?: ReactNode; back: () => void; children: ReactNode }) {
  return (
    <>
      <div className="space-y-1 px-4 pt-3">
        <Button variant="ghost" className="-ml-2 h-11 px-2 @min-[44rem]:hidden" onClick={back}>
          <ChevronLeft size={16} /> All categories
        </Button>
        <h2 className="break-words font-semibold">{title}</h2>
        {about && <p className="max-w-[75ch] break-words text-sm text-ink-2">{about}</p>}
      </div>
      {children}
    </>
  );
}

const PostsSkeleton = () => (
  <div className="space-y-4 p-4" aria-busy="true" aria-label="Loading posts">
    {[0, 1, 2, 3].map((i) => (
      <Skeleton key={i} className="h-16" />
    ))}
  </div>
);

interface PaneProps {
  run: Run;
  active: number;
  show: Show;
  page: number;
  go: Go;
  /** The keys that walk the tree. */
  keys: Record<string, () => void>;
}

/** One category of the run: its posts, all ticked. Untick what does not belong, say where it goes, approve. */
function ReviewPane({ run, active, show, page, go, keys, category, onNext }: PaneProps & { category: FlatCategory; onNext: () => void }) {
  const bindings = useBindings();
  const [picks, setPicks] = useState(() => allPicked());
  const [busy, setBusy] = useState(false);
  const items = (at: number, size?: number) => trialItems(run.id, active, categoryToken(category.path), at, size, show === 'moved' ? category.id : undefined);
  const posts = useQuery({ ...items(page), placeholderData: keepPreviousData });
  const total = posts.data?.total ?? 0;
  const picked = pickedCount(picks, total);
  const verdict = category.node.review;
  const name = category.path.at(-1);
  const inside = flattenCategories(category.node.children).length;
  const arrived = category.node.gained ?? 0;
  const goesBack = (i: Item) => canGoBack(i, category.path);
  /** What the page said of each post ticked or unticked by hand, for the ones on a page that is no longer shown. */
  const said = useRef(new Map<number, boolean>());
  const toggle = (i: Item) => {
    said.current.set(i.id, goesBack(i));
    setPicks(pick(picks, i.id));
  };

  /** Every post of the view when "select all" is off; else the unticked ones are known already. */
  async function unticked() {
    if (picks.all) return exceptionsOf(picks, [...picks.flipped].map((id) => ({ id, canGoBack: !!said.current.get(id) })));
    const inView: { id: number; canGoBack: boolean }[] = [];
    for (let at = 1; ; at++) {
      const found = await queryClient.fetchQuery(items(at, ALL_PAGE));
      inView.push(...found.items.map((i) => ({ id: i.id, canGoBack: goesBack(i) })));
      if (at >= found.pages) break;
    }
    return exceptionsOf(picks, inView);
  }
  async function decide(body: { verdict: 'approved' | 'rejected' | null; to?: Destination }, message: string) {
    if (busy) return;
    setBusy(true);
    try {
      const exceptions = body.verdict === 'approved' ? await unticked() : [];
      const done = await change(`/api/runs/${run.id}/review`, { category_id: category.id, exceptions, ...body }, exceptions.length ? `${message}, ${n(exceptions.length)} taken out` : message);
      if (done) setPicks(allPicked(picks.to));
      if (done && body.verdict) onNext();
    } catch (error) {
      toastError(error);
    } finally {
      setBusy(false);
    }
  }
  // With nothing listed there is still the category itself to approve.
  const canApprove = !verdict && !busy && !posts.isPending && !posts.isPlaceholderData && (total === 0 || picked > 0);
  const canReject = !verdict && !busy && (arrived > 0 || !!category.node.is_new);
  const approve = () => void (canApprove && decide({ verdict: 'approved' }, `Approved ${name}`));
  const reject = (to: Destination) => void (canReject && decide({ verdict: 'rejected', to }, `Rejected ${name}`));
  usePageHandlers({
    ...keys,
    'proposed.approveTree': approve,
    'proposed.rejectTree': () => reject('previous'),
    'page.prev': () => page > 1 && go({ page: page - 1 }),
    'page.next': () => page * PAGE < total && go({ page: page + 1 }),
  });

  return (
    <Pane
      title={showPath(category.path)}
      about={
        <>
          {category.node.description}
          {inside > 0 && ` Includes the ${inside === 1 ? 'category' : `${inside} categories`} inside it.`}
        </>
      }
      back={() => go({ cat: undefined })}
    >
      <div className="flex min-h-12 flex-wrap items-center gap-2 px-4 py-2">
        {verdict ? (
          <p role="status" className="flex flex-wrap items-center gap-1.5 text-sm">
            {verdict === 'approved' ? <Check size={15} aria-hidden className="text-ok" /> : <X size={15} aria-hidden className="text-danger" />}
            {verdict === 'approved' ? 'Approved' : 'Rejected. What this run put here was taken out.'}
            <Button variant="ghost" className="px-2 text-primary max-sm:h-11" disabled={busy} onClick={() => void decide({ verdict: null }, `${name} is open for review again`)}>
              Review again
            </Button>
          </p>
        ) : (
          <>
            <Button variant="outline" className="max-sm:h-11 max-sm:flex-1" disabled={!canApprove} onClick={approve}>
              <Check className="text-ok" /> {total === 0 ? 'Approve' : picked === total ? `Approve all ${n(total)}` : `Approve ${n(picked)} of ${n(total)}`}
              <span className="@max-[44rem]:hidden"><Keys keys={bindings['proposed.approveTree']} /></span>
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger disabled={!canReject} render={<Button variant="outline" className="max-sm:h-11 max-sm:flex-1" title={canReject ? undefined : 'This run put nothing here'} />}>
                <X className="text-danger" /> Reject <ChevronDown className="text-ink-3" />
              </DropdownMenuTrigger>
              <DropdownMenuContent className="w-80 max-w-[calc(100vw-1.5rem)]">
                <DropdownMenuItem className="max-sm:min-h-11" onClick={() => reject('previous')}>
                  <span className="flex-1">Put its posts back where they were</span>
                  <span className="max-sm:hidden"><Keys keys={bindings['proposed.rejectTree']} /></span>
                </DropdownMenuItem>
                <DropdownMenuItem className="max-sm:min-h-11" onClick={() => reject('uncategorized')}>
                  Make its posts uncategorized
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        )}
      </div>
      {posts.isPending ? (
        <PostsSkeleton />
      ) : posts.error ? (
        <div className="p-4">
          <ErrorNote error={posts.error} retry={() => void posts.refetch()} />
        </div>
      ) : total === 0 ? (
        <p className="border-t border-line px-4 py-8 text-sm text-ink-2">{show === 'moved' ? (category.node.lost ? `No post moves in, and ${n(category.node.lost)} ${category.node.lost === 1 ? 'leaves' : 'leave'}.` : 'No post moves in.') : 'No posts in this category.'}</p>
      ) : (
        <>
          {!verdict && (
            <div className="flex min-h-11 flex-wrap items-center gap-x-6 gap-y-1 border-t border-line bg-sunken/60 px-4 py-1.5 text-sm">
              <label className="flex cursor-pointer items-center gap-3 max-sm:min-h-11">
                <Checkbox className="border-ink-3" checked={picked === total} indeterminate={picked > 0 && picked < total} onCheckedChange={() => setPicks(pickAll(picks, total))} />
                {picked === total ? 'All selected' : `${n(total - picked)} not selected`}
              </label>
              {picked < total && (
                <label className="flex min-w-0 items-center gap-2 @min-[44rem]:ml-auto">
                  <span className="text-ink-2">They go</span>
                  <NativeSelect className="min-w-0 max-sm:[&>select]:h-11" value={picks.to} onChange={(e) => setPicks(sendAll(picks, e.target.value as Destination))}>
                    <NativeSelectOption value="previous">Back where they were</NativeSelectOption>
                    <NativeSelectOption value="uncategorized">Out of {name}</NativeSelectOption>
                  </NativeSelect>
                </label>
              )}
              {picked < total && <p className="w-full text-ink-2">This holds in your library too, as soon as you approve.</p>}
            </div>
          )}
          <ul aria-label="Posts" className={cn('divide-y divide-line border-t border-line', posts.isPlaceholderData && 'opacity-60')}>
            {posts.data.items.map((item) => {
              const on = isPicked(picks, item.id);
              const back = goesBack(item);
              const kept = keptOutside(item, category.path);
              const out = kept.length ? `Leaves ${name}, stays in ${kept.map(showPath).join(' and ')}` : 'Goes to Uncategorized';
              return (
                <li key={item.id} className="flex items-start gap-3 px-4 py-2.5">
                  {!verdict && <Checkbox className="mt-1 border-ink-3 max-sm:after:-inset-3.5" aria-label={`Select the post by ${item.author.name ?? item.author.handle ?? 'an unknown author'}`} checked={on} onCheckedChange={() => toggle(item)} />}
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <PostText item={item} />
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 empty:hidden">
                      <DiffBadge item={item} />
                      {!verdict && !on && (back ? (
                        <NativeSelect aria-label="Where this post goes" className="min-w-0 max-w-full text-sm max-sm:[&>select]:h-11" value={destinationOf(picks, item.id, back)} onChange={(e) => setPicks(sendOne(picks, item.id, e.target.value as Destination))}>
                          <NativeSelectOption value="previous">Goes back to {showPath(item.diff!.previous!)}</NativeSelectOption>
                          <NativeSelectOption value="uncategorized">{out}</NativeSelectOption>
                        </NativeSelect>
                      ) : (
                        <span className="text-sm text-ink-2">{out}</span>
                      ))}
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
          <Pager page={page} total={total} go={go} />
        </>
      )}
    </Pane>
  );
}

/**
 * One post you rule on by itself. It stays where it is and says what happened, so the list does not
 * move under the pointer; only the counts are asked for again.
 */
function RulingRow({ item, run, doubt }: { item: Item; run: Run; doubt?: ItemCategory }) {
  const [ruled, setRuled] = useState<{ text: string; batch: number } | null>(null);
  const rule = useMutation({
    // By the run's own id: the run may have renamed the category, or made it again.
    mutationFn: (r: { decision: 'pinned' | 'rejected'; id: string; text: string; role?: ItemCategory['role'] }) =>
      api<{ undo_batch_id: number }>(`/api/items/${item.id}/decisions?run_id=${run.id}`, { method: 'POST', body: { decision: r.decision, target_stable_id: r.id, role: r.role } }),
    onSuccess: ({ undo_batch_id: batch }, { text }) => {
      setRuled({ text, batch });
      setState({ undoStack: [...getState().undoStack, batch] });
      for (const key of ['taxonomy', 'runs']) void queryClient.invalidateQueries({ queryKey: [key] });
    },
    onError: toastError,
  });
  const { status, previous, previous_stable_id: stays, lost = [] } = item.diff ?? {};
  const was = showPath(previous ?? []);
  const now = item.categories?.[0];
  // What it can keep: its main category; or, when that is the same, each one it loses beside it.
  const keep = status === 'second' ? lost.flatMap((l) => (l.stable_id ? [{ id: l.stable_id, path: l.path, role: 'secondary' as const }] : [])) : previous && stays ? [{ id: stays, path: previous, role: 'primary' as const }] : [];
  const text = status === 'second' ? `Stays in ${was}, no longer in ${lost.map((l) => showPath(l.path)).join(' or ')}` : `Was in ${was}${stays ? '' : ', which this run does not have'}${now ? `, now in ${showPath(now.path)}` : ''}`;
  return (
    <li className="space-y-1.5 px-4 py-2.5">
      <PostText item={item} />
      <div className="flex min-h-8 flex-wrap items-center gap-2 text-sm">
        {doubt ? (
          <>
            <span className="min-w-0 break-words">{showPath(doubt.path)}</span>
            <span className="tabular-nums text-ink-2">{percent(doubt.confidence!)} sure</span>
          </>
        ) : (
          <span className="min-w-0 break-words text-ink-2">{text}</span>
        )}
        {ruled ? (
          <span role="status" className="ml-auto flex items-center gap-2 text-ink-2">
            {ruled.text}
            <Button variant="ghost" className="px-2 text-primary max-sm:h-11" onClick={() => (setRuled(null), void undo(ruled.batch))}>
              Undo
            </Button>
          </span>
        ) : (
          <span className="ml-auto flex gap-2 empty:hidden max-sm:w-full max-sm:*:flex-1">
            {doubt ? (
              <>
                <Button variant="outline" className="max-sm:h-11" disabled={rule.isPending} onClick={() => rule.mutate({ decision: 'pinned', id: doubt.stable_id, role: doubt.role, text: 'Pinned here' })}>
                  <Check className="text-ok" /> Keep here
                </Button>
                <Button variant="outline" className="max-sm:h-11" disabled={rule.isPending} onClick={() => rule.mutate({ decision: 'rejected', id: doubt.stable_id, text: `Not in ${doubt.path.at(-1)}` })}>
                  <X className="text-danger" /> Not here
                </Button>
              </>
            ) : (
              keep.map(({ id, path, role }) => (
                <Button key={id} variant="outline" className="max-sm:h-11" disabled={rule.isPending} onClick={() => rule.mutate({ decision: 'pinned', id, role, text: `Stays in ${path.at(-1)}` })}>
                  Keep in {path.at(-1)}
                </Button>
              ))
            )}
          </span>
        )}
      </div>
    </li>
  );
}

/** Posts ruled on one by one: the doubtful ones (of a category, or all of them), the ones that lose their category, and the ones that changed without a new one. */
function RulingPane({ run, active, show, page, go, keys, category, noArrival }: PaneProps & { category?: FlatCategory; noArrival?: boolean }) {
  const doubtful = show === 'doubtful';
  const q = doubtful ? [category && categoryToken(category.path), DOUBTFUL].filter(Boolean).join(' ') : noArrival ? CHANGED : NO_LONGER_FILED;
  const posts = useQuery({ ...trialItems(run.id, active, q, page, PAGE, noArrival ? 'none' : undefined), placeholderData: keepPreviousData });
  const total = posts.data?.total ?? 0;
  usePageHandlers({ ...keys, 'page.prev': () => page > 1 && go({ page: page - 1 }), 'page.next': () => page * PAGE < total && go({ page: page + 1 }) });
  // The classifier's own unsure answer; inside a category, the one that belongs to it.
  const doubtOf = (i: Item) => i.categories?.find((c) => c.source === 'classifier' && c.confidence != null && c.confidence < DOUBTFUL_BELOW && (!category || category.path.every((p, at) => c.path[at] === p)));
  return (
    <Pane
      title={category ? showPath(category.path) : doubtful ? 'All doubtful posts' : noArrival ? NO_ARRIVAL_LABEL : 'Now uncategorized'}
      about={category?.node.description ?? (doubtful ? 'The classifier filed these without being sure. What you say here holds in every run.' : noArrival ? 'These lose a second category, or another category they had becomes the main one.' : 'These have a category in your library, and none in this run.')}
      back={() => go({ cat: undefined })}
    >
      <div className="h-3" />
      {posts.isPending ? (
        <PostsSkeleton />
      ) : posts.error ? (
        <div className="p-4">
          <ErrorNote error={posts.error} retry={() => void posts.refetch()} />
        </div>
      ) : total === 0 ? (
        <p className="border-t border-line px-4 py-8 text-sm text-ink-2">{doubtful ? 'No doubtful posts here.' : noArrival ? 'No such posts.' : 'Every post keeps a category.'}</p>
      ) : (
        <>
          <ul aria-label="Posts" className={cn('divide-y divide-line border-t border-line', posts.isPlaceholderData && 'opacity-60')}>
            {posts.data.items.map((i) => (
              <RulingRow key={i.id} item={i} run={run} doubt={doubtful ? doubtOf(i) : undefined} />
            ))}
          </ul>
          <Pager page={page} total={total} go={go} />
        </>
      )}
    </Pane>
  );
}

const DOUBTFUL = `origin:classifier conf:<${DOUBTFUL_BELOW}`;
/** Not `state:uncategorized`: that leaves out a post that still has a facet. */
const NO_LONGER_FILED = 'is:moved -state:placed';
const CHANGED = 'is:moved';
const NO_ARRIVAL_LABEL = 'No new category';
const GRID = 'grid grid-cols-1 items-start gap-4 @min-[44rem]:grid-cols-[clamp(18rem,40%,24rem)_minmax(0,1fr)]';

const openOf = (row: FlatCategory | { open: Open }): Open => ('open' in row ? row.open : row.id);

/** The run's tree on the left with what each category gains and loses; the chosen one's posts on the right. */
function ByCategory({ run, active, show, cat, page, go }: { run: Run; active: number; show: Show; cat?: Open; page: number; go: Go }) {
  const query = useQuery({ ...taxonomyQuery(run.id), placeholderData: keepPreviousData });
  // Asked for its total; opening the row then needs no second request.
  const unfiled = useQuery({ ...trialItems(run.id, active, NO_LONGER_FILED, 1), enabled: show === 'moved' }).data?.total ?? 0;
  const noArrival = useQuery({ ...trialItems(run.id, active, CHANGED, 1, PAGE, 'none'), enabled: show === 'moved' }).data?.total ?? 0;
  const all = flattenCategories(query.data?.categories ?? []);
  // A reviewed category stays in the list, also when rejecting it left nothing moving there.
  const rows = show === 'moved' ? all.filter(({ node }) => (node.gained ?? 0) + (node.lost ?? 0) > 0 || node.review || node.is_new) : all;
  const extras: { open: Open; label: string; count: number }[] =
    show === 'doubtful'
      ? [{ open: 'doubtful', label: 'All doubtful posts', count: run.doubtful }]
      : show === 'moved'
        ? [{ open: 'no-arrival' as const, label: NO_ARRIVAL_LABEL, count: noArrival }, { open: 'uncategorized' as const, label: 'Now uncategorized', count: unfiled }].filter((e) => e.count > 0)
        : [];
  // The doubtful view starts with all of them; the posts no category lists come after the categories.
  const order: Open[] = show === 'doubtful' ? [...extras, ...rows].map(openOf) : [...rows, ...extras].map(openOf);
  const current = cat != null && order.includes(cat) ? cat : order[0];
  const at = order.indexOf(current);
  const category = rows.find((r) => r.id === current);
  const keys = {
    'move.next': () => order[at + 1] != null && go({ cat: order[at + 1] }),
    'move.prev': () => order[at - 1] != null && go({ cat: order[at - 1] }),
    'proposed.doubtful': () => go({ show: show === 'doubtful' ? 'moved' : 'doubtful', cat: undefined }),
  };
  /** After a verdict: the next category this run put something in that has none, past the branch just decided, and then from the top. */
  function next() {
    const branch = new Set(category ? flattenCategories([category.node]).map((c) => c.id) : []);
    const from = rows.findIndex((r) => r.id === current);
    const open = [...rows.slice(from + 1), ...rows.slice(0, from)].find((r) => !r.node.review && !branch.has(r.id) && (r.node.gained || r.node.is_new || show === 'all'));
    if (open) go({ cat: open.id });
  }

  if (query.isPending)
    return (
      <div className={GRID} aria-busy="true" aria-label="Loading the run">
        <Skeleton className="h-[28rem] rounded-lg" />
        <Skeleton className="h-[28rem] rounded-lg @max-[44rem]:hidden" />
      </div>
    );
  if (query.error) return <ErrorNote error={query.error} retry={() => void query.refetch()} />;
  if (current == null) return <p className="rounded-lg border border-dashed border-line px-6 py-12 text-center text-sm text-ink-2">{show === 'moved' ? 'This run files every post where it already is.' : 'This run has no categories yet.'}</p>;

  /** One column wide, a row leads to another screen. */
  const opens = <ChevronRight size={16} aria-hidden className="shrink-0 text-ink-3 @min-[44rem]:hidden" />;
  const special = extras.map((extra) => (
    <li key={extra.open} className="border-b border-line last:border-b-0">
      <button aria-current={current === extra.open || undefined} onClick={() => go({ cat: extra.open })} className={cn('flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm max-lg:min-h-11', current === extra.open ? '@min-[44rem]:bg-accent' : 'hover:bg-sunken/60')}>
        <span className="min-w-0 flex-1 font-medium">{extra.label}</span>
        <span className="text-xs tabular-nums text-ink-3">{n(extra.count)}</span>
        {opens}
      </button>
    </li>
  ));
  const pane = { run, active, show, page, go, keys };
  // A pane keeps its ticks while pages turn, and starts fresh for another category or view.
  const key = `${run.id} ${show} ${current}`;
  return (
    <div className={GRID}>
      <div className={cn('@min-[44rem]:sticky @min-[44rem]:top-4', cat != null && '@max-[44rem]:hidden')}>
        <ul aria-label="Categories in this run" data-own-scroll className="overflow-y-auto rounded-lg border border-line bg-surface @min-[44rem]:max-h-[calc(100dvh-2rem)]">
          {show === 'doubtful' && special}
          {rows.map((r) => {
            const on = r.id === current;
            const state = r.node.review;
            return (
              <li key={r.id} className="border-b border-line last:border-b-0">
                <button data-focus-id={r.id} aria-current={on || undefined} onClick={() => go({ cat: r.id })} title={r.node.description ? `${r.node.name}\n${r.node.description}` : r.node.name} style={{ paddingLeft: 12 + r.depth * 16 }} className={cn('flex w-full items-center gap-2 py-1.5 pr-3 text-left text-sm max-lg:min-h-11', on ? '@min-[44rem]:bg-accent' : 'hover:bg-sunken/60')}>
                  <span aria-hidden className="size-2 shrink-0 rounded-full" style={{ background: r.node.color ?? 'var(--ink-3)' }} />
                  <span className={cn('min-w-0 flex-1 truncate', r.depth === 0 && 'font-medium', state === 'rejected' && 'text-ink-3 line-through')}>{r.node.name}</span>
                  {r.node.is_new && <span className="shrink-0 text-xs font-medium text-primary">New</span>}
                  {state === 'approved' && <Check size={14} aria-label="Approved" className="shrink-0 text-ok" />}
                  {state === 'rejected' && <X size={14} aria-label="Rejected" className="shrink-0 text-danger" />}
                  {show === 'moved' ? (
                    <span className="grid w-20 shrink-0 grid-cols-2 gap-x-2 text-right text-xs tabular-nums">
                      <span>{r.node.gained ? <span aria-label={`${n(r.node.gained)} arrive`}>+{n(r.node.gained)}</span> : null}</span>
                      <span className="text-ink-3">{r.node.lost ? <span aria-label={`${n(r.node.lost)} leave`}>−{n(r.node.lost)}</span> : null}</span>
                    </span>
                  ) : (
                    <span className="w-12 shrink-0 text-right text-xs tabular-nums text-ink-3">{show === 'all' ? n(r.node.count) : r.node.doubtful ? <span aria-label={`${n(r.node.doubtful)} doubtful`}>{n(r.node.doubtful)}</span> : null}</span>
                  )}
                  {opens}
                </button>
              </li>
            );
          })}
          {show === 'moved' && special}
        </ul>
      </div>

      <section aria-label={category ? showPath(category.path) : extras.find((e) => e.open === current)?.label} className={cn('overflow-hidden rounded-lg border border-line bg-surface', cat == null && '@max-[44rem]:hidden')}>
        {category && show !== 'doubtful' ? <ReviewPane key={key} {...pane} category={category} onNext={next} /> : <RulingPane key={key} {...pane} category={category} noArrival={current === 'no-arrival'} />}
      </section>
    </div>
  );
}

/** Promote or roll back: the dialog fetches a preview, and confirming sends the token that came with it. */
export function RunDialog({ kind, runId, name }: { kind: 'promote' | 'rollback'; runId: number; name: string }) {
  const path = kind === 'promote' ? `/api/runs/${runId}/promote` : '/api/runs/rollback';
  const preview = useQuery({ queryKey: ['run-preview', kind, runId], queryFn: () => api<PromotePreview>(path, { method: 'POST', body: {} }), staleTime: 0, gcTime: 0 });
  const confirm = useMutation({
    mutationFn: () => api(path, { method: 'POST', body: { confirm: preview.data!.confirm_token } }),
    onSuccess: () => {
      closeOverlay();
      toast(kind === 'promote' ? `${name} is now your library` : `Back on ${name}`);
      invalidateLibrary();
    },
    // The library changed under the preview: fetch new numbers and ask again.
    onError: (e) => e instanceof ApiError && e.status === 409 && void preview.refetch(),
  });
  const stale = confirm.error instanceof ApiError && confirm.error.status === 409;
  const p = preview.data;
  const line = (count: number, one: string, many: string) => count > 0 && <li><span className="font-semibold tabular-nums">{n(count)}</span> {count === 1 ? one : many}</li>;
  return (
    <Modal alert label={kind === 'promote' ? `Promote ${name}?` : `Roll back to ${name}?`} className="w-[min(30rem,calc(100vw-1.5rem))]">
      <div className="space-y-3 overflow-y-auto px-5 py-4">
        <h2 className="break-words text-lg font-semibold">{kind === 'promote' ? `Promote ${name}?` : `Roll back to ${name}?`}</h2>
        <AlertDialogDescription className="text-ink-2">{kind === 'promote' ? 'Your library switches to this run. You can roll back in one step.' : 'Your library goes back to how that run filed it. The run you leave is kept, so you can return.'}</AlertDialogDescription>
        {stale && (
          <p role="alert" className="rounded-md border border-danger/40 px-3 py-2 text-sm text-danger">
            Your library changed while this was open, so nothing was switched. The numbers below are new; check them and confirm again.
          </p>
        )}
        {preview.isPending ? (
          <Skeleton className="h-24" aria-busy="true" />
        ) : preview.error ? (
          <ErrorNote error={preview.error} retry={() => void preview.refetch()} />
        ) : (
          p && (
            <>
              <ul className="space-y-1 text-sm">
                {line(p.moved, 'post moves to another category', 'posts move to another category')}
                {line(p.second_changed, 'post keeps its main category and gains or loses a second one', 'posts keep their main category and gain or lose a second one')}
                {line(p.newly_placed, 'uncategorized post gets a category', 'uncategorized posts get a category')}
                {line(p.no_longer_placed, 'post becomes uncategorized', 'posts become uncategorized')}
                {line(p.decisions_kept, 'pin or ruling of yours is kept', 'pins and rulings of yours are kept')}
              </ul>
              {p.missing_targets.length > 0 && (
                <div className="border-t border-line pt-3 text-sm">
                  <p>
                    {p.missing_targets.length === 1 ? '1 of your pins has' : `${p.missing_targets.length} of your pins have`} no matching category in this run and will wait unused:
                  </p>
                  <ul className="mt-1 text-ink-2">
                    {p.missing_targets.map((t) => (
                      <li key={t} className="break-words">{t}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )
        )}
        {confirm.error && !stale && <ErrorNote error={confirm.error} />}
      </div>
      <footer className="flex justify-end gap-2 border-t border-line px-5 py-3">
        <Button variant="outline" className="h-9 max-sm:h-11 max-sm:flex-1" disabled={confirm.isPending} onClick={closeOverlay}>
          Cancel
        </Button>
        <Button data-autofocus className="h-9 max-sm:h-11 max-sm:flex-1" disabled={!p || preview.isFetching || confirm.isPending} onClick={() => confirm.mutate()}>
          {confirm.isPending ? (kind === 'promote' ? 'Promoting…' : 'Rolling back…') : kind === 'promote' ? 'Promote run' : 'Roll back'}
        </Button>
      </footer>
    </Modal>
  );
}

export function ProposedPage() {
  const navigate = useNavigate();
  const search = useSearch({ from: '/app/proposed' });
  const show = search.show ?? 'moved';
  // Another run, view or category starts at its first page.
  const go: Go = (patch) => void navigate({ to: '/proposed', search: { ...search, page: undefined, ...patch }, resetScroll: patch.cat !== undefined && window.innerWidth < 960 });
  const runs = useQuery(runsQuery);
  const active = runs.data?.find((r) => r.status === 'active');
  const previous = runs.data?.find((r) => r.status === 'previous');
  const trials = runs.data?.filter((r) => r.status === 'trial') ?? [];
  const run = trials.find((r) => r.id === search.run) ?? trials[0];
  const rollback = previous && (
    <Button variant="outline" className="h-9 max-sm:h-11 max-sm:flex-1" title={`Go back to ${previous.name}`} onClick={() => openOverlay({ kind: 'run', action: 'rollback', runId: previous.id, name: previous.name })}>
      <RotateCcw size={15} /> Roll back
    </Button>
  );
  const views: [Show, string, number | null][] = run ? [['moved', 'What moved', run.moved], ['doubtful', 'Doubtful', run.doubtful], ['all', 'Everything', null]] : [];

  return (
    <div className="px-3 py-4 sm:px-5 @container">
      <PageHeader title="Proposed">
        {run && (
          <span className="flex items-center gap-2 max-sm:order-last max-sm:basis-full">
            {rollback}
            <Button className="h-9 max-sm:h-11 max-sm:flex-1" onClick={() => openOverlay({ kind: 'run', action: 'promote', runId: run.id, name: run.name })}>
              Promote run
            </Button>
          </span>
        )}
      </PageHeader>
      {runs.isPending ? (
        <div className="space-y-4" aria-busy="true" aria-label="Loading runs">
          <Skeleton className="h-8 w-80 max-w-full" />
          <Skeleton className="h-20" />
          <div className={GRID}>
            <Skeleton className="h-[28rem] rounded-lg" />
            <Skeleton className="h-[28rem] rounded-lg @max-[44rem]:hidden" />
          </div>
        </div>
      ) : runs.error ? (
        <ErrorNote error={runs.error} retry={() => void runs.refetch()} />
      ) : !run ? (
        <div className="mx-auto mt-8 max-w-[680px] rounded-lg border border-dashed border-line px-6 py-12 text-center">
          <p className="font-semibold">No run to review</p>
          <p className="mx-auto mt-1 max-w-md text-sm text-ink-2">When an agent organizes your library, its result waits here until you promote it.</p>
          {active && (
            <p className="mt-4 text-sm">
              Your library uses <span className="font-medium">{active.name}</span>.{previous && <> Before that it used <span className="font-medium">{previous.name}</span>.</>}
            </p>
          )}
          {rollback && <div className="mt-3 flex justify-center">{rollback}</div>}
        </div>
      ) : (
        <>
          <label className="mb-3 flex min-w-0 items-center gap-2 text-sm">
            <span className="shrink-0 text-ink-2">Run</span>
            <NativeSelect className="min-w-0 max-w-full max-sm:flex-1 max-sm:[&>select]:h-11" value={run.id} onChange={(e) => go({ run: Number(e.target.value), cat: undefined })}>
              {trials.map((r) => (
                <NativeSelectOption key={r.id} value={r.id}>
                  {r.name}, {shortDate(r.created_at)}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </label>
          <Summary run={run} active={active} />
          <ToggleGroup aria-label="Which posts" value={[show]} onValueChange={(v) => v[0] && go({ show: v[0] as Show, cat: undefined })} spacing={1} className="mb-3 max-w-full overflow-x-auto p-0.5">
            {views.map(([value, label, count]) => (
              <ToggleGroupItem key={value} value={value} className="text-ink-2 aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">
                {label} {count != null && <span className="text-xs font-normal tabular-nums">{n(count)}</span>}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
          {active && <ByCategory run={run} active={active.id} show={show} cat={search.cat} page={search.page ?? 1} go={go} />}
        </>
      )}
    </div>
  );
}
