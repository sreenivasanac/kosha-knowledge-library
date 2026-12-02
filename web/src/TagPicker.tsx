/**
 * Tag picker (`t`, and `Shift+T` to remove). Type to search full paths; Enter
 * adds the highlighted tag; a path that does not exist is offered as "Create".
 * The item's current tags are listed first with their roles: with the box
 * empty, `1` / `2` make the highlighted tag primary / secondary and Backspace
 * removes it. (While there is text in the box, digits are just text, so tag
 * names may contain them.)
 */
import { Kbd } from '@/components/ui/kbd';
import { useQuery } from '@tanstack/react-query';
import { Plus, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command';
import { bulk, ensureTagPath } from './actions';
import { api, flattenTags, invalidateLibrary, tagsQuery, type Item, type ItemTag } from './api';
import { nextRole } from './edits';
import { closeOverlay, toastError, useStore } from './store';
import { Modal } from './ui';

type RowKind = 'current' | 'tag' | 'create';
interface PickerRow {
  kind: RowKind;
  tagId?: number;
  path: string;
  role?: ItemTag['role'];
  proposed?: boolean;
  count?: number;
  /** How many of the target items carry it (current rows, when several items are targeted). */
  on?: number;
  /** Its role on each target item that carries it (current rows). */
  roles?: ItemTag['role'][];
}

export function TagPicker({ mode, ids }: { mode: 'add' | 'remove'; ids: number[] }) {
  const tags = flattenTags(useQuery(tagsQuery).data ?? []).filter((t) => t.node.status !== 'rejected');
  const pageItems = useStore((s) => s.pageItems);
  // An item opened in the drawer may not be on the page; a single target is always read from the server.
  const detail = useQuery({ queryKey: ['item', ids[0]], queryFn: () => api<Item>(`/api/items/${ids[0]}`), enabled: ids.length === 1 }).data;
  const items = (ids.length === 1 ? [detail ?? pageItems.get(ids[0])] : ids.map((id) => pageItems.get(id))).filter((i): i is Item => !!i);
  const [text, setText] = useState('');
  // The active row, by its value (see `valueOf`); cmdk moves it with the arrow keys and the pointer.
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(false);
  // The tag just added stays highlighted among the current tags, so `1` / `2` can follow Enter directly.
  const [justAdded, setJustAdded] = useState<number | null>(null);

  const current = new Map<number, PickerRow>();
  for (const item of items)
    for (const t of item.tags) {
      const row = current.get(t.tag_id) ?? { kind: 'current' as const, tagId: t.tag_id, path: t.path.join('/'), role: t.role, proposed: t.status === 'proposed', on: 0, roles: [] };
      row.on = (row.on ?? 0) + 1;
      row.roles!.push(t.role);
      current.set(t.tag_id, row);
    }
  const needle = text.trim().toLowerCase();
  const matches = (path: string) => needle.split(/\s+/).every((word) => path.toLowerCase().includes(word));
  const currentRows = [...current.values()].filter((r) => matches(r.path));
  const tagRows: PickerRow[] = mode === 'remove' ? [] : tags.filter((t) => !current.has(t.id) && matches(t.path)).slice(0, 50).map((t) => ({ kind: 'tag', tagId: t.id, path: t.path, proposed: t.node.status === 'proposed', count: t.node.count }));
  const exists = tags.some((t) => t.path.toLowerCase() === needle);
  const rows: PickerRow[] = [...(needle ? [] : currentRows), ...tagRows, ...(needle ? currentRows : []), ...(mode === 'add' && needle && !exists ? [{ kind: 'create' as const, path: text.trim().replace(/\s*\/\s*/g, '/') }] : [])];
  const valueOf = (r: PickerRow) => (r.kind === 'create' ? 'create' : `${r.kind}-${r.tagId}`);
  const added = justAdded != null && rows.some((r) => r.kind === 'current' && r.tagId === justAdded) ? `current-${justAdded}` : null;
  // cmdk puts the active row back on the first one whenever the text changes (it is cleared after an add), so the
  // added tag is made active again after that, until the user moves or types.
  useEffect(() => {
    // In an effect on purpose: cmdk must first be given the row it chose, or its own state and this one drift apart.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (added && selected !== added) setSelected(added);
  }, [added, selected]);
  const row = rows.find((r) => valueOf(r) === selected);
  const n = ids.length;
  const many = n === 1 ? '' : ` ${n} items`;
  /** A current tag that only some of the targeted items carry: it can still be added to the rest. */
  const partial = (r: PickerRow) => mode === 'add' && r.kind === 'current' && (r.on ?? 0) < n;

  /** Runs one change, then keeps the picker open and ready for the next. */
  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    try {
      await work();
      setText('');
    } catch (error) {
      toastError(error);
    }
    invalidateLibrary();
    setBusy(false);
  }
  const add = (r: PickerRow) =>
    run(async () => {
      const tagId = r.kind === 'create' ? await ensureTagPath(r.path) : r.tagId!;
      await bulk(ids, { add_tag_ids: [tagId] }, `Tagged${many || ' item'} #${r.path}`);
      setJustAdded(tagId);
    });
  const remove = (r: PickerRow) => run(() => bulk(ids, { remove_tag_ids: [r.tagId!] }, `Removed #${r.path}${many && ` from${many}`}`));
  // The role endpoint works per item; pressing the key again turns the role back to "other" (when every target has it: see `nextRole`).
  const setRole = (r: PickerRow, role: 'primary' | 'secondary') =>
    run(async () => {
      const tagId = r.kind === 'create' ? await ensureTagPath(r.path) : r.tagId!;
      const to = nextRole(r.roles ?? [], n, role);
      for (const id of ids) await api(`/api/items/${id}/tags/${tagId}`, { method: 'PUT', body: { role: to } });
    });

  function onKeyDown(e: React.KeyboardEvent) {
    // Moving is cmdk's (arrow keys, Ctrl+N/P); it only has to stop holding the row on the tag just added.
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || (e.ctrlKey && (e.key === 'n' || e.key === 'p'))) setJustAdded(null);
    // Enter is handled here, not by cmdk: it depends on Shift and on the kind of row.
    else if (e.key === 'Enter' && (!row || busy)) e.preventDefault();
    else if (!row || busy) return;
    else if (e.key === 'Enter') {
      e.preventDefault();
      void (mode === 'remove' || (row.kind === 'current' && e.shiftKey) ? remove(row) : row.kind === 'current' && !partial(row) ? closeOverlay() : add(row));
    }
    else if (!text && (e.key === '1' || e.key === '2')) {
      e.preventDefault();
      void setRole(row, e.key === '1' ? 'primary' : 'secondary');
    }
    else if (!text && e.key === 'Backspace' && row.kind === 'current') {
      e.preventDefault();
      void remove(row);
    }
  }

  const label = mode === 'add' ? `Tag${many || ' this item'}` : `Remove a tag from${many || ' this item'}`;
  return (
    <Modal label={mode === 'add' ? 'Add a tag' : 'Remove a tag'}>
      {/* The rows are worked out above (current tags first, then matches, then "Create"), so cmdk's own filter is off. */}
      <Command shouldFilter={false} loop label={label} value={selected} onValueChange={setSelected}>
        <div className="px-4 pt-3 text-sm font-semibold">{label}</div>
        <CommandInput data-autofocus autoComplete="off" aria-label={label} placeholder={mode === 'add' ? 'Type a tag, or a new path like ai/agents' : 'Type to find one of its tags'} value={text} onValueChange={(v) => (setText(v), setJustAdded(null))} onKeyDown={onKeyDown} />
        <CommandList aria-label="Tags" className="max-h-[46vh]">
          <CommandEmpty>{mode === 'remove' ? 'No tag on the selection matches.' : 'No tags yet. Type a name to create the first one.'}</CommandEmpty>
          <CommandGroup>
            {rows.map((r) => (
              <CommandItem key={valueOf(r)} value={valueOf(r)} // Capture phase: cmdk sets its own onPointerMove on the item and would replace a plain one.
              onPointerMoveCapture={() => justAdded != null && setJustAdded(null)} onSelect={() => !busy && void (r.kind === 'current' && !partial(r) ? (mode === 'remove' ? remove(r) : undefined) : add(r))}>
                {r.kind === 'create' ? (
                  <>
                    <Plus aria-hidden className="text-primary" />
                    <span>
                      Create <strong className="font-semibold">#{r.path}</strong>
                      {r.path.includes('/') && <span className="text-ink-3"> (with any missing levels)</span>}
                    </span>
                  </>
                ) : (
                  <>
                    <span className={`min-w-0 flex-1 truncate ${r.proposed ? 'italic text-ink-2' : ''}`}>
                      {r.path.split('/').join(' › ')}
                      {r.proposed && ' (proposed)'}
                    </span>
                    {r.kind === 'current' ? (
                      <>
                        {n > 1 && <span className="text-xs text-ink-3">on {r.on} of {n}{partial(r) && valueOf(r) === selected && ' · Enter adds it to the rest'}</span>}
                        <span className={`rounded px-1.5 py-px text-xs font-medium ${r.role === 'primary' ? 'bg-primary text-surface' : r.role === 'secondary' ? 'border border-primary text-primary' : 'bg-sunken text-ink-2'}`}>{new Set(r.roles).size > 1 ? 'mixed' : n > 1 && r.role === 'other' ? 'on' : r.role}</span>
                        <button aria-label={`Remove ${r.path}`} title="Remove (Backspace)" disabled={busy} className="grid h-6 w-6 place-items-center rounded text-ink-3 hover:bg-sunken hover:text-danger" onClick={(e) => (e.stopPropagation(), void remove(r))}>
                          <X size={13} />
                        </button>
                      </>
                    ) : (
                      <span className="text-xs tabular-nums text-ink-3">{r.count?.toLocaleString()}</span>
                    )}
                  </>
                )}
              </CommandItem>
            ))}
          </CommandGroup>
        </CommandList>
      </Command>
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line px-3 py-2 text-xs text-ink-3">
        <span>
          <Kbd>Enter</Kbd> {mode === 'add' ? 'add' : 'remove'}
        </span>
        <span>
          <Kbd>1</Kbd> primary
        </span>
        <span>
          <Kbd>2</Kbd> secondary
        </span>
        <span>
          <Kbd>⌫</Kbd> remove (box empty)
        </span>
        <span>
          <Kbd>Esc</Kbd> done
        </span>
      </p>
    </Modal>
  );
}
