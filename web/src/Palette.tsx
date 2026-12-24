/** Command palette (Cmd+K): Ask, Go to, Categories, Actions; slash commands when the input starts with "/". */
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Command as CommandMenu, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandShortcut } from '@/components/ui/command';
import { fileUnder, runAction } from './actions';
import { api, getCapabilities, queryClient, useLists, useSavedViews } from './api';
import { SORTS, VIEWS, X_API_SYNC_SOURCE, type View } from './constants';
import { ACTIONS } from './keymap';
import { currentSearch, getRouter, goQuery, goTo, isLibraryPath, setSearch } from './nav';
import { quoteValue } from './query';
import { closeOverlay, openOverlay, toast, toastError } from './store';
import { categoryToken, flattenCategories, showPath, taxonomyQuery } from './taxonomy';
import { Keys, Modal, useBindings } from './ui';

/** One row of the palette (the shadcn component is imported as `CommandMenu`). */
interface Command {
  section: string;
  label: string;
  detail?: string;
  keys?: string;
  count?: number | null;
  /** Text to put in the input instead of running: a slash command that still needs its argument. */
  complete?: string;
  run: () => void;
}

export async function startSync() {
  if (!getCapabilities().sync) return toast('Sync from the X API is not available on this server yet');
  try {
    const { status } = await api<{ status: string }>('/api/sync', { method: 'POST', body: { source: X_API_SYNC_SOURCE } });
    if (status === 'disabled') toast('X API sync is switched off. Turn it on in Settings first.', { error: true });
    else toast(status === 'running' ? 'A sync is already running' : 'Sync started');
    void queryClient.invalidateQueries({ queryKey: ['sync'] });
  } catch (error) {
    toastError(error);
  }
}

const SLASH: { name: string; arg?: string; help: string; run: (arg: string) => void }[] = [
  { name: '/file', arg: 'path', help: 'File the focused item or the selection under a category', run: (arg) => (arg ? void fileUnder(arg) : runAction('item.tag')) },
  { name: '/archive', help: 'Move the focused item or the selection to Archive', run: () => runAction('item.archive') },
  { name: '/view', arg: VIEWS.join(' | '), help: 'Change the layout', run: (arg) => (VIEWS.includes(arg as View) ? setSearch({ view: arg as View }) : toast(`Use /view ${VIEWS.join(', ')}`, { error: true })) },
  { name: '/sort', arg: SORTS.slice(1).map((s) => s.value).join(' | '), help: 'Change the order', run: (arg) => (arg ? setSearch({ sort: arg, page: undefined }) : toast('Use /sort posted, for example', { error: true })) },
  { name: '/save-view', arg: 'name', help: 'Save the current search as a view', run: (arg) => openOverlay({ kind: 'saveView', name: arg }) },
  { name: '/jev', arg: 'question', help: 'Check every item in the result against a yes/no question', run: (arg) => openOverlay({ kind: 'jev', question: arg }) },
  { name: '/sync', help: 'Fetch new bookmarks from the X API', run: () => void startSync() },
];

export function Palette({ scope, initial = '' }: { scope?: 'categories' | 'lists'; initial?: string }) {
  const [text, setText] = useState(initial);
  const categories = flattenCategories(useQuery(taxonomyQuery()).data?.categories ?? []);
  const views = useSavedViews();
  const lists = useLists();
  const bindings = useBindings();
  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const hit = (label: string) => words.every((w) => label.toLowerCase().includes(w));

  // Export opens the Import and export tab; "this search" carries the active query there.
  const searched = isLibraryPath() ? (currentSearch().q ?? '') : '';
  const exportTo = (q?: string) => () => void getRouter().navigate({ to: '/settings', search: { tab: 'data', q } });
  const exports: Command[] = [
    ...(searched ? [{ section: 'Actions', label: 'Export the current search', detail: searched, run: exportTo(searched) }] : []),
    { section: 'Actions', label: 'Export everything', detail: 'CSV, bookmarks HTML or JSON', run: exportTo() },
  ];

  let commands: Command[];
  if (text.startsWith('/') && !scope) {
    const [name, ...rest] = text.trim().split(/\s+/);
    const arg = rest.join(' ');
    commands = SLASH.filter((c) => c.name.startsWith(name)).map((c) => ({
      section: 'Commands',
      label: c.arg ? `${c.name} ‹${c.arg}›` : c.name,
      detail: c.help,
      // `/vi` + Enter completes the name first when the command takes an argument.
      complete: c.name !== name && c.arg ? `${c.name} ` : undefined,
      run: () => c.run(arg),
    }));
  } else {
    const categoryCommands: Command[] = categories.filter((c) => hit(c.path.join(' '))).map((c) => ({ section: 'Categories', label: showPath(c.path), count: c.node.count, run: () => goQuery(categoryToken(c.path)) }));
    const listCommands: Command[] = lists.filter((l) => hit(l.name)).map((l) => ({ section: 'Lists', label: l.name, count: l.count, run: () => goQuery(`list:${quoteValue(l.name)}`) }));
    if (scope === 'categories') commands = categoryCommands;
    else if (scope === 'lists') commands = listCommands;
    else {
      const go: Command[] = [
        ...ACTIONS.filter((a) => a.area === 'Go to' && a.id !== 'go.tag' && a.id !== 'go.list').map((a) => ({ section: 'Go to', label: a.label, keys: bindings[a.id], run: () => runAction(a.id) })),
        { section: 'Go to', label: 'Categories and facets', run: () => goTo('/taxonomy') },
        { section: 'Go to', label: 'Settings', run: () => goTo('/settings') },
        ...views.map((v) => ({ section: 'Go to', label: v.name, detail: 'Saved view', run: () => void getRouter().navigate({ to: '/', search: { q: v.query || undefined, ...(v.params ?? {}) } }) })),
      ].filter((c) => hit(c.label));
      commands = [
        ...(text.trim() ? [{ section: 'Ask', label: text.trim(), detail: 'Answer this from your library, with the items it used', run: () => void getRouter().navigate({ to: '/ask', search: { q: text.trim() } }) },
              { section: 'Search', label: text.trim(), detail: 'Search the library for these words', run: () => goQuery(text.trim()) }] : []),
        ...go,
        ...categoryCommands.slice(0, text.trim() ? 8 : 5),
        ...listCommands.slice(0, 5),
        ...ACTIONS.filter((a) => a.area !== 'Go to' && hit(a.label)).map((a) => ({ section: 'Actions', label: a.label, keys: bindings[a.id], run: () => runAction(a.id) })),
        ...exports.filter((c) => hit(c.label)),
      ];
    }
  }
  function execute(command: Command | undefined) {
    if (!command) return;
    if (command.complete) return setText(command.complete);
    // Close first: many commands open another overlay, or need the page's focus back.
    closeOverlay();
    command.run();
  }

  // The sections in the order their first command appears; each command keeps its place in `commands` as its value.
  const sections = [...new Set(commands.map((c) => c.section))];
  const label = scope === 'categories' ? 'Jump to a category' : scope === 'lists' ? 'Jump to a list' : 'Ask, jump or run a command';
  return (
    <Modal label="Command palette">
      {/* The list is already narrowed above (words in any order, slash commands), so cmdk's own filter is off.
          It gives the arrow keys, Ctrl+N/P, Enter, the active row and the combobox roles. */}
      <CommandMenu shouldFilter={false} loop label={label}>
        <CommandInput
          data-autofocus
          autoComplete="off"
          aria-label={label}
          placeholder={scope === 'categories' ? 'Jump to a category…' : scope === 'lists' ? 'Jump to a list…' : 'Ask, go to a view or category, run an action, or type / for commands'}
          value={text}
          onValueChange={setText}
        />
        <CommandList aria-label="Results">
          <CommandEmpty>{scope === 'lists' ? 'No lists yet.' : scope === 'categories' ? 'No category matches.' : 'Nothing matches.'}</CommandEmpty>
          {sections.map((section) => (
            <CommandGroup key={section} heading={section}>
              {commands.map((c, i) =>
                c.section !== section ? null : (
                  <CommandItem key={i} value={String(i)} onSelect={() => execute(c)}>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate">{c.label}</span>
                      {c.detail && <span className="block truncate text-xs text-ink-3">{c.detail}</span>}
                    </span>
                    {(c.count != null || c.keys) && (
                      <CommandShortcut>
                        {c.count?.toLocaleString()}
                        {c.keys && <Keys keys={c.keys} />}
                      </CommandShortcut>
                    )}
                  </CommandItem>
                ),
              )}
            </CommandGroup>
          ))}
        </CommandList>
      </CommandMenu>
    </Modal>
  );
}
