/** The picker behind `t`: search categories and facet values, and tick what applies to the item (or the selection). */
import { useQuery } from '@tanstack/react-query';
import { Check, Pin } from 'lucide-react';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command';
import { Kbd } from '@/components/ui/kbd';
import { Skeleton } from '@/components/ui/skeleton';
import { cn } from '@/lib/utils';
import { change } from './actions';
import { api, type Item } from './api';
import { closeOverlay } from './store';
import { flattenCategories, showPath, taxonomyQuery } from './taxonomy';
import { ErrorNote, IS_MAC, Modal } from './ui';

type Role = 'primary' | 'secondary';
interface Ticked {
  roles: ReadonlyMap<number, Role>;
  values: ReadonlySet<string>;
}
/** What a post is filed under now. A selection of several starts empty: the picker adds to each item. */
const filingOf = (item?: Item): Ticked => ({
  roles: new Map((item?.categories ?? []).map((c) => [c.category_id, c.role === 'primary' ? 'primary' : 'secondary'])),
  values: new Set((item?.facets ?? []).map((f) => `${f.facet}/${f.value}`)),
});

export function CategoryFacetPicker({ ids }: { ids: number[] }) {
  const query = useQuery(taxonomyQuery());
  const taxonomy = query.data;
  const single = ids.length === 1;
  // Saving replaces a post's whole filing, so it starts from what the server has now: the list's copy may be older than its last filing.
  const current = useQuery({ queryKey: ['item', ids[0], 'filing'], queryFn: () => api<Item>(`/api/items/${ids[0]}`), enabled: single, gcTime: 0 });
  const loaded = !single || !!current.data;
  // What the picker will save; null until something is ticked or unticked.
  const [edited, setEdited] = useState<Ticked | null>(null);
  const { roles, values } = edited ?? filingOf(current.data);
  const setRoles = (next: Ticked['roles']) => setEdited({ roles: next, values });
  const setValues = (next: Ticked['values']) => setEdited({ roles, values: next });
  const [text, setText] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const max = taxonomy?.max_categories ?? 2;

  function file(id: number, name: string) {
    const next = new Map(roles);
    setNote('');
    if (next.delete(id)) {
      // The main category went: the other one takes its place.
      const [rest] = next.keys();
      if (rest != null && ![...next.values()].includes('primary')) next.set(rest, 'primary');
      return setRoles(next);
    }
    if (next.size >= max) return setNote(`A post has at most ${max} categories. Untick one to add ${name}.`);
    next.set(id, next.size ? 'secondary' : 'primary');
    setRoles(next);
  }
  function makeMain(id: number) {
    setRoles(new Map([...roles.keys()].map((k) => [k, k === id ? 'primary' : 'secondary'])));
  }
  function tick(facet: string, value: string, single: boolean) {
    const key = `${facet}/${value}`;
    const next = new Set(values);
    if (!next.delete(key)) {
      // A one-value facet: the new value replaces the old one.
      if (single) for (const k of next) if (k.startsWith(`${facet}/`)) next.delete(k);
      next.add(key);
    }
    setValues(next);
  }

  // One post: what is ticked is the whole answer. Several: it is added to what each already has.
  const ready = !!taxonomy && loaded && !saving && (single || roles.size + values.size > 0);
  async function save() {
    if (!ready) return;
    setSaving(true);
    const facets = taxonomy.facets.flatMap((f) => f.values.filter((v) => values.has(`${f.slug}/${v.slug}`)).map((v) => v.id));
    const body = { ids, categories: [...roles].map(([id, role]) => ({ id, role })), facets, replace: single };
    const done = await change('/api/items/filing', body, single ? 'Saved' : `Filed ${ids.length.toLocaleString()} posts`);
    // A refusal keeps the picker open with everything still ticked.
    if (done) closeOverlay();
    else setSaving(false);
  }

  const label = single ? 'File this post' : `File ${ids.length.toLocaleString()} posts`;
  const all = loaded ? flattenCategories(taxonomy?.categories ?? []) : [];
  // Ticked ones first, so what applies now is in view without scrolling.
  const rows = [...all.filter((c) => roles.has(c.id)), ...all.filter((c) => !roles.has(c.id))];
  const box = (on: boolean) => (
    <span aria-hidden className={cn('grid size-4 shrink-0 place-items-center rounded-sm border', on ? 'border-primary bg-primary' : 'border-ink-3')}>
      {on && <Check className="size-3! text-surface!" />}
    </span>
  );
  return (
    <Modal label={label}>
      <Command loop label={label} onKeyDown={(e) => e.key === 'Enter' && (e.metaKey || e.ctrlKey) && (e.preventDefault(), void save())}>
        <h2 className="px-4 pt-3 font-semibold">{label}</h2>
        <CommandInput data-autofocus autoComplete="off" aria-label="Search categories and facets" placeholder="Search categories and facets" value={text} onValueChange={setText} />
        <CommandList className="max-h-[52dvh]">
          {current.error && !loaded ? (
            <div className="p-3">
              <ErrorNote error={current.error} retry={() => void current.refetch()} />
            </div>
          ) : query.isPending || !loaded ? (
            <Skeleton className="m-3 h-48" />
          ) : (
            <CommandEmpty>Nothing called “{text}”. New ones are made on the page Categories and facets.</CommandEmpty>
          )}
          <CommandGroup heading="Category">
            {rows.map((c) => {
              const role = roles.get(c.id);
              return (
                <CommandItem key={c.id} value={c.path.join(' ')} onSelect={() => file(c.id, c.node.name)} className="max-sm:min-h-11 [&>svg:last-child]:hidden">
                  {box(!!role)}
                  <span className="min-w-0 flex-1 truncate" title={c.node.description}>
                    {c.path.length > 1 && <span className="text-ink-3">{showPath(c.path.slice(0, -1))} › </span>}
                    {c.node.name}
                  </span>
                  {role === 'primary' ? (
                    <span className="shrink-0 text-xs font-medium text-primary">Main</span>
                  ) : role === 'secondary' ? (
                    <Button variant="outline" size="xs" className="max-sm:h-11" onClick={(e) => (e.stopPropagation(), makeMain(c.id))}>
                      Make main
                    </Button>
                  ) : (
                    <span className="shrink-0 text-xs tabular-nums text-ink-3">{c.node.count.toLocaleString()}</span>
                  )}
                </CommandItem>
              );
            })}
          </CommandGroup>
          {loaded && taxonomy?.facets.map((f) => (
            <CommandGroup key={f.id} heading={f.selection === 'single' ? `${f.name} (one)` : f.name}>
              {f.values.map((v) => (
                <CommandItem key={v.id} value={`${f.name} ${v.name}`} onSelect={() => tick(f.slug, v.slug, f.selection === 'single')} className="max-sm:min-h-11 [&>svg:last-child]:hidden">
                  {box(values.has(`${f.slug}/${v.slug}`))}
                  <span className="min-w-0 flex-1 truncate" title={v.description}>
                    {v.name}
                  </span>
                  <span className="shrink-0 text-xs tabular-nums text-ink-3">{v.count.toLocaleString()}</span>
                </CommandItem>
              ))}
            </CommandGroup>
          ))}
        </CommandList>
      </Command>
      <footer className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-3">
        <p role="status" className={cn('flex min-w-0 flex-1 items-center gap-1.5 text-sm max-sm:basis-full', note ? 'text-danger' : 'text-ink-2')}>
          {note || (
            <>
              <Pin size={13} aria-hidden className="shrink-0 text-ink-3" /> What you tick is pinned; runs do not move it.
            </>
          )}
        </p>
        <Button variant="outline" className="h-9 max-sm:h-11 max-sm:flex-1" onClick={closeOverlay}>
          Cancel
        </Button>
        <Button className="h-9 max-sm:h-11 max-sm:flex-1" disabled={!ready} onClick={() => void save()}>
          {saving ? 'Saving…' : 'Save'} <Kbd className="border-primary-foreground/40 bg-transparent text-primary-foreground max-sm:hidden">{IS_MAC ? '⌘↵' : 'Ctrl ↵'}</Kbd>
        </Button>
      </footer>
    </Modal>
  );
}
