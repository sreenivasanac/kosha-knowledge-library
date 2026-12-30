/** /organize: what an organizing agent needs to know from you, one question at a time. */
import { useMutation, useQuery, useQueryClient, keepPreviousData } from '@tanstack/react-query';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { Check, ChevronLeft, ChevronRight } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Kbd } from '@/components/ui/kbd';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { cn } from '@/lib/utils';
import { api, type Item } from './api';
import { shortDate } from './format';
import { Avatar } from './ItemCard';
import { formatKeys } from './keymap';
import { PageHeader } from './PageHeader';
import { questionsQuery, type FeedbackTarget, type Question, type QuestionList, type QuestionStatus } from './taxonomy';
import { CopyRow, ErrorNote, Hint, IS_MAC, useBindings, usePageHandlers } from './ui';
import { toast } from './store';
import { mergeSitting, nextOpen } from './wizard';

/** The posts a question is about: enough of each to decide, and a click opens it in the library. */
function Samples({ items, onOpen }: { items: Item[]; onOpen: (id: number) => void }) {
  if (!items.length) return null;
  return (
    <ul aria-label="Example posts" className="divide-y divide-line border-y border-line">
      {items.map((i) => (
        <li key={i.id}>
          <button onClick={() => onOpen(i.id)} className="flex w-full items-start gap-2.5 py-2 text-left hover:bg-sunken/60">
            <Avatar author={i.author} size={24} />
            <span className="min-w-0 flex-1 text-sm">
              <span className="flex gap-2">
                <span className="truncate font-medium">{i.author.name ?? i.author.handle ?? 'Unknown author'}</span>
                <span className="shrink-0 text-ink-3">{shortDate(i.posted_at)}</span>
              </span>
              <span className="line-clamp-2 break-words text-ink-2">{(i.title ? `${i.title}. ` : '') + (i.body ?? '')}</span>
            </span>
            {i.media[0] && <img src={i.media[0].preview_url ?? i.media[0].url} alt="" className="h-12 w-16 shrink-0 rounded-sm bg-sunken object-cover" />}
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The keys that pick an option; the same three that file a post. */
const OPTION_KEYS = ['item.file1', 'item.file2', 'item.file3'];
/** What was ticked and typed but not sent, by question: looking at another question must not lose it. */
const drafts = new Map<number, { picked: string[]; text: string; targets: FeedbackTarget[] }>();

const ORGANIZE_CHIPS: { id: FeedbackTarget; label: string }[] = [
  { id: 'ade_steer', label: 'This run' },
  { id: 'smriti_memory', label: 'smriti-memory' },
  { id: 'playbook', label: 'PLAYBOOK.md proposal' },
];

function AnswerForm({ q, onDone, keys }: { q: Question; onDone: (answered: Question) => void; keys?: Record<string, () => void> }) {
  const client = useQueryClient();
  const bindings = useBindings();
  const saved = { picked: q.selected_options, text: q.answer_text ?? '', targets: (q.targets?.length ? q.targets : ['ade_steer']) as FeedbackTarget[] };
  const [draft, setDraft] = useState(() => drafts.get(q.id) ?? saved);
  const { picked, text, targets } = draft;
  const edit = (patch: Partial<typeof draft>) => {
    const next = { ...draft, ...patch };
    drafts.set(q.id, next);
    setDraft(next);
  };
  const toggle = (label: string) => edit({ picked: picked.includes(label) ? picked.filter((p) => p !== label) : q.kind === 'single' ? [label] : [...picked, label] });
  const toggleTarget = (t: FeedbackTarget) => {
    const next = targets.includes(t) ? targets.filter((x) => x !== t) : [...targets, t];
    edit({ targets: next.length ? next : ['ade_steer'] });
  };

  const send = useMutation({
    mutationFn: (what: 'answer' | 'skip') =>
      api<Question>(`/api/intent/questions/${q.id}/${what}`, {
        method: 'POST',
        body: what === 'answer' ? { selected_options: picked, answer_text: text.trim(), targets } : undefined,
      }),
    onSuccess: (answered, what) => {
      drafts.delete(q.id);
      toast(what === 'answer' ? 'Answer saved' : 'Skipped. It waits under Skipped.');
      // Out of the open list at once, so the page does not show it as open until the server is asked again.
      client.setQueryData<QuestionList>(['questions', 'open'], (list) => list && { ...list, questions: list.questions.filter((o) => o.id !== q.id) });
      for (const key of ['questions', 'taxonomy']) void client.invalidateQueries({ queryKey: [key] });
      onDone(answered);
    },
  });
  const changed = q.status !== 'answered' || JSON.stringify([picked, text.trim()]) !== JSON.stringify([saved.picked, saved.text]);
  const ready = (picked.length > 0 || !!text.trim()) && changed && !send.isPending;

  usePageHandlers({ ...keys, ...Object.fromEntries(OPTION_KEYS.map((id, i) => [id, () => q.options[i] && toggle(q.options[i].label)])) });

  const option = (o: Question['options'][number], i: number, control: ReactNode) => {
    const on = picked.includes(o.label);
    return (
      <label key={o.label} className={cn('flex min-h-11 cursor-pointer items-start gap-2.5 rounded-md border px-3 py-2.5 text-sm', on ? 'border-primary bg-accent' : 'border-line hover:border-ink-3')}>
        <span className="mt-0.5 grid shrink-0">{control}</span>
        <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
          <span className={cn('block font-medium', on && 'text-primary')}>{o.label}</span>
          {o.description && <span className="block text-ink-2">{o.description}</span>}
        </span>
        {OPTION_KEYS[i] && <Kbd className="max-sm:hidden">{formatKeys(bindings[OPTION_KEYS[i]], IS_MAC)}</Kbd>}
      </label>
    );
  };

  return (
    <form
      className="space-y-3"
      onSubmit={(e) => (e.preventDefault(), ready && send.mutate('answer'))}
      onKeyDown={(e) => e.key === 'Enter' && (e.metaKey || e.ctrlKey) && (e.preventDefault(), e.currentTarget.requestSubmit())}
    >
      {q.kind === 'single' && (
        <div>
          <RadioGroup aria-label={q.question} value={picked[0] ?? ''} onValueChange={(v) => edit({ picked: [String(v)] })} disabled={send.isPending} className="gap-1.5">
            {q.options.map((o, i) => option(o, i, <RadioGroupItem value={o.label} className="border-ink-3" />))}
          </RadioGroup>
          {/* A radio cannot be unticked, and a note may be the whole answer. */}
          {picked.length > 0 && (
            <Button variant="ghost" className="mt-1 px-2 text-ink-2 max-sm:h-11" onClick={() => edit({ picked: [] })}>
              Clear choice
            </Button>
          )}
        </div>
      )}
      {q.kind === 'multi' && (
        <fieldset className="grid min-w-0 grid-cols-1 gap-1.5" disabled={send.isPending}>
          <legend className="mb-1.5 text-sm text-ink-2">Choose any that apply</legend>
          {q.options.map((o, i) => option(o, i, <Checkbox checked={picked.includes(o.label)} onCheckedChange={() => toggle(o.label)} className="border-ink-3" />))}
        </fieldset>
      )}
      <label className="grid gap-1 text-sm">
        <span className="font-medium">{q.kind === 'text' ? 'Your answer' : 'Your thinking / nuance (dictation-friendly)'}</span>
        <Textarea rows={q.kind === 'text' ? 4 : 3} className="w-full" value={text} onChange={(e) => edit({ text: e.target.value })} disabled={send.isPending} />
      </label>
      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Destination chips">
        <span className="text-xs text-ink-3">Apply to:</span>
        {ORGANIZE_CHIPS.map((c) => {
          const on = targets.includes(c.id);
          return (
            <button
              key={c.id}
              type="button"
              disabled={send.isPending}
              aria-pressed={on}
              onClick={() => toggleTarget(c.id)}
              className={cn(
                'min-h-[36px] rounded-full border px-2.5 py-0.5 text-xs font-medium max-sm:min-h-[44px]',
                on ? 'border-primary bg-accent text-primary' : 'border-line bg-surface text-ink-2 hover:border-ink-3',
              )}
            >
              {on && <Check size={11} className="mr-1 inline" aria-hidden />}
              {c.label}
            </button>
          );
        })}
      </div>
      {send.error && <ErrorNote error={send.error} />}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" className="h-9 max-sm:h-11 max-sm:flex-1" disabled={!ready}>
          {send.isPending && send.variables === 'answer' ? 'Saving…' : q.status === 'answered' ? 'Change answer' : 'Submit answer'}
          <Kbd className="border-primary-foreground/40 bg-transparent text-primary-foreground max-sm:hidden">{IS_MAC ? '⌘↵' : 'Ctrl ↵'}</Kbd>
        </Button>
        {q.status === 'open' && (
          <Button variant="ghost" className="h-9 max-sm:h-11 max-sm:px-5" disabled={send.isPending} onClick={() => send.mutate('skip')}>
            Skip
          </Button>
        )}
      </div>
    </form>
  );
}

/** One question with what is needed to answer it: why it is asked, the posts it is about, and the form. */
function QuestionCard({ q, top, onDone, onOpen, keys }: { q: Question; top: ReactNode; onDone: (answered: Question) => void; onOpen: (id: number) => void; keys?: Record<string, () => void> }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const shown = useRef(q.id);
  // Moving to another question puts a keyboard or screen reader at its start.
  useEffect(() => {
    if (shown.current !== q.id) heading.current?.focus();
    shown.current = q.id;
  }, [q.id]);
  return (
    <section aria-label="Question" className="space-y-4 rounded-lg border border-line bg-surface p-4">
      {top}
      <div className="space-y-1.5">
        {q.status === 'open' && q.parked_count > 0 && (
          <p className="w-fit rounded-sm bg-accent px-1.5 py-0.5 text-xs font-medium text-primary">
            {q.parked_count.toLocaleString()} post{q.parked_count === 1 ? ' waits' : 's wait'} for this
          </p>
        )}
        <h2 ref={heading} tabIndex={-1} className="text-balance break-words font-semibold leading-snug outline-none">{q.question}</h2>
        {q.context_summary && <p className="break-words text-sm text-ink-2">{q.context_summary}</p>}
      </div>
      <Samples items={q.sample_items} onOpen={onOpen} />
      {q.status === 'answered' && q.applied_rule && (
        <dl className="text-sm">
          <dt className="text-ink-3">Rule now in use</dt>
          <dd className="break-words">{q.applied_rule}</dd>
        </dl>
      )}
      <AnswerForm key={q.id} q={q} onDone={onDone} keys={keys} />
    </section>
  );
}

const answerOf = (q: Question) => (q.status === 'skipped' ? 'Skipped' : [...q.selected_options, q.answer_text].filter(Boolean).join('. '));

/** Questions as rows that open: the answered and skipped ones, and the end of a sitting. */
function QuestionRows({ label, questions, onPick }: { label: string; questions: Question[]; onPick: (id: number) => void }) {
  return (
    <ul aria-label={label} className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-surface">
      {questions.map((q) => (
        <li key={q.id}>
          <button onClick={() => onPick(q.id)} className="flex w-full items-center gap-3 px-4 py-3 text-left text-sm hover:bg-sunken/60">
            <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
              <span className="block font-medium">{q.question}</span>
              {q.status === 'answered' && <span className="line-clamp-2 text-ink-2">{answerOf(q)}</span>}
            </span>
            <ChevronRight size={16} aria-hidden className="shrink-0 text-ink-3" />
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The open questions one at a time. An answered one stays in its place until you leave, so the count holds and you can go back. */
function Wizard({ open, at, go, onOpen }: { open: Question[]; at?: number; go: (id?: number) => void; onOpen: (id: number) => void }) {
  const [handled, setHandled] = useState<ReadonlyMap<number, Question>>(new Map());
  const [sitting, setSitting] = useState(open);
  const [seen, setSeen] = useState({ open, handled });
  // The list grows and shrinks with what the server and this page say; adjusted while rendering, so no frame shows the old one.
  if (seen.open !== open || seen.handled !== handled) {
    setSeen({ open, handled });
    setSitting(mergeSitting(sitting, open, handled));
  }
  const current = sitting.find((q) => q.id === at) ?? sitting.find((q) => q.status === 'open');
  if (!sitting.length) return <Nothing show="open" />;
  if (!current)
    return (
      <div className="space-y-3">
        <div>
          <h2 className="font-semibold">That was the last question</h2>
          <p className="text-sm text-ink-2">Your agent reads these the next time it organizes. Open one to change your answer.</p>
        </div>
        <QuestionRows label="Your answers" questions={sitting} onPick={go} />
      </div>
    );
  const index = sitting.indexOf(current);
  const [previous, next] = [sitting[index - 1], sitting[index + 1]];
  const keys = { 'move.prev': () => previous && go(previous.id), 'move.next': () => next && go(next.id) };
  return (
    <QuestionCard
      q={current}
      onOpen={onOpen}
      keys={keys}
      onDone={(answered) => {
        const after = sitting.map((q) => (q.id === answered.id ? answered : q));
        setHandled(new Map([...handled, [answered.id, answered]]));
        go(nextOpen(after, answered.id) ?? undefined);
      }}
      top={
        <div className="space-y-2">
          <div className="flex items-center gap-1">
            <p className="flex-1 text-sm tabular-nums text-ink-2">
              Question {index + 1} of {sitting.length}
            </p>
            <Hint label="Previous question" action="move.prev">
              <Button variant="ghost" size="icon" className="max-sm:size-11" aria-label="Previous question" disabled={!previous} onClick={keys['move.prev']}>
                <ChevronLeft size={16} />
              </Button>
            </Hint>
            <Hint label="Next question" action="move.next">
              <Button variant="ghost" size="icon" className="max-sm:size-11" aria-label="Next question" disabled={!next} onClick={keys['move.next']}>
                <ChevronRight size={16} />
              </Button>
            </Hint>
          </div>
          {/* The same count as a picture: done, here, still to come. */}
          <div aria-hidden className="flex gap-1">
            {sitting.map((q) => (
              <span key={q.id} className={cn('h-1 flex-1 rounded-full', q === current ? 'bg-primary' : q.status === 'open' ? 'bg-line' : 'bg-primary/40')} />
            ))}
          </div>
        </div>
      }
    />
  );
}

const EMPTY: Record<QuestionStatus, [string, string]> = {
  open: ['No open questions', 'When an agent organizing your library is unsure where something belongs, it asks here.'],
  answered: ['Nothing answered yet', 'Your answers and the rules made from them are kept here.'],
  skipped: ['Nothing skipped', 'A skipped question waits here, and you can still answer it.'],
};
const Nothing = ({ show }: { show: QuestionStatus }) => (
  <div className="rounded-lg border border-dashed border-line px-6 py-12 text-center">
    <p className="font-semibold">{EMPTY[show][0]}</p>
    <p className="mx-auto mt-1 max-w-md text-sm text-ink-2">{EMPTY[show][1]}</p>
  </div>
);

export function OrganizePage() {
  const navigate = useNavigate();
  const search = useSearch({ from: '/app/organize' });
  const show = search.show ?? 'open';
  // The other list stays while the next loads, for its counts only.
  const query = useQuery({ ...questionsQuery(show), placeholderData: keepPreviousData });
  const data = query.data;
  const questions = query.isPlaceholderData ? undefined : data?.questions;
  const go = (to: QuestionStatus, question?: number) => void navigate({ to: '/organize', search: { show: to === 'open' ? undefined : to, question } });
  const openItem = (id: number) => void navigate({ to: '/', search: { item: id } });
  const count = { open: data?.open_count, answered: data?.answered_count, skipped: data?.skipped_count };
  const picked = show === 'open' ? undefined : questions?.find((q) => q.id === search.question);

  return (
    <div className="mx-auto max-w-[calc(680px+2.5rem)] px-3 py-4 sm:px-5">
      <PageHeader title="Organize" />
      <ToggleGroup aria-label="Which questions" value={[show]} onValueChange={(v) => v[0] && go(v[0] as QuestionStatus)} spacing={1} className="mb-4">
        {(['open', 'answered', 'skipped'] as const).map((s) => (
          <ToggleGroupItem key={s} value={s} className="capitalize text-ink-2 aria-pressed:bg-accent aria-pressed:text-primary max-sm:h-11">
            {s} <span className="min-w-3 text-xs font-normal tabular-nums">{count[s]?.toLocaleString()}</span>
          </ToggleGroupItem>
        ))}
      </ToggleGroup>

      {query.error ? (
        <ErrorNote error={query.error} retry={() => void query.refetch()} />
      ) : !questions ? (
        <Skeleton className="h-[32rem] rounded-lg" aria-busy="true" aria-label="Loading questions" />
      ) : show === 'open' ? (
        <Wizard open={questions} at={search.question} go={(id) => go('open', id)} onOpen={openItem} />
      ) : picked ? (
        <QuestionCard
          q={picked}
          onOpen={openItem}
          onDone={() => go(show)}
          top={
            <Button variant="ghost" className="-ml-2 px-2 max-sm:h-11" onClick={() => go(show)}>
              <ChevronLeft size={16} /> All {show}
            </Button>
          }
        />
      ) : questions.length ? (
        <QuestionRows label={`${show} questions`} questions={questions} onPick={(id) => go(show, id)} />
      ) : (
        <Nothing show={show} />
      )}

      {data && (
        <section className="mt-8 space-y-1.5" aria-label="Your profile file">
          <p className="text-sm text-ink-2">Lasting preferences live in a file on your computer. Edit it there:</p>
          <CopyRow value={data.local_profile_path} what="the path" />
        </section>
      )}
    </div>
  );
}
