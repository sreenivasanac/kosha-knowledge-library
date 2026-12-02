/**
 * The sample library behind the landing page's search demo, and the small
 * matcher that searches it in the browser. The people and posts are invented.
 * The real grammar and ranking live on the server; this covers only what the
 * demo shows: a few qualifiers, a tag, and words.
 */
import { tokenize } from '../query';

export type SampleType = 'text' | 'video' | 'image' | 'link';
export interface SamplePost {
  id: number;
  author: string;
  handle: string;
  source: 'x' | 'linkedin';
  type: SampleType;
  text: string;
  /** What Kosha wrote from the picture or video, when the post has one. */
  media?: string;
  /** Primary tag path. */
  tag: string;
  likes: number;
  date: string;
}

export const SAMPLE_POSTS: SamplePost[] = [
  { id: 1, author: 'Maya Okafor', handle: 'maya', source: 'x', type: 'video', text: 'Recorded my talk on why long-running assistants lose the thread after an hour, and three ways to stop it.', media: 'A conference talk. The speaker shows how an assistant drops early instructions as its context fills, then compares summarising, retrieval and a scratchpad file.', tag: 'AI/Agents', likes: 2140, date: 'Oct 12' },
  { id: 2, author: 'Tomás Rivera', handle: 'tomas', source: 'x', type: 'text', text: 'Hybrid search beat pure vector search on every one of our 40 test questions. Keyword match still matters for names and error codes.', tag: 'AI/RAG & Search', likes: 912, date: 'Sep 30' },
  { id: 3, author: 'Maya Okafor', handle: 'maya', source: 'x', type: 'video', text: 'Six minutes on prompt caching: what gets cached, what breaks the cache, what it saves.', media: 'A screen recording with voice-over. Explains that a cached prefix must be byte-identical, and shows the bill before and after.', tag: 'AI/Prompting & Evals', likes: 1503, date: 'Sep 18' },
  { id: 4, author: 'Ines Park', handle: 'ines', source: 'linkedin', type: 'image', text: 'Our evaluation set, one page.', media: 'A table of 12 evaluation questions with pass rates per model. The lowest scores are on questions that need two documents.', tag: 'AI/Prompting & Evals', likes: 388, date: 'Sep 02' },
  { id: 5, author: 'Arun Selvam', handle: 'arun', source: 'x', type: 'video', text: 'Evening in Madurai 🌅', media: 'The sun setting directly behind the tower of a large temple, filmed from a rooftop.', tag: 'Travel', likes: 96, date: 'Aug 21' },
  { id: 6, author: 'Lena Fischer', handle: 'lena', source: 'x', type: 'link', text: 'The clearest write-up I have read on re-ranking: when it helps, when it only adds latency.', tag: 'AI/RAG & Search', likes: 640, date: 'Aug 14' },
  { id: 7, author: 'Tomás Rivera', handle: 'tomas', source: 'x', type: 'text', text: 'Stop giving agents thirty tools. Give them one tool that composes, like a shell pipe.', tag: 'AI/Agents', likes: 3320, date: 'Aug 03' },
  { id: 8, author: 'Priya Nair', handle: 'priya', source: 'linkedin', type: 'text', text: 'What I ask in every design review: what does this screen look like with no data, and with ten thousand rows?', tag: 'Design & Frontend', likes: 1270, date: 'Jul 27' },
  { id: 9, author: 'Jonas Weber', handle: 'jonas', source: 'x', type: 'image', text: 'Type scale I keep coming back to.', media: 'A specimen sheet: five sizes from 13 to 56 px, each with its line height and letter spacing.', tag: 'Design & Frontend', likes: 804, date: 'Jul 15' },
  { id: 10, author: 'Ines Park', handle: 'ines', source: 'linkedin', type: 'text', text: 'Negotiating an offer: ask for the band first, then talk about the number.', tag: 'Career', likes: 455, date: 'Jun 30' },
  { id: 11, author: 'Lena Fischer', handle: 'lena', source: 'x', type: 'video', text: 'Chunking demo. Watch what happens to recall when the chunk size doubles.', media: 'A notebook walkthrough. Recall drops from 0.81 to 0.64 when chunks grow from 400 to 800 tokens on a legal-contracts set.', tag: 'AI/RAG & Search', likes: 721, date: 'Jun 11' },
  { id: 12, author: 'Arun Selvam', handle: 'arun', source: 'x', type: 'text', text: 'Self-hosting notes: Postgres with pgvector handled 30,000 items on a small server without an approximate index.', tag: 'AI/RAG & Search', likes: 233, date: 'May 29' },
];

/** The sample tag tree: path and depth, in display order. Counts are computed from the posts. */
export const SAMPLE_TAGS: { path: string; name: string; depth: number }[] = [
  { path: 'AI', name: 'AI', depth: 0 },
  { path: 'AI/Agents', name: 'Agents', depth: 1 },
  { path: 'AI/RAG & Search', name: 'RAG & Search', depth: 1 },
  { path: 'AI/Prompting & Evals', name: 'Prompting & Evals', depth: 1 },
  { path: 'Design & Frontend', name: 'Design & Frontend', depth: 0 },
  { path: 'Career', name: 'Career', depth: 0 },
  { path: 'Travel', name: 'Travel', depth: 0 },
];
export const tagCount = (path: string) => SAMPLE_POSTS.filter((p) => p.tag === path || p.tag.startsWith(`${path}/`)).length;

/**
 * Searches by meaning cannot run in the page (they need the embedding model),
 * so the demo's meaning examples carry their answer: the posts the real
 * search returns for them on this sample, best first.
 */
export interface Example {
  label: string;
  query: string;
  mode: 'hybrid' | 'keyword' | 'semantic';
  /** Shown above the results: what this example demonstrates. */
  note: string;
  byMeaning?: number[];
}
export const EXAMPLES: Example[] = [
  { label: 'By meaning', query: 'why agents forget what you told them', mode: 'semantic', note: 'No post uses these words. The first result says “lose the thread”.', byMeaning: [1, 7] },
  { label: 'Inside a video', query: 'sunset behind a temple tower', mode: 'hybrid', note: 'The post only says “Evening in Madurai”. The match is in what Kosha wrote from its video.', byMeaning: [5] },
  { label: 'Qualifiers', query: 'from:maya has:video', mode: 'keyword', note: 'Filters work as in Gmail: author, media, tag, date, likes.' },
  { label: 'Tag and numbers', query: '#AI/RAG likes:>500', mode: 'keyword', note: 'A tag includes everything beneath it. Numbers take comparisons.' },
];

export interface DemoResult {
  posts: SamplePost[];
  /** True when the posts came from an example's stored meaning search. */
  byMeaning: boolean;
  /** A query the browser demo cannot answer: free text with no word match. */
  needsServer: boolean;
}

const words = (p: SamplePost) => `${p.text} ${p.media ?? ''} ${p.author}`.toLowerCase();

/** The posts a bar text selects. Qualifiers narrow first, then every word must appear. */
export function searchSample(query: string): DemoResult {
  const text = query.trim();
  if (!text) return { posts: SAMPLE_POSTS, byMeaning: false, needsServer: false };
  const example = EXAMPLES.find((e) => e.byMeaning && e.query === text.toLowerCase());
  if (example?.byMeaning) return { posts: example.byMeaning.map((id) => SAMPLE_POSTS.find((p) => p.id === id)!), byMeaning: true, needsServer: false };

  let posts = SAMPLE_POSTS;
  let free = 0;
  for (const t of tokenize(text)) {
    const value = (t.value ?? '').toLowerCase();
    const keep = (test: (p: SamplePost) => boolean) => (posts = posts.filter((p) => test(p) !== t.negated));
    if (t.kind === 'tag') keep((p) => p.tag.toLowerCase().startsWith(value));
    else if (t.kind === 'qualifier' && t.key === 'from') keep((p) => value.split(',').includes(p.handle));
    else if (t.kind === 'qualifier' && (t.key === 'has' || t.key === 'type')) keep((p) => p.type === value);
    else if (t.kind === 'qualifier' && t.key === 'source') keep((p) => p.source === value);
    else if (t.kind === 'qualifier' && t.key === 'likes') {
      const m = /^(>=|<=|>|<)?(\d+)$/.exec(value);
      if (m) keep((p) => (m[1] === '<' ? p.likes < +m[2] : m[1] === '<=' ? p.likes <= +m[2] : m[1] === '>=' ? p.likes >= +m[2] : m[1] === '>' ? p.likes > +m[2] : p.likes === +m[2]));
    } else if (t.kind === 'text' && value) {
      free++;
      keep((p) => words(p).includes(value));
    }
  }
  return { posts, byMeaning: false, needsServer: free > 0 && posts.length === 0 };
}
