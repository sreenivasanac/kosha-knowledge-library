/** How an item's filing shows: chips on a card, one-click filing for an uncategorized one, and the owner's rulings in the reader. */
import { useMutation, useQuery } from '@tanstack/react-query';
import { MoreHorizontal, Pin } from 'lucide-react';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Kbd } from '@/components/ui/kbd';
import { cn } from '@/lib/utils';
import { api, invalidateLibrary, queryClient, type Item } from './api';
import { DOUBTFUL_BELOW } from './constants';
import { goQuery } from './nav';
import { openOverlay, toast, toastError, useStore } from './store';
import { categoryToken, facetToken, showPath, taxonomyQuery, type HumanDecision, type ItemCategory } from './taxonomy';

const isDoubtful = (c: ItemCategory) => c.source !== 'human' && c.confidence != null && c.confidence < DOUBTFUL_BELOW;
/** `0.84` as `84%`. Shown only where the number asks for a look. */
export const percent = (score: number) => `${Math.round(score * 100)}%`;

const BY: Record<ItemCategory['source'], string> = { human: 'Pinned by you', agent: 'Filed by your agent', classifier: 'Filed by the classifier', import: 'Imported' };

/** A category on a card. The first shows its whole path; a second is quieter, by its own name. */
function CategoryChip({ c, short }: { c: ItemCategory; short?: boolean }) {
  const doubtful = isDoubtful(c);
  const primary = c.role === 'primary';
  return (
    <button
      onClick={() => goQuery(categoryToken(c.path))}
      title={`${showPath(c.path)}\n${BY[c.source]}${c.confidence != null && c.source !== 'human' ? `, ${percent(c.confidence)} sure` : ''}`}
      className={cn('inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-sm border px-1.5 py-0.5 text-xs hover:border-ink-3', primary ? 'border-line bg-surface font-medium text-ink' : 'border-transparent bg-sunken text-ink-2', doubtful && 'border-dashed border-ink-3')}
    >
      <span aria-hidden className={cn('size-1.5 shrink-0 rounded-full', !primary && 'opacity-60')} style={{ background: c.color ?? 'var(--ink-3)' }} />
      <span className="truncate">{primary && !short ? showPath(c.path) : c.path.at(-1)}</span>
      {c.source === 'human' && <Pin size={11} aria-label="Pinned by you" className="shrink-0 text-ink-3" />}
      {doubtful && <span className="shrink-0 font-normal tabular-nums text-ink-2">{percent(c.confidence!)} sure</span>}
    </button>
  );
}

const ORDER = { primary: 0, secondary: 1, other: 2 };
/** An item's categories, then its facet values as plain words, so the two never look alike. */
export function CategoryRow({ item, compact }: { item: Item; compact?: boolean }) {
  const categories = [...(item.categories ?? [])].sort((a, b) => ORDER[a.role] - ORDER[b.role]);
  const facets = item.facets ?? [];
  if (compact) return <>{categories.slice(0, 1).map((c) => <CategoryChip key={c.category_id} c={c} short />)}</>;
  if (!categories.length && !facets.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
      {categories.map((c) => (
        <CategoryChip key={c.category_id} c={c} />
      ))}
      {facets.length > 0 && (
        <span className={cn('flex flex-wrap items-center gap-x-3 gap-y-1 text-xs', categories.length > 0 && 'ml-1.5')}>
          {facets.map((f) => (
            <button key={`${f.facet}/${f.value}`} title={`${f.facet_name}: ${f.name}`} onClick={() => goQuery(facetToken(f.facet, f.value))} className="text-ink-2 hover:text-primary hover:underline">
              {f.name}
            </button>
          ))}
        </span>
      )}
    </div>
  );
}

/** Pin, rule out, or take a ruling back. */
export function useDecision(item: Item) {
  return useMutation({
    mutationFn: (d: { decision: 'pinned' | 'rejected' | 'rejected_subtree' | 'clear'; path: string[]; role?: string; id?: number; done: string }) =>
      d.decision === 'clear' ? api(`/api/items/${item.id}/decisions/${d.id}`, { method: 'DELETE' }) : api(`/api/items/${item.id}/decisions`, { method: 'POST', body: { decision: d.decision, path: d.path, role: d.role } }),
    onSuccess: (_, d) => (toast(d.done), invalidateLibrary()),
    onError: toastError,
  });
}

/**
 * The foot of an uncategorized card: the three closest categories, one press each.
 * A filed card stays where it is and says so, so the list does not move under the pointer.
 */
export function QuickFile({ item }: { item: Item }) {
  const [filed, setFiled] = useState<{ path: string[]; id: number } | null>(null);
  // Only the counts are asked for again: a fresh list would drop the card and move the rest up.
  const counts = () => {
    for (const key of [['taxonomy'], ['item', item.id]]) void queryClient.invalidateQueries({ queryKey: key });
  };
  const file = useMutation({ mutationFn: (path: string[]) => api<{ id: number }>(`/api/items/${item.id}/decisions`, { method: 'POST', body: { decision: 'pinned', path, role: 'primary' } }), onSuccess: ({ id }, path) => (setFiled({ path, id }), counts()), onError: toastError });
  const undo = useMutation({ mutationFn: (id: number) => api(`/api/items/${item.id}/decisions/${id}`, { method: 'DELETE' }), onSuccess: () => (setFiled(null), counts()), onError: toastError });
  const focused = useStore((s) => s.focusId === item.id);
  const near = item.eval_state?.near_misses ?? [];
  const pick = () => openOverlay({ kind: 'file', ids: [item.id] });
  if (filed)
    return (
      <p role="status" className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-ink-2 max-sm:min-h-11">
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <Pin size={13} aria-hidden className="shrink-0 text-ok" />
          Filed under <span className="font-medium text-ink">{showPath(filed.path)}</span>
        </span>
        <Button variant="ghost" className="px-2 text-primary max-sm:h-11" disabled={undo.isPending} onClick={() => undo.mutate(filed.id)}>
          Undo
        </Button>
      </p>
    );
  return (
    <div role="group" aria-label="File this post" className="flex flex-wrap items-center gap-1.5 pt-0.5 max-sm:flex-col max-sm:items-stretch">
      {!near.length && <span className="mr-1 text-sm text-ink-2">{item.eval_state?.disposition === 'unscored' ? 'Not scored yet' : 'No category came close'}</span>}
      {near.slice(0, 3).map((n, i) => (
        <Button key={n.category_id} data-suggestion={i + 1} variant="outline" title={`File under ${showPath(n.path)}`} className="max-w-full max-sm:h-11 max-sm:justify-start" disabled={file.isPending} onClick={() => file.mutate(n.path)}>
          {focused && <Kbd className="max-sm:hidden">{i + 1}</Kbd>}
          <span className="min-w-0 truncate">
            {n.path.length > 1 && <span className="font-normal text-ink-3">{n.path.at(-2)} › </span>}
            {n.path.at(-1)}
          </span>
          <span className="text-xs font-normal tabular-nums text-ink-3 max-sm:ml-auto">{percent(n.score)}</span>
        </Button>
      ))}
      <Button variant="ghost" className="px-2 max-sm:h-11 max-sm:justify-start" onClick={pick}>
        {near.length ? 'Other…' : 'Choose a category…'}
      </Button>
    </div>
  );
}

/** The reader's Categories section: each category with how it got there, and what the owner ruled out. */
export function FilingEditor({ item }: { item: Item }) {
  const decide = useDecision(item);
  const taxonomy = useQuery(taxonomyQuery()).data;
  const pins = new Map((item.human_decisions ?? []).filter((d) => d.decision === 'pinned' && d.kind === 'category').map((d) => [d.path.join('/'), d.id]));
  // Everything else you said about this post: what it is not, and "leave it uncategorized".
  const rulings = (item.human_decisions ?? []).filter((d) => d.decision !== 'pinned' || d.kind === 'state');
  const facetName = (slug: string) => taxonomy?.facets.find((f) => f.slug === slug);
  const say = (d: HumanDecision) => {
    if (d.kind === 'state') return d.path[0] === 'skipped' ? 'Left out of organizing' : 'Stays uncategorized';
    if (d.kind === 'category') return `Not in ${showPath(d.path)}${d.decision === 'rejected_subtree' ? ' or anything under it' : ''}`;
    const facet = facetName(d.path[0]);
    return `Not ${facet?.name ?? d.path[0]}: ${facet?.values.find((v) => v.slug === d.path[1])?.name ?? d.path[1]}`;
  };
  const categories = [...(item.categories ?? [])].sort((a, b) => ORDER[a.role] - ORDER[b.role]);
  return (
    <div className="space-y-3">
      {categories.length === 0 && <p className="text-sm text-ink-2">{item.eval_state?.disposition === 'unscored' ? 'Not scored yet.' : 'Uncategorized.'}</p>}
      {categories.length > 0 && (
        <ul className="divide-y divide-line border-y border-line">
          {categories.map((c) => {
            const pinId = pins.get(c.path.join('/'));
            return (
              <li key={c.category_id} className="flex items-start gap-2 py-2">
                <span aria-hidden className="mt-1.5 size-2 shrink-0 rounded-full max-sm:mt-[1.2rem]" style={{ background: c.color ?? 'var(--ink-3)' }} />
                <div className="min-w-0 flex-1 text-sm">
                  <button className="break-words text-left font-medium hover:text-primary hover:underline max-sm:min-h-11" onClick={() => goQuery(categoryToken(c.path))}>
                    {showPath(c.path)}
                  </button>
                  <p className="flex flex-wrap gap-x-4 text-ink-3">
                    <span>{c.role === 'primary' ? 'Main category' : 'Also in'}</span>
                    <span className={isDoubtful(c) ? 'text-ink' : ''}>
                      {BY[c.source]}
                      {isDoubtful(c) && `, only ${percent(c.confidence!)} sure`}
                    </span>
                  </p>
                </div>
                <Button variant="ghost" size="icon" className="max-sm:size-11" aria-pressed={pinId != null} aria-label={pinId != null ? `Unpin from ${showPath(c.path)}` : `Pin to ${showPath(c.path)}`} title={pinId != null ? 'Unpin: runs may move it again' : 'Pin: no run moves it'} disabled={decide.isPending} onClick={() => decide.mutate(pinId != null ? { decision: 'clear', id: pinId, path: c.path, done: 'Unpinned' } : { decision: 'pinned', path: c.path, role: c.role, done: `Pinned to ${showPath(c.path)}` })}>
                  <Pin size={15} className={pinId != null ? 'fill-primary text-primary' : ''} />
                </Button>
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button variant="ghost" size="icon" className="max-sm:size-11" aria-label={`More for ${showPath(c.path)}`} />}>
                    <MoreHorizontal size={16} />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="w-64">
                    {c.role !== 'primary' && <DropdownMenuItem onClick={() => decide.mutate({ decision: 'pinned', path: c.path, role: 'primary', done: `${c.path.at(-1)} is now the main category` })}>Make it the main category</DropdownMenuItem>}
                    {c.role !== 'primary' && <DropdownMenuSeparator />}
                    <DropdownMenuItem variant="destructive" onClick={() => decide.mutate({ decision: 'rejected', path: c.path, done: `Not in ${showPath(c.path)}` })}>
                      <span className="truncate">Not in {c.path.at(-1)}</span>
                    </DropdownMenuItem>
                    {/* A whole branch: offered for each level above, nearest first. */}
                    {c.path
                      .slice(0, -1)
                      .map((_, i) => c.path.slice(0, i + 1))
                      .reverse()
                      .map((path) => (
                        <DropdownMenuItem key={path.join('/')} variant="destructive" onClick={() => decide.mutate({ decision: 'rejected_subtree', path, done: `Nothing under ${showPath(path)}` })}>
                          <span className="truncate">Not anywhere under {path.at(-1)}</span>
                        </DropdownMenuItem>
                      ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              </li>
            );
          })}
        </ul>
      )}
      {(item.facets ?? []).length > 0 && (
        <dl className="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 text-sm">
          {[...new Set(item.facets!.map((f) => f.facet_name))].map((name) => (
            <div key={name} className="contents">
              <dt className="text-ink-3">{name}</dt>
              <dd>{item.facets!.filter((f) => f.facet_name === name).map((f) => f.name).join(', ')}</dd>
            </div>
          ))}
        </dl>
      )}
      {rulings.length > 0 && (
        <div>
          <h4 className="text-sm text-ink-3">Your rulings</h4>
          <ul>
            {rulings.map((d) => (
              <li key={d.id} className="flex items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 break-words">
                  {say(d)}
                </span>
                <Button variant="ghost" className="px-2 max-sm:h-11" disabled={decide.isPending} onClick={() => decide.mutate({ decision: 'clear', id: d.id, path: d.path, done: 'Ruling taken back' })}>
                  Take back
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <Button variant="outline" className="max-sm:h-11" onClick={() => openOverlay({ kind: 'file', ids: [item.id] })}>
        Change categories or facets
      </Button>
    </div>
  );
}
