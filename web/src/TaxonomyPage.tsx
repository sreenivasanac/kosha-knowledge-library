/** /taxonomy: categories (a tree) and facets (flat lists of values), each with a definition the classifier reads. */
import { useQuery } from '@tanstack/react-query';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { ChevronLeft, ChevronRight, Plus, Trash2 } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { AlertDialogDescription } from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { cn } from '@/lib/utils';
import { api, invalidateLibrary } from './api';
import { CATEGORY_COLORS } from './constants';
import { goQuery, type TaxonomySearch } from './nav';
import { PageHeader } from './PageHeader';
import { closeOverlay, openOverlay, toast, toastError } from './store';
import { categoryToken, flattenCategories, showPath, taxonomyQuery, type Facet, type FlatCategory } from './taxonomy';
import { ErrorNote, Modal, Toggle, useAction } from './ui';

const FIELD = 'grid gap-1 text-sm font-medium';
const TALL = 'max-sm:h-11';

/** Where a category can go: anywhere but inside itself. */
const outsideOf = (c: FlatCategory | undefined, all: FlatCategory[]) => (c ? all.filter((o) => !c.path.every((p, i) => o.path[i] === p)) : all);

function Description({ value, onChange, missing, id }: { value: string; onChange: (v: string) => void; missing: boolean; id: string }) {
  return (
    <div className={FIELD}>
      <label htmlFor={id}>Definition</label>
      <Textarea id={id} rows={2} required aria-invalid={missing || undefined} aria-describedby={`${id}-help`} className="w-full" value={value} onChange={(e) => onChange(e.target.value)} />
      <span id={`${id}-help`} className={cn('font-normal', missing ? 'text-danger' : 'text-ink-3')}>
        {missing ? 'Write one line. The classifier files posts by this definition.' : 'One line. The classifier files posts by it.'}
      </span>
    </div>
  );
}

function CategoryForm({ c, all, onDone }: { c?: FlatCategory; all: FlatCategory[]; onDone: () => void }) {
  const parentOf = c ? (all.find((o) => o.id === c.node.parent_id)?.id ?? '') : '';
  const [name, setName] = useState(c?.node.name ?? '');
  const [description, setDescription] = useState(c?.node.description ?? '');
  const [parent, setParent] = useState<number | ''>(parentOf);
  const [scorable, setScorable] = useState(c?.node.scorable ?? true);
  const [color, setColor] = useState(c?.node.color ?? null);
  const [touched, setTouched] = useState(false);
  const { run, busy, error } = useAction();
  const options = outsideOf(c, all);
  const changed = !c || name !== c.node.name || description !== c.node.description || parent !== parentOf || scorable !== c.node.scorable || color !== c.node.color;
  const missing = (touched || !!c) && !description.trim();
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        setTouched(true);
        if (!description.trim() || !name.trim()) return;
        void run(() => api(`/api/taxonomy/categories${c ? `/${c.id}` : ''}`, { method: c ? 'PATCH' : 'POST', body: { name: name.trim(), description: description.trim(), parent_id: parent || null, scorable, color } }).then(invalidateLibrary), c ? 'Saved' : `Created ${name.trim()}`).then(() => !c && onDone());
      }}
    >
      <label className={FIELD}>
        Name
        <Input required className={TALL} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <Description id="category-definition" value={description} onChange={setDescription} missing={missing} />
      <label className={FIELD}>
        Inside
        <NativeSelect className="w-full max-sm:[&>select]:h-11" value={parent} onChange={(e) => setParent(e.target.value ? Number(e.target.value) : '')}>
          <NativeSelectOption value="">Top level</NativeSelectOption>
          {options.map((o) => (
            <NativeSelectOption key={o.id} value={o.id}>
              {showPath(o.path)}
            </NativeSelectOption>
          ))}
        </NativeSelect>
      </label>
      <div className={FIELD}>
        <span id="category-colour">Colour</span>
        <div role="radiogroup" aria-labelledby="category-colour" className="flex flex-wrap gap-2 max-sm:gap-1">
          {CATEGORY_COLORS.map((v) => (
            <button key={v} type="button" role="radio" aria-checked={color === v} aria-label={v} onClick={() => setColor(v)} className="grid size-8 place-items-center rounded-full max-sm:size-11">
              <span className={cn('size-6 rounded-full', color === v && 'ring-2 ring-ink ring-offset-2 ring-offset-surface')} style={{ background: v }} />
            </button>
          ))}
        </div>
      </div>
      <Toggle label="Let runs file posts here" help="Off: only you and your agent can." checked={scorable} onChange={setScorable} />
      {error != null && <ErrorNote error={error} />}
      <div className="flex gap-2">
        <Button type="submit" className="h-9 max-sm:h-11 max-sm:flex-1" disabled={busy || !changed || !name.trim() || (!!c && !description.trim())}>
          {busy ? 'Saving…' : c ? 'Save changes' : 'Create category'}
        </Button>
        {!c && (
          <Button variant="ghost" className="h-9 max-sm:h-11" onClick={onDone}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}

/** Delete or merge: the same question, where its posts go. */
export function DeleteCategoryDialog({ id }: { id: number }) {
  const all = flattenCategories(useQuery(taxonomyQuery()).data?.categories ?? []);
  const c = all.find((o) => o.id === id);
  const [into, setInto] = useState<string>('');
  const { run, busy, error } = useAction();
  if (!c) return null;
  const target = all.find((o) => String(o.id) === into);
  const children = flattenCategories(c.node.children).length;
  const title = `Delete ${showPath(c.path)}?`;
  return (
    <Modal alert label={title} className="w-[min(30rem,calc(100vw-1.5rem))]">
      <div className="space-y-3 overflow-y-auto px-5 py-4">
        <h2 className="break-words text-lg font-semibold">{title}</h2>
        <AlertDialogDescription className="text-ink-2">
          {children > 0 && `The ${children} ${children === 1 ? 'category' : 'categories'} inside it ${children === 1 ? 'goes' : 'go'} too. `}
          {c.node.count === 0 ? 'No posts are filed here.' : 'No post is deleted.'}
        </AlertDialogDescription>
        {c.node.count > 0 && (
          <label className={FIELD}>
            Move its {c.node.count.toLocaleString()} posts to
            <NativeSelect data-autofocus className="w-full max-sm:[&>select]:h-11" value={into} onChange={(e) => setInto(e.target.value)}>
              <NativeSelectOption value="">Uncategorized</NativeSelectOption>
              {outsideOf(c, all).map((o) => (
                <NativeSelectOption key={o.id} value={o.id}>
                  {showPath(o.path)}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </label>
        )}
        {error != null && <ErrorNote error={error} />}
      </div>
      <footer className="flex justify-end gap-2 border-t border-line px-5 py-3">
        <Button variant="outline" className="h-9 max-sm:h-11 max-sm:flex-1" onClick={closeOverlay}>
          Cancel
        </Button>
        <Button variant="destructive" className="h-9 max-sm:h-11 max-sm:flex-1" disabled={busy} onClick={() => void run(() => api(`/api/taxonomy/categories/${id}${target ? `?redirect_stable_id=${target.node.stable_id}` : ''}`, { method: 'DELETE' }).then(() => (closeOverlay(), invalidateLibrary())), 'Deleted')}>
          {target ? 'Move and delete' : 'Delete'}
        </Button>
      </footer>
    </Modal>
  );
}

function FacetForm({ f, onDone }: { f?: Facet; onDone: () => void }) {
  const [name, setName] = useState(f?.name ?? '');
  const [description, setDescription] = useState(f?.description ?? '');
  const [selection, setSelection] = useState(f?.selection ?? 'multi');
  const [values, setValues] = useState(() => (f?.values ?? []).map((v) => ({ id: v.id as number | undefined, key: v.slug, name: v.name, description: v.description, count: v.count })));
  const [touched, setTouched] = useState(false);
  const { run, busy, error } = useAction();
  const before = JSON.stringify([f?.name ?? '', f?.description ?? '', f?.selection ?? 'multi', (f?.values ?? []).map((v) => [v.name, v.description])]);
  const changed = JSON.stringify([name, description, selection, values.map((v) => [v.name, v.description])]) !== before;
  const edit = (i: number, patch: { name?: string; description?: string }) => setValues(values.map((v, at) => (at === i ? { ...v, ...patch } : v)));
  const missingValue = values.some((v) => !v.name.trim() || !v.description.trim());
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        setTouched(true);
        if (!name.trim() || !description.trim() || missingValue) return;
        void run(() => api(`/api/taxonomy/facets${f ? `/${f.id}` : ''}`, { method: f ? 'PATCH' : 'POST', body: { name: name.trim(), description: description.trim(), selection, values: values.map(({ id, name, description }) => ({ id, name: name.trim(), description: description.trim() })) } }).then(invalidateLibrary), f ? 'Saved' : `Created ${name}`).then(() => !f && onDone());
      }}
    >
      <label className={FIELD}>
        Name
        <Input required className={TALL} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <Description id="facet-definition" value={description} onChange={setDescription} missing={touched && !description.trim()} />
      <div className={FIELD}>
        <span id="facet-selection">Values on one post</span>
        <ToggleGroup aria-labelledby="facet-selection" variant="outline" spacing={0} value={[selection]} onValueChange={(v) => v[0] && setSelection(v[0] as 'single' | 'multi')}>
          <ToggleGroupItem value="multi" className="px-3! aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">Several</ToggleGroupItem>
          <ToggleGroupItem value="single" className="px-3! aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">Only one</ToggleGroupItem>
        </ToggleGroup>
      </div>
      <fieldset>
        <legend className="mb-1 text-sm font-medium">Values</legend>
        <ul className="divide-y divide-line border-y border-line">
          {values.map((v, i) => (
            // The narrow form stacks a value's name over its definition; the bin stays beside the name.
            <li key={v.key} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 py-2 sm:grid-cols-[9rem_minmax(0,1fr)_auto]">
              <Input aria-label="Value name" placeholder="Name" className={TALL} value={v.name} onChange={(e) => edit(i, { name: e.target.value })} />
              <Input aria-label={`Definition of ${v.name || 'the new value'}`} placeholder="Definition" aria-invalid={(touched && !v.description.trim()) || undefined} className={cn(TALL, 'max-sm:order-last max-sm:col-span-2')} value={v.description} onChange={(e) => edit(i, { description: e.target.value })} />
              <Button variant="ghost" size="icon" className="max-sm:size-11" aria-label={`Delete ${v.name || 'the new value'}`} title={v.count ? `Delete; ${v.count.toLocaleString()} posts lose it` : 'Delete'} onClick={() => setValues(values.filter((_, at) => at !== i))}>
                <Trash2 size={15} />
              </Button>
            </li>
          ))}
        </ul>
        <Button variant="ghost" className="mt-1.5 px-2 max-sm:h-11" onClick={() => setValues([...values, { id: undefined, key: crypto.randomUUID(), name: '', description: '', count: 0 }])}>
          <Plus /> Add a value
        </Button>
        {touched && missingValue && <p role="alert" className="text-sm text-danger">Every value needs a name and a definition.</p>}
      </fieldset>
      {error != null && <ErrorNote error={error} />}
      <div className="flex gap-2">
        <Button type="submit" className="h-9 max-sm:h-11 max-sm:flex-1" disabled={busy || !changed || !name.trim()}>
          {busy ? 'Saving…' : f ? 'Save changes' : 'Create facet'}
        </Button>
        {!f && (
          <Button variant="ghost" className="h-9 max-sm:h-11" onClick={onDone}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}

export function TaxonomyPage() {
  const navigate = useNavigate();
  const { tab, open } = useSearch({ from: '/app/taxonomy' });
  const go = (patch: TaxonomySearch) => void navigate({ to: '/taxonomy', search: { tab, ...patch } });
  const query = useQuery(taxonomyQuery());
  const [filter, setFilter] = useState('');
  const facets = query.data?.facets ?? [];
  const all = flattenCategories(query.data?.categories ?? []);
  const isFacets = tab === 'facets';
  const shown = all.filter((c) => showPath(c.path).toLowerCase().includes(filter.toLowerCase()));
  const category = all.find((c) => c.id === open);
  const facet = facets.find((f) => f.id === open);
  const empty = isFacets ? facets.length === 0 : all.length === 0;
  const close = () => go({});

  /** One column wide, a row leads to another screen. */
  const opens = <ChevronRight size={16} aria-hidden className="shrink-0 text-ink-3 @min-[45rem]:hidden" />;
  const pane = (title: string, body: ReactNode, action?: ReactNode) => (
    <section aria-label={title} className="rounded-lg border border-line bg-surface p-4">
      <Button variant="ghost" className="-ml-2 mb-1 h-11 px-2 @min-[45rem]:hidden" onClick={close}>
        <ChevronLeft size={16} /> {isFacets ? 'All facets' : 'All categories'}
      </Button>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <h2 className="min-w-0 break-words font-semibold">{title}</h2>
        {action}
      </div>
      {body}
    </section>
  );

  return (
    <div className="px-3 py-4 sm:px-5 @container">
      <PageHeader title="Categories and facets" />
      <div className="mb-4 flex max-w-[57rem] flex-wrap items-center justify-between gap-2">
        <ToggleGroup aria-label="Show" value={[isFacets ? 'facets' : 'categories']} onValueChange={(v) => v[0] && go({ tab: v[0] === 'facets' ? 'facets' : undefined })} spacing={1}>
          <ToggleGroupItem value="categories" className="text-ink-2 aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">Categories</ToggleGroupItem>
          <ToggleGroupItem value="facets" className="text-ink-2 aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">Facets</ToggleGroupItem>
        </ToggleGroup>
        {!empty && !query.isPending && !query.error && open !== 'new' && (
          <Button variant="outline" className="max-sm:h-11" onClick={() => go({ open: 'new' })}>
            <Plus /> {isFacets ? 'New facet' : 'New category'}
          </Button>
        )}
      </div>

      {query.isPending ? (
        <div className="grid grid-cols-1 gap-4 @min-[45rem]:grid-cols-[minmax(17rem,26rem)_minmax(20rem,30rem)]" aria-busy="true" aria-label="Loading">
          <Skeleton className="h-[28rem] rounded-lg" />
          <Skeleton className="h-[28rem] rounded-lg @max-[45rem]:hidden" />
        </div>
      ) : query.error ? (
        <ErrorNote error={query.error} retry={() => void query.refetch()} />
      ) : empty && open !== 'new' ? (
        <div className="max-w-[57rem] rounded-lg border border-dashed border-line px-6 py-12 text-center">
          <p className="font-semibold">{isFacets ? 'No facets yet' : 'No categories yet'}</p>
          <p className="mx-auto mt-1 max-w-md text-sm text-ink-2">{isFacets ? 'A facet cuts across categories: the project a post is for, or its format.' : 'Make the first one here, or ask your agent to organize the library.'}</p>
          <Button className="mt-4 h-9 max-sm:h-11" onClick={() => go({ open: 'new' })}>
            {isFacets ? 'New facet' : 'New category'}
          </Button>
        </div>
      ) : (
        <div className="grid grid-cols-1 items-start gap-4 @min-[45rem]:grid-cols-[minmax(17rem,26rem)_minmax(20rem,30rem)]">
          <div className={cn('rounded-lg border border-line bg-surface', open != null && '@max-[45rem]:hidden')}>
            {isFacets ? (
              <ul aria-label="Facets" className="divide-y divide-line">
                {facets.map((f) => (
                  <li key={f.id}>
                    <button aria-current={f.id === open || undefined} onClick={() => go({ open: f.id })} className={cn('flex w-full items-center gap-2 px-4 py-2.5 text-left text-sm', f.id === open ? 'bg-accent' : 'hover:bg-sunken/60')}>
                      <span className="min-w-0 flex-1">
                        <span className="flex justify-between gap-3">
                          <span className={cn('min-w-0 truncate font-medium', f.id === open && 'text-primary')}>{f.name}</span>
                          {f.selection === 'single' && <span className="shrink-0 text-ink-2">Only one per post</span>}
                        </span>
                        <span className="line-clamp-2 text-ink-2">{f.values.map((v) => v.name).join(', ')}</span>
                      </span>
                      {opens}
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <>
                {all.length > 8 && <Input aria-label="Filter categories" placeholder="Filter categories" className="m-2 w-[calc(100%-1rem)] max-sm:h-11" value={filter} onChange={(e) => setFilter(e.target.value)} />}
                <ul aria-label="Categories" className="max-h-[70dvh] overflow-y-auto pb-2 @max-[45rem]:max-h-none">
                  {shown.length === 0 && <li className="px-4 py-2 text-sm text-ink-2">No category matches.</li>}
                  {shown.map((c) => (
                    <li key={c.id}>
                      <button aria-current={c.id === open || undefined} title={c.node.description} onClick={() => go({ open: c.id })} style={{ paddingLeft: 12 + (filter ? 0 : c.depth * 18) }} className={cn('flex w-full items-center gap-2 py-1 pr-3 text-left text-sm max-lg:min-h-11', c.id === open ? 'bg-accent text-primary' : 'hover:bg-sunken')}>
                        <span aria-hidden className="size-2 shrink-0 rounded-full" style={{ background: c.node.color ?? 'var(--ink-3)' }} />
                        <span className="min-w-0 flex-1 truncate">{filter ? showPath(c.path) : c.node.name}</span>
                        {!c.node.scorable && <span className="shrink-0 text-xs text-ink-2">By hand only</span>}
                        <span className="min-w-10 shrink-0 text-right text-xs tabular-nums text-ink-3">{c.node.count.toLocaleString()}</span>
                        {opens}
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
          {open === 'new' ? (
            pane(isFacets ? 'New facet' : 'New category', isFacets ? <FacetForm key="new" onDone={close} /> : <CategoryForm key="new" all={all} onDone={close} />)
          ) : category && !isFacets ? (
            pane(
              showPath(category.path),
              <>
                <CategoryForm key={category.id} c={category} all={all} onDone={close} />
                <div className="mt-5 border-t border-line pt-4">
                  <Button variant="destructive" className="max-sm:h-11" onClick={() => openOverlay({ kind: 'deleteCategory', id: category.id })}>
                    Delete or merge…
                  </Button>
                </div>
              </>,
              <button className="shrink-0 text-sm text-primary hover:underline max-sm:min-h-11" onClick={() => goQuery(categoryToken(category.path))}>
                Show its {category.node.count.toLocaleString()} posts
              </button>,
            )
          ) : facet && isFacets ? (
            pane(
              facet.name,
              <>
                <FacetForm key={`${facet.id} ${facet.values.map((v) => v.id)}`} f={facet} onDone={close} />
                <div className="mt-5 border-t border-line pt-4">
                  <Button
                    variant="destructive"
                    className="max-sm:h-11"
                    onClick={() =>
                      openOverlay({
                        kind: 'confirm',
                        danger: true,
                        title: `Delete the facet ${facet.name}?`,
                        body: 'Its values come off every post that has them. No post is deleted.',
                        action: 'Delete facet',
                        run: () => api(`/api/taxonomy/facets/${facet.id}`, { method: 'DELETE' }).then(() => (toast(`Deleted ${facet.name}`), close(), invalidateLibrary()), toastError),
                      })
                    }
                  >
                    Delete facet…
                  </Button>
                </div>
              </>,
            )
          ) : (
            <p className="rounded-lg border border-dashed border-line px-6 py-10 text-center text-sm text-ink-2 @max-[45rem]:hidden">{isFacets ? 'Choose a facet to edit it.' : 'Choose a category to edit it.'}</p>
          )}
        </div>
      )}
    </div>
  );
}
