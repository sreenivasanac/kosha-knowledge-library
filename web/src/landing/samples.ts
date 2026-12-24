/**
 * The sample library behind the landing page's search demo, and the small
 * matcher that searches it in the browser. The people and posts are invented.
 * The real grammar and ranking live on the server; this covers only what the
 * demo shows: a few qualifiers, a category, words, and a stand-in for meaning.
 *
 * Meaning cannot be searched in the page (it needs the embedding model), so
 * each post lists a few words it is about but does not say (`about`). A
 * meaning search matches those as well; the caption under the demo says so.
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
  /** Words the post is about without using them: the demo's stand-in for search by meaning. */
  about?: string;
  /** Main category path. */
  category: string;
  likes: number;
  date: string;
}

export const SAMPLE_POSTS: SamplePost[] = [
  { id: 1, author: 'Maya Okafor', handle: 'maya', source: 'x', type: 'video', text: 'Recorded my talk on why long-running assistants lose the thread after an hour, and three ways to stop it.', media: 'A conference talk. The speaker shows how an assistant drops early instructions as its context fills, then compares summarising, retrieval and a scratchpad file.', about: 'forget forgets memory remember context agents instructions told', category: 'AI/Agents', likes: 2140, date: 'Oct 12' },
  { id: 2, author: 'Tomás Rivera', handle: 'tomas', source: 'x', type: 'text', text: 'Hybrid search beat pure vector search on every one of our 40 test questions. Keyword match still matters for names and error codes.', about: 'retrieval rag embeddings ranking evaluation', category: 'AI/RAG & Search', likes: 912, date: 'Sep 30' },
  { id: 3, author: 'Maya Okafor', handle: 'maya', source: 'x', type: 'video', text: 'Six minutes on prompt caching: what gets cached, what breaks the cache, what it saves.', media: 'A screen recording with voice-over. Explains that a cached prefix must be byte-identical, and shows the bill before and after.', about: 'cost price cheaper tokens llm api', category: 'AI/Prompting & Evals', likes: 1503, date: 'Sep 18' },
  { id: 4, author: 'Ines Park', handle: 'ines', source: 'linkedin', type: 'image', text: 'Our evaluation set, one page.', media: 'A table of 12 evaluation questions with pass rates per model. The lowest scores are on questions that need two documents.', about: 'benchmark results accuracy testing', category: 'AI/Prompting & Evals', likes: 388, date: 'Sep 02' },
  { id: 5, author: 'Arun Selvam', handle: 'arun', source: 'x', type: 'video', text: 'Evening in Madurai 🌅', media: 'A sunset filmed from a rooftop: the sun goes down directly behind the tower of a large temple.', about: 'india travel dusk evening gopuram', category: 'Travel', likes: 96, date: 'Aug 21' },
  { id: 6, author: 'Lena Fischer', handle: 'lena', source: 'x', type: 'link', text: 'The clearest write-up I have read on re-ranking: when it helps, when it only adds latency.', about: 'reranker retrieval rag ranking speed', category: 'AI/RAG & Search', likes: 640, date: 'Aug 14' },
  { id: 7, author: 'Tomás Rivera', handle: 'tomas', source: 'x', type: 'text', text: 'Stop giving agents thirty tools. Give them one tool that composes, like a shell pipe.', about: 'mcp pipeline composable design agents', category: 'AI/Agents', likes: 3320, date: 'Aug 03' },
  { id: 8, author: 'Priya Nair', handle: 'priya', source: 'linkedin', type: 'text', text: 'What I ask in every design review: what does this screen look like with no data, and with ten thousand rows?', about: 'empty states edge cases ux interface', category: 'Design & Frontend', likes: 1270, date: 'Jul 27' },
  { id: 9, author: 'Jonas Weber', handle: 'jonas', source: 'x', type: 'image', text: 'Type scale I keep coming back to.', media: 'A specimen sheet: five sizes from 13 to 56 px, each with its line height and letter spacing.', about: 'typography fonts design', category: 'Design & Frontend', likes: 804, date: 'Jul 15' },
  { id: 10, author: 'Ines Park', handle: 'ines', source: 'linkedin', type: 'text', text: 'Negotiating an offer: ask for the band first, then talk about the number.', about: 'salary pay job interview', category: 'Career', likes: 455, date: 'Jun 30' },
  { id: 11, author: 'Lena Fischer', handle: 'lena', source: 'x', type: 'video', text: 'Chunking demo. Watch what happens to recall when the chunk size doubles.', media: 'A notebook walkthrough. Recall drops from 0.81 to 0.64 when chunks grow from 400 to 800 tokens on a legal-contracts set.', about: 'retrieval rag evaluation measured results', category: 'AI/RAG & Search', likes: 721, date: 'Jun 11' },
  { id: 12, author: 'Arun Selvam', handle: 'arun', source: 'x', type: 'text', text: 'Self-hosting notes: Postgres with pgvector handled 30,000 items on a small server without an approximate index.', about: 'database vectors embeddings deploy server', category: 'AI/RAG & Search', likes: 233, date: 'May 29' },
];

/** The sample category tree: path and depth, in display order. Counts are computed from the posts. */
export const SAMPLE_CATEGORIES: { path: string; name: string; depth: number }[] = [
  { path: 'AI', name: 'AI', depth: 0 },
  { path: 'AI/Agents', name: 'Agents', depth: 1 },
  { path: 'AI/RAG & Search', name: 'RAG & Search', depth: 1 },
  { path: 'AI/Prompting & Evals', name: 'Prompting & Evals', depth: 1 },
  { path: 'Design & Frontend', name: 'Design & Frontend', depth: 0 },
  { path: 'Career', name: 'Career', depth: 0 },
  { path: 'Travel', name: 'Travel', depth: 0 },
];
export const categoryCount = (path: string) => SAMPLE_POSTS.filter((p) => p.category === path || p.category.startsWith(`${path}/`)).length;

export type DemoMode = 'hybrid' | 'keyword' | 'semantic';
export interface Example {
  label: string;
  query: string;
  mode: DemoMode;
  /** Shown above the results: what this example demonstrates. */
  note: string;
}
export const EXAMPLES: Example[] = [
  { label: 'By meaning', query: 'why agents forget what you told them', mode: 'semantic', note: 'No post uses these words. The first result says “lose the thread”. Switch to Keyword and it finds nothing.' },
  { label: 'Inside a video', query: 'sunset behind a temple tower', mode: 'hybrid', note: 'The post only says “Evening in Madurai”. The match is in what Kosha wrote from its video.' },
  { label: 'Qualifiers', query: 'from:maya has:video', mode: 'keyword', note: 'Filters work as in Gmail. This sample knows author, media, category, source and likes; the app has many more.' },
  { label: 'Category and numbers', query: 'category:AI/RAG likes:>500', mode: 'keyword', note: 'A category includes everything beneath it. Numbers take comparisons.' },
];

export interface DemoResult {
  posts: SamplePost[];
  /** Ids of the posts found by meaning: they do not contain every word. */
  byMeaning: Set<number>;
  /** Free text that matched nothing in this mode. */
  noWords: boolean;
}

/** Words too common to search for. */
const STOP = new Set('a an and are as at be by for from how i in is it of on or that the them this to was what when where which who why with you your'.split(' '));
const said = (p: SamplePost) => `${p.text} ${p.media ?? ''} ${p.author} ${p.category}`.toLowerCase();

/**
 * The posts a bar text selects. Qualifiers narrow first. Then the words:
 * Keyword keeps posts that contain every word; Meaning ranks posts by how many
 * words they say or are about; Hybrid lists the keyword matches, then the rest
 * of the meaning matches.
 */
export function searchSample(query: string, mode: DemoMode = 'hybrid'): DemoResult {
  let posts = SAMPLE_POSTS;
  const words: string[] = [];
  for (const t of tokenize(query.trim())) {
    const value = (t.value ?? '').toLowerCase();
    const keep = (test: (p: SamplePost) => boolean) => (posts = posts.filter((p) => test(p) !== t.negated));
    if (t.kind === 'qualifier' && t.key === 'category') keep((p) => p.category.toLowerCase().startsWith(value));
    else if (t.kind === 'qualifier' && t.key === 'from') keep((p) => value.split(',').includes(p.handle));
    else if (t.kind === 'qualifier' && (t.key === 'has' || t.key === 'type')) keep((p) => p.type === value);
    else if (t.kind === 'qualifier' && t.key === 'source') keep((p) => p.source === value);
    else if (t.kind === 'qualifier' && t.key === 'likes') {
      const m = /^(>=|<=|>|<)?(\d+)$/.exec(value);
      if (m) keep((p) => (m[1] === '<' ? p.likes < +m[2] : m[1] === '<=' ? p.likes <= +m[2] : m[1] === '>=' ? p.likes >= +m[2] : m[1] === '>' ? p.likes > +m[2] : p.likes === +m[2]));
    } else if (t.kind === 'text' && value) {
      if (t.negated) keep((p) => said(p).includes(value));
      else words.push(...value.split(/[^\p{L}\p{N}]+/u).filter((w) => w && !STOP.has(w)));
    }
  }
  if (!words.length) return { posts, byMeaning: new Set(), noWords: false };

  const keyword = posts.filter((p) => words.every((w) => said(p).includes(w)));
  if (mode === 'keyword') return { posts: keyword, byMeaning: new Set(), noWords: keyword.length === 0 };
  const score = (p: SamplePost) => words.filter((w) => `${said(p)} ${p.about ?? ''}`.includes(w)).length;
  const meaning = posts.filter((p) => score(p) > 0).sort((a, b) => score(b) - score(a));
  const ranked = mode === 'semantic' ? meaning : [...keyword, ...meaning.filter((p) => !keyword.includes(p))];
  return { posts: ranked, byMeaning: new Set(ranked.filter((p) => !keyword.includes(p)).map((p) => p.id)), noWords: ranked.length === 0 };
}
