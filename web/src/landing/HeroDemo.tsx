/**
 * The landing page's working search: the visitor types into a real search bar
 * and a sample library answers. It uses the app's own tokeniser for the chips;
 * the matching is in samples.ts.
 */
import { FileText, Image as ImageIcon, Link as LinkIcon, Play, Search, Sparkles } from 'lucide-react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { useEffect, useRef, useState } from 'react';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { MODES, type Mode } from '../constants';
import { tokenize } from '../query';
import { HERO } from './copy';
import { EXAMPLES, SAMPLE_POSTS, SAMPLE_TAGS, searchSample, tagCount, type SamplePost, type SampleType } from './samples';

const TYPE_ICON: Record<SampleType, typeof Play> = { text: FileText, video: Play, image: ImageIcon, link: LinkIcon };
const MODE_LABEL: Record<Mode, string> = { hybrid: 'Hybrid', keyword: 'Keyword', semantic: 'Meaning' };
/** How fast the first example types itself, and how long it waits before starting. */
const TYPE_MS = 38;
const TYPE_DELAY_MS = 900;

function Row({ post, why }: { post: SamplePost; why: boolean }) {
  const Icon = TYPE_ICON[post.type];
  return (
    <>
      <span aria-hidden className="mt-0.5 grid size-7 place-items-center rounded-full bg-sunken text-xs font-semibold text-ink-2">
        {post.author[0]}
      </span>
      <div className="min-w-0">
        <p className="flex items-baseline gap-2 text-sm">
          <span className="truncate font-semibold">{post.author}</span>
          <span className="shrink-0 text-xs text-ink-3">
            {post.source === 'x' ? 'X' : 'LinkedIn'} · {post.date}
          </span>
        </p>
        <p className="mt-0.5 text-sm text-ink-2">{post.text}</p>
        {post.media && (
          <p className={`mt-1.5 flex gap-2 border-l-2 pl-2.5 text-[0.8rem] leading-snug ${why ? 'border-primary text-ink' : 'border-line text-ink-3'}`}>
            <Icon size={13} aria-hidden className="mt-0.5 shrink-0" />
            <span>
              <span className="sr-only">From the {post.type}: </span>
              {post.media}
            </span>
          </p>
        )}
        <p className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-3">
          <span className="rounded-sm bg-accent px-1.5 py-0.5 font-medium text-primary">{post.tag.replaceAll('/', ' › ')}</span>
          <span className="tabular-nums">{post.likes.toLocaleString('en')} likes</span>
        </p>
      </div>
    </>
  );
}

export function HeroDemo() {
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<Mode>('hybrid');
  const reduced = useReducedMotion();
  // The first example types itself once, unless the visitor got there first or asked for less motion.
  const touched = useRef(false);
  useEffect(() => {
    if (reduced) return;
    const first = EXAMPLES[0];
    let i = 0;
    let tick: ReturnType<typeof setInterval>;
    const start = setTimeout(() => {
      if (touched.current) return;
      setMode(first.mode);
      tick = setInterval(() => {
        if (touched.current || i >= first.query.length) return clearInterval(tick);
        setQuery(first.query.slice(0, ++i));
      }, TYPE_MS);
    }, TYPE_DELAY_MS);
    return () => {
      clearTimeout(start);
      clearInterval(tick);
    };
  }, [reduced]);

  const set = (q: string, m?: Mode) => {
    touched.current = true;
    setQuery(q);
    if (m) setMode(m);
  };
  const result = searchSample(query, mode);
  const example = EXAMPLES.find((e) => e.query === query.trim().toLowerCase() && e.mode === mode);
  const chips = tokenize(query).filter((t) => t.kind === 'qualifier' || t.kind === 'tag');
  const activeTag = chips.find((t) => t.kind === 'tag')?.value?.toLowerCase();

  return (
    <figure className="overflow-hidden rounded-xl border border-line bg-surface text-left">
      <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
        <label className="flex h-10 min-w-0 flex-1 basis-64 items-center gap-2 rounded-md border border-line bg-bg px-3 focus-within:border-primary focus-within:outline-2 focus-within:outline-accent">
          <Search size={16} aria-hidden className="shrink-0 text-ink-3" />
          <span className="sr-only">Search the sample library</span>
          <input
            value={query}
            onChange={(e) => set(e.target.value)}
            onFocus={() => (touched.current = true)}
            placeholder="from:maya has:video, or just words"
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            // The label carries the focus ring; the global ring on the input itself is switched off here.
            style={{ outline: 'none' }}
            className="h-full min-w-0 flex-1 bg-transparent font-mono text-[max(16px,0.867rem)] placeholder:text-ink-3 sm:text-sm"
          />
        </label>
        <ToggleGroup aria-label="Search mode" value={[mode]} onValueChange={(v) => v[0] && setMode(v[0] as Mode)} variant="outline" size="sm" spacing={0}>
          {MODES.map((m) => (
            <ToggleGroupItem key={m} value={m} className="px-2.5 max-sm:min-h-11 max-sm:px-3.5">
              {MODE_LABEL[m]}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 border-b border-line bg-sunken/60 px-3 py-2 text-xs">
        <span className="mr-1 text-ink-2">Try</span>
        {EXAMPLES.map((e) => (
          <button
            key={e.query}
            aria-pressed={example === e}
            onClick={() => set(e.query, e.mode)}
            className="rounded-full border border-line bg-surface px-2.5 py-1 font-medium max-sm:min-h-11 max-sm:px-3.5 text-ink-2 transition-colors hover:border-ink-3 hover:text-ink aria-pressed:border-primary aria-pressed:bg-accent aria-pressed:text-primary"
          >
            {e.label}
          </button>
        ))}
      </div>

      <div className="grid md:grid-cols-[12.5rem_minmax(0,1fr)]">
        <ul aria-label="Tags in the sample library" className="border-line p-2 text-sm max-md:hidden md:border-r">
          {SAMPLE_TAGS.map((t) => {
            const on = activeTag === t.path.toLowerCase();
            return (
              <li key={t.path}>
                <button
                  aria-pressed={on}
                  onClick={() => set(on ? '' : `#${t.path.includes(' ') ? `"${t.path}"` : t.path}`, 'keyword')}
                  style={{ paddingLeft: 8 + t.depth * 14 }}
                  className="flex w-full items-center gap-2 rounded-md py-1 pr-2 text-left text-ink-2 hover:bg-sunken aria-pressed:bg-accent aria-pressed:font-semibold aria-pressed:text-primary"
                >
                  <span aria-hidden className="size-2 shrink-0 rounded-full bg-ink-3" />
                  <span className="min-w-0 flex-1 truncate">{t.name}</span>
                  <span className="text-xs tabular-nums text-ink-3">{tagCount(t.path)}</span>
                </button>
              </li>
            );
          })}
        </ul>

        <div className="min-w-0">
          <p aria-live="polite" className="flex min-h-9 flex-wrap items-center gap-x-2 gap-y-1 border-b border-line px-4 py-2 text-xs text-ink-2">
            <span className="font-semibold tabular-nums text-ink">
              {result.posts.length} of {SAMPLE_POSTS.length}
            </span>
            {chips.map((t) => (
              <span key={t.start} className="rounded-sm bg-accent px-1.5 py-0.5 font-mono text-primary">
                {t.raw}
              </span>
            ))}
            {result.byMeaning.size > 0 && (
              <span className="flex items-center gap-1 text-ink">
                <Sparkles size={12} aria-hidden className="text-primary" /> {result.byMeaning.size} by meaning
              </span>
            )}
            {example && <span className="basis-full text-ink-3 sm:basis-auto">{example.note}</span>}
          </p>
          {/* A fixed height, so the page below does not move as results change. */}
          <ul className="h-[21.5rem] divide-y divide-line overflow-y-auto overscroll-contain [mask-image:linear-gradient(to_bottom,black_calc(100%-2.5rem),transparent)]">
            <AnimatePresence initial={false} mode="popLayout">
              {result.posts.map((p) => (
                <motion.li key={p.id} className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 px-4 py-3" layout={!reduced} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.18, ease: [0.23, 1, 0.32, 1] }}>
                  <Row post={p} why={result.byMeaning.has(p.id) || (!!p.media && !!example)} />
                </motion.li>
              ))}
            </AnimatePresence>
            {result.posts.length === 0 && (
              <li className="px-4 py-10 text-center text-sm text-ink-2">
                {result.noWords ? (mode === 'keyword' ? 'No sample post has all of those words. Try Meaning or Hybrid.' : 'Nothing in the sample is about that.') : 'Nothing in the sample matches those filters.'}
              </li>
            )}
          </ul>
        </div>
      </div>
      <figcaption className="border-t border-line px-4 py-2 text-xs text-ink-3">{HERO.demoCaption}</figcaption>
    </figure>
  );
}
