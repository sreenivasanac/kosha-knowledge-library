/** Reader drawer: one item in full (or its thread), with note, tags, media text and metadata. The list stays visible behind it. */
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { useQuery } from '@tanstack/react-query';
import { Archive, ArchiveRestore, ChevronDown, ChevronUp, CircleCheck, ExternalLink, RefreshCw, Star, Tag, X } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { serialSaver } from './edits';
import { bulk, runAction, setArchived } from './actions';
import { api, invalidateLibrary, useCapabilities, useWhyUnavailable, type Item, type Media } from './api';
import { MEDIA_TEXT_POLL_MS, TRANSCRIPT_MAX_MINUTES } from './constants';
import { fullDate } from './format';
import { Engagement, ItemFull, SourceIcon, TagRow } from './ItemCard';
import { setSearch } from './nav';
import { getState, openOverlay, toastError, useStore } from './store';
import { languageName, summaryParts } from './text';
import { ErrorNote, Hint, useHint } from './ui';

/** The last `n` press the note field answered (see `noteFocus` in the store). */
let noteFocusHandled = 0;

function NoteEditor({ item }: { item: Item }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState(item.note ?? '');
  const noteFocus = useStore((s) => s.noteFocus);
  const hint = useHint();
  // `n` asks for the caret here, once per press: moving on to another item must not pull the caret back in.
  useEffect(() => {
    if (noteFocus === noteFocusHandled) return;
    noteFocusHandled = noteFocus;
    ref.current?.focus();
  }, [noteFocus]);

  // Compared with the last note sent, and sent in order: a change made back while a save is still on its way is saved too.
  const [saver] = useState(() =>
    serialSaver(item.note ?? '', (note) => api(`/api/items/${item.id}`, { method: 'PATCH', body: { note: note || null } }).then(invalidateLibrary, toastError)),
  );
  const save = () => void saver(text.trim());
  return (
    <Textarea
      ref={ref}
      aria-label="Note"
      title={hint('Edit note', 'item.note')}
      placeholder="Add a note. It is saved when you leave the field."
      rows={3}
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={save}
      onKeyDown={(e) => (e.metaKey || e.ctrlKey) && e.key === 'Enter' && e.currentTarget.blur()}
      className="w-full resize-y"
    />
  );
}

/** What a click must not land on to count as a click on empty space: these do their own job. */
const INTERACTIVE = 'a, button, input, select, textarea, label, summary, video, audio, [role="button"], [contenteditable="true"]';

/** True while the text of one of the item's media files is being made (see `GET /api/media-text/status` for `queued`). */
const textPending = (item: Item | undefined) => !!item?.media.some((m) => m.extract_status === 'queued');

/** What a media file is about, then (for a recording) what was said, folded away. */
function MediaText({ m }: { m: Media }) {
  const transcript = m.extract_kind === 'transcript' ? m.extract_text : null;
  const summary = m.extract_summary ?? (transcript ? null : m.extract_text);
  const parts = summary ? summaryParts(summary) : null;
  return (
    <>
      {parts && (
        <div className="mt-2 space-y-1">
          {parts.title && <p className="font-medium text-ink">{parts.title}</p>}
          <p className="whitespace-pre-wrap text-ink">{parts.gist}</p>
          {parts.terms.length > 0 && (
            <ul aria-label="Key terms" className="flex flex-wrap gap-1 pt-0.5">
              {parts.terms.map((t) => (
                <li key={t} className="rounded-full border border-line px-2 py-px text-xs text-ink-2">
                  {t}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {transcript && (
        // Open when it is all there is (a transcript from before summaries were made).
        <details className="mt-2" open={!parts}>
          <summary className="cursor-pointer text-ink-2 hover:text-ink">Transcript{(m.duration_ms ?? 0) > TRANSCRIPT_MAX_MINUTES * 60_000 ? ` (first ${TRANSCRIPT_MAX_MINUTES} minutes)` : ''}</summary>
          <p className="mt-1.5 max-h-60 overflow-y-auto whitespace-pre-wrap text-ink">{transcript}</p>
        </details>
      )}
    </>
  );
}

function Heading({ children }: { children: ReactNode }) {
  return <h3 className="mb-1.5 text-sm font-semibold text-ink-2">{children}</h3>;
}

export function Drawer({ id, onClose }: { id: number; onClose: () => void }) {
  const caps = useCapabilities();
  const why = useWhyUnavailable();
  const hint = useHint();
  // The list's copy shows at once; the detail (thread, media text) replaces it when it arrives.
  // While media text is queued the item is asked for again every few seconds, so the text shows by itself; it stops at done or failed.
  const query = useQuery({ queryKey: ['item', id], queryFn: () => api<Item>(`/api/items/${id}`), placeholderData: () => getState().pageItems.get(id), refetchInterval: (q) => (textPending(q.state.data) ? MEDIA_TEXT_POLL_MS : false) });
  const item = query.data;
  const working = textPending(item);
  const failed = !!item?.media.some((m) => m.extract_status === 'failed');
  // The run's state: whether the server is on the queue at all, and why a file failed (kept for the last run only).
  const run = useQuery({
    // `working` is in the key so the state is asked for once more when the wait ends: a failure's reason may be newer than the last poll.
    queryKey: ['media-text-status', working],
    queryFn: () => api<{ running: boolean; job: { errors?: Record<string, string> } | null }>('/api/media-text/status'),
    enabled: caps.mediaStatus && (working || failed),
    staleTime: 0,
    refetchInterval: working ? MEDIA_TEXT_POLL_MS : false,
  }).data;

  // A click on empty space of the page closes the reader. A card switches the reader to that post and a control
  // does its own job; the sidebar, dialogs and toasts are not part of the page. Finishing a text selection is not a click.
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const target = e.target as Element;
      if (getState().overlay || !target.closest?.('#page') || target.closest(`[data-focus-id], ${INTERACTIVE}`) || window.getSelection()?.toString()) return;
      onClose();
    };
    document.addEventListener('click', onClick);
    return () => document.removeEventListener('click', onClick);
  }, [onClose]);
  const thread = (item?.thread_items ?? []).length > 1 ? item!.thread_items! : null;
  // A reply whose parent is held (and is not already part of a shown thread) is read under that parent.
  const parentId = !thread ? (item?.reply_to?.item_id ?? null) : null;
  const parent = useQuery({ queryKey: ['item', parentId], queryFn: () => api<Item>(`/api/items/${parentId}`), enabled: parentId != null }).data;
  const conversation = thread ?? (parent && item ? [parent, item] : null);
  const iconButton = 'grid h-8 w-8 place-items-center rounded-md text-ink-2 hover:bg-sunken hover:text-ink';

  return (
    <aside data-drawer aria-label="Reader" className="fixed inset-y-0 right-0 z-30 flex w-full sm:w-(--drawer-w) flex-col border-l border-line bg-surface shadow-pop">
      <div className="flex items-center gap-0.5 border-b border-line px-2 py-1.5">
        <Hint label={'Previous item'} action="move.prev"><button className={iconButton} onClick={() => runAction('move.prev')} aria-label="Previous item">
          <ChevronUp size={17} />
        </button></Hint>
        <Hint label={'Next item'} action="move.next"><button className={iconButton} onClick={() => runAction('move.next')} aria-label="Next item">
          <ChevronDown size={17} />
        </button></Hint>
        <span className="flex-1" />
        {item && (
          <>
            <Hint label={item.starred ? 'Unstar' : 'Star'} action="item.star"><button className={iconButton} aria-pressed={item.starred} aria-label="Star" onClick={() => void bulk([item.id], { starred: !item.starred }, item.starred ? 'Unstarred' : 'Starred')}>
              <Star size={16} className={item.starred ? 'fill-mark text-mark' : ''} />
            </button></Hint>
            <Hint label={item.read ? 'Mark unread' : 'Mark read'} action="item.read"><button className={iconButton} aria-pressed={item.read} aria-label="Read" onClick={() => void bulk([item.id], { read: !item.read }, item.read ? 'Marked unread' : 'Marked read')}>
              <CircleCheck size={16} className={item.read ? 'text-ok' : ''} />
            </button></Hint>
            <Hint label={'Add a tag'} action="item.tag"><button className={iconButton} aria-label="Add a tag" onClick={() => openOverlay({ kind: 'picker', mode: 'add', ids: [item.id] })}>
              <Tag size={16} />
            </button></Hint>
            <Hint label={item.archived ? 'Restore' : 'Move to Archive'} action="item.archive"><button className={iconButton} aria-label={item.archived ? 'Restore' : 'Archive'} onClick={() => setArchived([item.id], !item.archived)}>
              {item.archived ? <ArchiveRestore size={16} /> : <Archive size={16} />}
            </button></Hint>
            {item.url && (
              <Hint label={'Open the original'} action="item.openOriginal"><a className={iconButton} href={item.url} target="_blank" rel="noopener noreferrer" aria-label="Open the original">
                <ExternalLink size={16} />
              </a></Hint>
            )}
          </>
        )}
        {/* Set apart from the actions on the item, at the far right where a panel's close is looked for. */}
        <span className="mx-1 h-5 w-px bg-line" />
        <Hint label={'Close'} action="escape"><button className={iconButton} onClick={onClose} aria-label="Close the reader">
          <X size={17} />
        </button></Hint>
      </div>

      <div className="flex-1 space-y-6 overflow-y-auto px-5 py-4">
        {query.isPending ? (
          <div className="space-y-3" aria-busy="true">
            <Skeleton className="h-10 w-2/3" />
            <Skeleton className="h-40" />
          </div>
        ) : query.error || !item ? (
          <ErrorNote error={query.error ?? 'This item could not be loaded.'} retry={() => void query.refetch()} />
        ) : (
          <>
            {item.reply_to && !conversation?.some((t) => t.id === item.reply_to!.item_id) && (
              <p className="text-sm text-ink-2">
                Replying to {item.reply_to.author_handle ? `@${item.reply_to.author_handle}` : 'a post'}.{' '}
                {item.reply_to.item_id ? (
                  <button className="text-primary hover:underline" onClick={() => setSearch({ item: item.reply_to!.item_id! })}>
                    Show that post
                  </button>
                ) : item.reply_to.target_state === 'unavailable' ? (
                  'That post is unavailable.'
                ) : item.source === 'x' ? (
                  <a className="text-primary hover:underline" href={`https://x.com/i/status/${item.reply_to.source_id}`} target="_blank" rel="noopener noreferrer">
                    Open that post at the source
                  </a>
                ) : null}
              </p>
            )}
            {conversation ? (
              <ol aria-label={thread ? 'Thread' : 'Conversation'} className="space-y-5">
                {conversation.map((t, i) => (
                  <li key={t.id} className={`border-l-2 pl-4 ${t.id === item.id ? 'border-mark' : 'border-line'}`}>
                    <p className="mb-1 flex items-center gap-2 text-xs text-ink-3">
                      <span>
                        {thread ? `${i + 1} of ${thread.length}` : i === 0 ? 'The post replied to' : 'The reply'}
                        {t.id === item.id && ' · shown in this reader'}
                      </span>
                      {/* Keys act on the post the reader shows; this makes another post of the thread that one. */}
                      {t.id !== item.id && (
                        <button className="text-primary hover:underline" onClick={() => setSearch({ item: t.id })}>
                          Open
                        </button>
                      )}
                    </p>
                    <ItemFull item={t} />
                  </li>
                ))}
              </ol>
            ) : (
              <>
                <ItemFull item={item} />
                {item.thread && !query.isPlaceholderData && <p className="text-sm text-ink-3">Only this post of its thread has been captured.</p>}
              </>
            )}
            <div className="flex items-center gap-3">
              <SourceIcon source={item.source} />
              <Engagement item={item} />
            </div>

            <section>
              <Heading>Tags</Heading>
              <div className="flex flex-wrap items-center gap-2">
                <TagRow tags={item.tags} />
                <Button variant="outline" className="h-7 px-2 text-xs" onClick={() => openOverlay({ kind: 'picker', mode: 'add', ids: [item.id] })}>
                  {item.tags.length ? 'Edit tags' : 'Add a tag'}
                </Button>
              </div>
            </section>

            <section>
              <Heading>Note</Heading>
              {/* Keyed: a different item, or a note changed elsewhere (undo), starts from the stored note. */}
              <NoteEditor key={`${item.id}:${item.note ?? ''}`} item={item} />
            </section>

            {item.media.length > 0 && (
              <section>
                <Heading>Media text</Heading>
                <ul className="space-y-2">
                  {item.media.map((m, i) => (
                    <li key={m.id} className="rounded-md border border-line p-2.5 text-sm">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ink-2">
                          {m.type.replace('_', ' ')} {i + 1}
                          {m.extract_status !== 'none' && ` · ${m.extract_kind === 'description' ? 'summary' : (m.extract_kind ?? 'text')} ${m.extract_status}`}
                        </span>
                        {!m.extract_text && m.extract_status !== 'queued' && (
                          <Button variant="outline" className="h-7 px-2 text-xs" disabled={!caps.mediaText} title={caps.mediaText ? hint('Get the text of this item’s media', 'item.mediaText') : why('Media text')} onClick={() => openOverlay({ kind: 'mediaText', ids: [item.id] })}>
                            Get text
                          </Button>
                        )}
                      </div>
                      {m.extract_status === 'queued' &&
                        (run && !run.running ? (
                          <p role="status" className="mt-2 text-ink-3">Waiting in the queue; the server is not working on it right now.</p>
                        ) : (
                          <p role="status" className="mt-2 flex items-center gap-1.5 text-ink-3">
                            <RefreshCw size={12} aria-hidden className="animate-spin" />
                            Working… the text appears here when it is ready.
                          </p>
                        ))}
                      {m.extract_status === 'failed' && !m.extract_text && (
                        <p className="mt-2 text-danger">
                          The text could not be made{run?.job?.errors?.[m.id] ? `: ${run.job.errors[m.id]}` : '.'}
                        </p>
                      )}
                      <MediaText m={m} />
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section>
              <Heading>Details</Heading>
              <dl className="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 text-sm">
                {(
                  [
                    ['Posted', fullDate(item.posted_at)],
                    ['Saved', item.saved_at ? `${item.saved_at_approximate ? 'About ' : ''}${fullDate(item.saved_at)}` : 'Not known'],
                    ['Captured', fullDate(item.captured_at)],
                    ['Source', `${item.source} · ${item.source_id}`],
                    ['Contains', item.content_types.join(', ')],
                    ['Language', item.lang && languageName(item.lang)],
                    ['Folders', item.collections.map((c) => c.name).join(', ')],
                    ['Read', item.read ? 'Yes' : 'No'],
                    ['Kept as', item.is_saved ? 'Saved item' : 'Context only (quoted or thread post)'],
                  ] as [string, string | null][]
                )
                  .filter(([, value]) => value)
                  .map(([label, value]) => (
                    <div key={label} className="contents">
                      <dt className="text-ink-3">{label}</dt>
                      <dd className="min-w-0 break-words">{value}</dd>
                    </div>
                  ))}
              </dl>
            </section>
          </>
        )}
      </div>
    </aside>
  );
}
