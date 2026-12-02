/**
 * The public page a visitor sees before signing in. It asks the server for
 * nothing beyond the public config. Its words are in landing/copy.ts and its
 * look in landing/looks.css; the visuals here are small pieces of the real
 * interface with sample data, not screenshots.
 */
import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { ArrowDown, ArrowRight, Check, Play, X } from 'lucide-react';
import { motion } from 'motion/react';
import { useState, type ReactNode } from 'react';
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion';
import { Button, buttonVariants } from '@/components/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { cn } from '@/lib/utils';
import { LEGACY_CONFIG, publicConfigQuery } from './api';
import { APP_NAME, AUTHOR, LICENSE_NAME, LINKS, REPO_URL } from './constants';
import { CAPTURE, COMPARE, HERO, KEYBOARD, MEDIA, OWNERSHIP, PILLARS } from './landing/copy';
import { HeroDemo } from './landing/HeroDemo';
import { KeyTour } from './Onboarding';
import { Logo } from './ui';

/** The entrance curve of the landing page's few motions. */
const EASE_OUT = [0.23, 1, 0.32, 1] as const;
/** Where "Try the demo" goes when the server names no demo of its own. */
const DEMO_FALLBACK_URL = 'https://kosha-demo.pragnyalabs.com';

const MCP_COMMAND = 'claude mcp add --transport http kosha \\\n  https://your-server/mcp \\\n  --header "Authorization: Bearer $KOSHA_API_TOKEN"';
const PIPELINE = 'where is:untagged\n| hybrid "retrieval augmented generation" | head 200\n| jev "Is this post about retrieval-augmented generation (RAG)?" >= 0.9\n| tag "AI/RAG & Search"';
/** What the server answers when a write is larger than it applies without asking. */
const PIPELINE_REPLY = '37 items match. More than 25, so nothing is written yet.\nsample: 5 rows (author, summary:60)\nconfirm: run again with token k7f2 to tag all 37';
const QUICK_START = `git clone ${REPO_URL}\ncd kosha-knowledge-library\ncp .env.example .env     # set the three required values\ndocker compose up -d`;

/** The keys the Keyboard block shows, by their ids in the keymap registry. */
const LANDING_KEYS = ['move.next', 'move.prev', 'item.open', 'item.tag', 'select.toggle', 'item.archive', 'item.star', 'undo', 'search.focus', 'palette.open', 'go.untagged', 'help'];

const FAQ: { q: string; a: string }[] = [
  {
    q: 'Does it need my X or LinkedIn password?',
    a: 'No. The extension works inside your own browser, on pages you are already signed in to, and reads what those sites show you. It never sees a password. It does browse on your behalf, which may be against those sites’ terms, and a long backfill can get an account rate-limited or restricted.',
  },
  { q: 'Where is my data?', a: 'On the server you run: posts in a Postgres database, images and videos in a folder on its disk or in an S3-compatible bucket you choose.' },
  { q: 'Can I get it out?', a: 'Yes, at any time. Export everything, or the result of any search, as CSV, bookmarks HTML or JSON. It is also your database: nothing stops you reading it directly.' },
  { q: 'What does the AI cost?', a: 'Kosha itself is free. You bring your own keys and pay the providers directly, and every call is recorded in a spend ledger with a monthly cap you set. Describing and transcribing a library of 6,500 pictures and videos cost $2.30.' },
  { q: 'Does it work without AI keys?', a: 'Yes. Capture, keyword search, tags, lists and every keyboard shortcut work with no key. A Voyage key adds search by meaning, a TypeSafe key adds yes/no checks and automatic labelling, and an OpenAI key adds Ask and text from pictures and video.' },
  { q: 'Does it work with Claude Code and other agents?', a: 'Yes. Kosha serves an MCP endpoint over HTTP with a bearer token. Claude Code connects with one command; any other MCP client works the same way.' },
  { q: 'Is there a hosted version?', a: 'No. Kosha is self-host only. It is free and there is nothing to subscribe to.' },
];

const wrap = 'mx-auto w-full max-w-6xl px-4 sm:px-6';

function Code({ children, label, reply }: { children: string; label: string; reply?: string }) {
  // Said on the button itself: the app's toasts belong to the signed-in app and would ask the server who is here.
  const [copied, setCopied] = useState(false);
  return (
    <figure className="overflow-hidden rounded-lg border border-line bg-sunken">
      <figcaption className="flex items-center justify-between border-b border-line py-1 pl-3 pr-1 text-xs text-ink-2">
        {label}
        <Button variant="ghost" size="xs" aria-label={`Copy: ${label}`} className="text-primary max-sm:min-h-11 max-sm:px-3" onClick={() => navigator.clipboard.writeText(children).then(() => setCopied(true), () => undefined)}>
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </figcaption>
      <pre className="whitespace-pre-wrap break-words px-3 py-3 font-mono text-[0.8rem] leading-relaxed">{children}</pre>
      {reply && <pre className="whitespace-pre-wrap break-words border-t border-line px-3 py-3 font-mono text-[0.8rem] leading-relaxed text-ink-2">{reply}</pre>}
    </figure>
  );
}

function Points({ items }: { items: string[] }) {
  return (
    <ul className="mt-5 flex flex-col gap-3 text-ink-2">
      {items.map((p) => (
        <li key={p} className="flex gap-3">
          <span aria-hidden className="mt-[0.6em] size-1.5 shrink-0 bg-mark" />
          <span>{p}</span>
        </li>
      ))}
    </ul>
  );
}

/** One of the three things Kosha is for: a number, words on one side, a piece of the interface on the other. */
function Pillar({ n, pillar, children, flip }: { n: number; pillar: (typeof PILLARS)[number]; children: ReactNode; flip?: boolean }) {
  return (
    <section id={pillar.id} className={`${wrap} grid items-start gap-x-14 gap-y-8 py-16 lg:grid-cols-12 lg:py-24`}>
      <div className={`lg:col-span-5 ${flip ? 'lg:order-2' : ''}`}>
        <p className="font-mono text-sm text-ink-3">
          0{n} <span className="text-ink-2">{pillar.kicker}</span>
        </p>
        <h2 className="display mt-3 text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08]">{pillar.title}</h2>
        <p className="mt-4 text-lg text-ink-2">{pillar.lead}</p>
        <Points items={pillar.points} />
        {'status' in pillar && pillar.status && <p className="mt-5 border-l-2 border-line pl-3 text-sm text-ink-3">{pillar.status}</p>}
      </div>
      <div className="min-w-0 lg:col-span-7">{children}</div>
    </section>
  );
}

/** How a proposed tag and three checked posts look. The tag can be approved or rejected, as in the app. */
const CHECKS: { text: string; score: number }[] = [
  { text: 'Hybrid search beat pure vector search on every one of our 40 test questions.', score: 0.97 },
  { text: 'Chunking demo. Watch what happens to recall when the chunk size doubles.', score: 0.94 },
  { text: 'Self-hosting notes: Postgres with pgvector handled 30,000 items on a small server.', score: 0.86 },
  { text: 'Stop giving agents thirty tools. Give them one tool that composes.', score: 0.08 },
];
const CONFIDENT = 0.9;
const DOUBTFUL = 0.8;
function OrganiseVisual() {
  const [state, setState] = useState<'proposed' | 'approved' | 'rejected'>('proposed');
  const tree: [depth: number, name: string, count: string, proposed?: true][] = [
    [0, 'AI', '3,513'],
    [1, 'Agents', '859'],
    [1, 'RAG & Search', '564'],
    [2, 'Evaluation', '41', true],
    [1, 'Prompting & Evals', '230'],
    [0, 'Design & Frontend', '312'],
  ];
  return (
    <div className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="grid sm:grid-cols-[15rem_minmax(0,1fr)]">
        <ul aria-label="A sample tag tree" className="border-line p-2 text-sm max-sm:border-b sm:border-r">
          {tree.map(([depth, name, count, proposed]) =>
            proposed && state === 'rejected' ? null : (
              <li key={name} style={{ paddingLeft: 8 + depth * 14 }} className={`flex items-center gap-2 rounded-md py-1 pr-2 ${proposed && state === 'proposed' ? 'bg-accent text-primary' : 'text-ink-2'}`}>
                <span aria-hidden className={`size-2 shrink-0 rounded-full ${proposed && state === 'proposed' ? 'border border-dashed border-primary' : 'bg-ink-3'}`} />
                <span className="min-w-0 flex-1 truncate">{name}</span>
                <span className="text-xs tabular-nums text-ink-3">{count}</span>
              </li>
            ),
          )}
        </ul>
        <div className="p-4">
          <p className="text-xs text-ink-3">Proposed by an agent</p>
          <p className="mt-1 font-semibold">AI › RAG & Search › Evaluation</p>
          <p className="mt-1 text-sm text-ink-2">“Posts that report measured results for a retrieval or search pipeline.”</p>
          <div className="mt-3 flex min-h-8 items-center gap-2">
            {state === 'proposed' ? (
              <>
                <Button size="sm" className="max-sm:min-h-11 max-sm:px-3.5" onClick={() => setState('approved')}>
                  <Check data-icon="inline-start" /> Approve
                </Button>
                <Button size="sm" variant="outline" className="max-sm:min-h-11 max-sm:px-3.5" onClick={() => setState('rejected')}>
                  <X data-icon="inline-start" /> Reject
                </Button>
              </>
            ) : (
              <p aria-live="polite" className="text-sm text-ink-2">
                {state === 'approved' ? 'Approved. It is now a tag like any other.' : 'Rejected. It is remembered, so it is not proposed again.'}{' '}
                <button className="text-primary hover:underline max-sm:min-h-11" onClick={() => setState('proposed')}>
                  Undo
                </button>
              </p>
            )}
          </div>
        </div>
      </div>
      <div className="border-t border-line">
        <p className="border-b border-line bg-sunken/60 px-4 py-2 text-xs text-ink-2">
          The yes/no check (<code className="font-mono">jev</code>) asks of each post: <span className="font-mono">"Does this post report measured results for retrieval or search?"</span>
        </p>
        <ul className="divide-y divide-line text-sm">
          {CHECKS.map((c) => {
            // A rejected tag files nothing; a proposed one shows what it would do.
            const verdict = state === 'rejected' ? 'Not filed' : c.score >= CONFIDENT ? 'Filed' : c.score >= DOUBTFUL ? 'Shown to you' : 'Left out';
            return (
              <li key={c.text} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 px-4 py-2.5">
                <span className="truncate text-ink-2">{c.text}</span>
                <span className="flex items-center gap-2.5 text-xs">
                  <span className="font-mono tabular-nums text-ink">{c.score.toFixed(2)}</span>
                  <span className={`w-[5.5rem] font-medium ${state === 'rejected' ? 'text-ink-3' : c.score >= CONFIDENT ? 'text-ok' : c.score >= DOUBTFUL ? 'text-ink' : 'text-ink-3'}`}>{verdict}</span>
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}

/** One question, narrowed four ways in turn. The counts are an example, not a measurement. */
const LAYERS: { name: string; query: string; left: string; note: string }[] = [
  { name: 'Qualifiers', query: 'from:maya,tomas after:2026-01 has:video', left: '412 posts', note: 'Exact filters, in SQL.' },
  { name: 'Keyword + meaning', query: 'chunk size and recall', left: 'best 50', note: 'Two rankings, merged.' },
  { name: 'Yes/no check', query: '"does it report a measured result?"', left: '9 posts', note: 'Each one read and judged.' },
  { name: 'Ask', query: 'What chunk size worked best, and for whom?', left: '1 answer, 4 citations', note: 'Sentences, each linked to its post.' },
];
function SearchVisual() {
  return (
    <ol className="overflow-hidden rounded-xl border border-line bg-surface">
      {LAYERS.map((l, i) => (
        <li key={l.name} className="grid gap-x-4 gap-y-1 border-line px-4 py-3.5 not-last:border-b sm:grid-cols-[9.5rem_minmax(0,1fr)_auto] sm:items-baseline">
          <span className="text-sm font-semibold">
            <span className="mr-2 font-mono font-normal text-ink-3">{i + 1}</span>
            {l.name}
          </span>
          <span className="min-w-0">
            <span className="block break-words font-mono text-[0.8rem] text-primary">{l.query}</span>
            <span className="block text-xs text-ink-3">{l.note}</span>
          </span>
          <span className="text-sm tabular-nums text-ink-2 sm:text-right">{l.left}</span>
        </li>
      ))}
    </ol>
  );
}

function MediaVisual() {
  return (
    <figure className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="p-4">
        <p className="flex items-baseline gap-2 text-sm">
          <span className="font-semibold">Arun Selvam</span>
          <span className="text-xs text-ink-3">X · Aug 21</span>
        </p>
        <p className="mt-1">Evening in Madurai 🌅</p>
        <div className="relative mt-3 overflow-hidden rounded-lg outline -outline-offset-1 outline-black/10 dark:outline-white/10">
          <picture>
            <source srcSet="/landing/video-still.webp" type="image/webp" />
            <img src="/landing/video-still.jpg" alt="A frame of the video: the sun setting behind a temple tower" width={1280} height={714} loading="lazy" decoding="async" className="aspect-video w-full object-cover" />
          </picture>
          <span aria-hidden className="absolute bottom-2 left-2 flex items-center gap-1 rounded-sm bg-black/70 px-1.5 py-0.5 text-xs font-medium text-white">
            <Play size={11} fill="currentColor" /> 0:42
          </span>
        </div>
      </div>
      <dl className="border-t border-line bg-sunken/60 px-4 py-3 text-sm">
        <dt className="text-xs text-ink-3">What Kosha wrote from the video</dt>
        <dd className="mt-1">A sunset filmed from a rooftop: the sun goes down directly behind the tower of a large temple. Nothing is said.</dd>
        <dt className="mt-3 text-xs text-ink-3">Key terms</dt>
        <dd className="mt-1 flex flex-wrap gap-1.5">
          {['Madurai', 'temple tower', 'sunset', 'rooftop'].map((t) => (
            <span key={t} className="rounded-sm border border-line bg-surface px-1.5 py-0.5 text-xs text-ink-2">
              {t}
            </span>
          ))}
        </dd>
      </dl>
      <figcaption className="border-t border-line px-4 py-2 text-xs text-ink-3">An invented post. The picture was generated for this page.</figcaption>
    </figure>
  );
}

function CaptureVisual() {
  const sources = ['X bookmarks', 'LinkedIn saved posts', 'Raindrop, browser bookmarks or a CSV file'];
  return (
    <div className="grid items-center gap-3 sm:grid-cols-[1fr_auto_1fr]">
      <ul className="flex flex-col gap-2">
        {sources.map((s, i) => (
          <li key={s} className="rounded-md border border-line bg-surface px-3 py-2 text-sm">
            <span className="block font-medium">{s}</span>
            <span className="text-xs text-ink-3">{i < 2 ? 'through the extension, in your browser' : 'through Import'}</span>
          </li>
        ))}
      </ul>
      <ArrowDown aria-hidden className="mx-auto text-ink-3 sm:-rotate-90" />
      <div className="rounded-md border-2 border-primary bg-accent px-4 py-4">
        <p className="flex items-center gap-2 font-semibold">
          <Logo size={20} /> Your {APP_NAME} server
        </p>
        <ul className="mt-2 flex flex-col gap-1 text-sm text-ink-2">
          <li>Text, author, links and counts</li>
          <li>A copy of the pictures</li>
          <li>The raw capture, so parsing can be redone</li>
        </ul>
      </div>
    </div>
  );
}

export function Landing() {
  const config = useQuery(publicConfigQuery).data ?? LEGACY_CONFIG;
  const nav = 'rounded px-2 py-1 text-sm text-ink-2 hover:text-ink';
  const demo = config.demo_url ?? DEMO_FALLBACK_URL;
  return (
    <div id="top" className="landing min-h-dvh">
      <header className="sticky top-0 z-20 border-b border-line bg-bg/90 backdrop-blur">
        <nav aria-label="Page" className={`${wrap} flex h-14 items-center gap-1`}>
          <a href="#top" className="mr-auto flex items-center gap-2 text-lg font-semibold tracking-tight">
            <Logo /> {APP_NAME}
          </a>
          <a href="#organise" className={`${nav} max-md:hidden`}>
            Features
          </a>
          <a href="#compare" className={`${nav} max-md:hidden`}>
            Compare
          </a>
          <a href="#self-host" className={`${nav} max-md:hidden`}>
            Self-host
          </a>
          <a href={LINKS.repo} className={nav}>
            GitHub
          </a>
          <Link to="/login" className={cn(buttonVariants({ variant: 'outline' }), 'ml-1')}>
            Sign in
          </Link>
        </nav>
      </header>

      <main>
        <section className={`${wrap} pb-16 pt-12 sm:pt-20`}>
          <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: EASE_OUT }} className="max-w-5xl">
            <h1 className="display text-[clamp(2.4rem,6.2vw,5rem)] leading-[1.02]">
              {HERO.headline[0]} <br className="max-lg:hidden" />
              <span className="hero-mark">{HERO.headline[1]}</span>
            </h1>
            <p className="mt-6 max-w-[38rem] text-lg leading-relaxed text-ink-2 sm:text-xl">{HERO.sub}</p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href={demo} className={cn(buttonVariants({ size: 'xl' }))}>
                {HERO.primary} <ArrowRight data-icon="inline-end" />
              </a>
              <a href="#self-host" className={cn(buttonVariants({ size: 'xl', variant: 'outline' }))}>
                {HERO.secondary}
              </a>
            </div>
            <p className="mt-4 text-sm text-ink-3">{HERO.reassure}</p>
          </motion.div>
          <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6, delay: 0.12, ease: EASE_OUT }} className="mt-12 sm:mt-16">
            <HeroDemo />
          </motion.div>
        </section>

        <div className="border-y border-line bg-surface">
          <Pillar n={1} pillar={PILLARS[0]}>
            <OrganiseVisual />
          </Pillar>
        </div>
        <Pillar n={2} pillar={PILLARS[1]} flip>
          <SearchVisual />
        </Pillar>
        <div className="border-y border-line bg-surface">
          <Pillar n={3} pillar={PILLARS[2]}>
            <div className="flex flex-col gap-3">
              <Code label="Connect Claude Code">{MCP_COMMAND}</Code>
              <Code label="One pipeline: find, check, tag" reply={PIPELINE_REPLY}>
                {PIPELINE}
              </Code>
            </div>
          </Pillar>
        </div>

        <section className={`${wrap} grid items-center gap-x-14 gap-y-8 py-16 lg:grid-cols-12 lg:py-24`}>
          <div className="min-w-0 lg:col-span-6">
            <MediaVisual />
          </div>
          <div className="lg:col-span-6">
            <h2 className="display text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08]">{MEDIA.title}</h2>
            <p className="mt-4 text-lg text-ink-2">{MEDIA.lead}</p>
            <Points items={MEDIA.points} />
            <p className="mt-5 border-l-2 border-line pl-3 text-sm text-ink-3">{MEDIA.cost}</p>
          </div>
        </section>

        <section className="border-y border-line bg-surface">
          <div className={`${wrap} grid gap-x-14 gap-y-12 py-16 lg:grid-cols-2`}>
            <div>
              <h2 className="display text-3xl leading-tight">{CAPTURE.title}</h2>
              <Points items={CAPTURE.points} />
              <div className="mt-6">
                <CaptureVisual />
              </div>
            </div>
            <div>
              <h2 className="display text-3xl leading-tight">{KEYBOARD.title}</h2>
              <Points items={KEYBOARD.points} />
              {/* Keys a phone cannot press are left out there. */}
              <div className="mt-6 rounded-lg border border-line bg-bg p-4 max-sm:hidden">
                <KeyTour ids={LANDING_KEYS} />
              </div>
            </div>
          </div>
        </section>

        <section id="compare" className={`${wrap} py-16 lg:py-24`}>
          <h2 className="display text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08]">{COMPARE.title}</h2>
          <p className="mt-3 max-w-prose text-ink-2">These are good products, and two of them do more than {APP_NAME} on phones. Here is where each one stands.</p>
          {/* The table scrolls sideways inside its own box on a narrow screen; the page does not. */}
          <div role="region" aria-label="Comparison table" tabIndex={0} className="mt-8 overflow-x-auto rounded-xl border border-line bg-surface [&>[data-slot=table-container]]:overflow-visible">
            <Table className="min-w-[56rem] text-sm">
              <caption className="sr-only">{APP_NAME} compared with Karakeep, Raindrop, Dewey and Tweetsmash</caption>
              <TableHeader>
                <TableRow>
                  <TableHead className="sticky left-0 z-10 w-36 bg-surface sm:w-44" />
                  {COMPARE.columns.map((c, i) => (
                    <TableHead key={c} scope="col" className={`px-3 align-bottom font-semibold text-ink ${i === 0 ? 'bg-accent text-primary' : ''}`}>
                      {c}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {COMPARE.rows.map(([label, ...cells]) => (
                  <TableRow key={label} className="hover:bg-transparent">
                    <TableHead scope="row" className="sticky left-0 z-10 h-auto whitespace-normal border-r border-line bg-surface px-3 py-3 align-top font-medium text-ink">
                      {label}
                    </TableHead>
                    {cells.map((cell, i) => (
                      <TableCell key={i} className={`whitespace-normal px-3 py-3 align-top ${i === 0 ? 'bg-accent/60 font-medium text-ink' : 'text-ink-2'}`}>
                        {cell}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <p className="mt-3 text-xs text-ink-3">{COMPARE.note}</p>
        </section>

        <section className="border-y border-line bg-surface">
          <div className={`${wrap} grid items-center gap-x-14 gap-y-8 py-16 lg:grid-cols-12`}>
            <div className="lg:col-span-7">
              <h2 className="display text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08]">{OWNERSHIP.title}</h2>
              <div className="mt-5 flex flex-col gap-4 text-lg">
                {OWNERSHIP.points.map((p) => (
                  <p key={p}>{p}</p>
                ))}
              </div>
            </div>
            <picture className="lg:col-span-5">
              <source srcSet="/landing/catalogue.webp" type="image/webp" />
              <img src="/landing/catalogue.jpg" alt="An engraving of a library card catalogue with one drawer open and a ribbon hanging from it" width={960} height={780} loading="lazy" decoding="async" className="mx-auto h-auto w-full max-w-md rounded-lg outline -outline-offset-1 outline-black/10 dark:opacity-90" />
            </picture>
          </div>
        </section>

        <section className={`${wrap} grid gap-x-14 gap-y-6 py-16 lg:grid-cols-12 lg:py-24`}>
          <h2 className="display text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08] lg:col-span-5">Questions</h2>
          <Accordion className="border-y border-line lg:col-span-7">
            {FAQ.map((f) => (
              <AccordionItem key={f.q} value={f.q} className="border-line">
                <AccordionTrigger className="items-center py-4 text-base hover:no-underline">{f.q}</AccordionTrigger>
                <AccordionContent className="max-w-prose pb-4 text-[0.933rem] text-ink-2">{f.a}</AccordionContent>
              </AccordionItem>
            ))}
          </Accordion>
        </section>

        <section id="self-host" className="border-t border-line bg-surface">
          <div className={`${wrap} grid gap-x-14 gap-y-8 py-16 lg:grid-cols-12 lg:py-24`}>
            <div className="lg:col-span-5">
              <h2 className="display text-[clamp(1.9rem,3.4vw,2.75rem)] leading-[1.08]">Run it yourself</h2>
              <p className="mt-4 text-lg text-ink-2">Docker with Compose is all you need. It starts two containers: Postgres, and {APP_NAME} with its web app and MCP endpoint.</p>
              <p className="mt-3 text-ink-2">
                Then open <code className="font-mono text-[0.9em] text-ink">http://localhost:8080</code> and create the admin account.
              </p>
              <div className="mt-7 flex flex-wrap gap-3">
                <a href={LINKS.readme} className={cn(buttonVariants({ size: 'xl' }))}>
                  Read the guide
                </a>
                <a href={demo} className={cn(buttonVariants({ size: 'xl', variant: 'outline' }))}>
                  {HERO.primary}
                </a>
              </div>
            </div>
            <div className="min-w-0 lg:col-span-7">
              <Code label="Quick start">{QUICK_START}</Code>
              <p className="mt-3 text-sm text-ink-3">
                {LICENSE_NAME} licence. The source is on{' '}
                <a href={LINKS.repo} className="text-primary hover:underline">
                  GitHub
                </a>
                .
              </p>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-line">
        <div className={`${wrap} flex flex-wrap items-center gap-x-5 gap-y-2 py-6 text-sm text-ink-2`}>
          <span className="flex items-center gap-2 font-semibold text-ink">
            <Logo size={18} /> {APP_NAME}
          </span>
          <span>Made by {AUTHOR.name}</span>
          <a className="py-3 hover:text-ink hover:underline" href={AUTHOR.github}>
            GitHub
          </a>
          <a className="py-3 hover:text-ink hover:underline" href={AUTHOR.linkedin}>
            LinkedIn
          </a>
          <a className="py-3 hover:text-ink hover:underline" href={AUTHOR.x}>
            X
          </a>
          <span className="flex-1" />
          <a className="py-3 hover:text-ink hover:underline" href={LINKS.license}>
            {LICENSE_NAME} licence
          </a>
        </div>
      </footer>
    </div>
  );
}
