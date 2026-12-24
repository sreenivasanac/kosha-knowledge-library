import { expect, test } from 'vitest';
import { EXAMPLES, SAMPLE_POSTS, searchSample, categoryCount } from './samples';

const ids = (q: string, mode?: Parameters<typeof searchSample>[1]) => searchSample(q, mode).posts.map((p) => p.id);

test('qualifiers narrow the sample', () => {
  expect(ids('from:maya has:video')).toEqual([1, 3]);
  expect(ids('category:AI/RAG likes:>500')).toEqual([2, 6, 11]);
  expect(ids('-category:AI')).toEqual([5, 8, 9, 10]);
  expect(ids('')).toHaveLength(SAMPLE_POSTS.length);
});

test('keyword needs every word, in the post or in the text made from its media', () => {
  expect(ids('recall', 'keyword')).toEqual([11]);
  expect(ids('sunset', 'keyword')).toEqual([5]);
  expect(ids('sunset behind a temple tower', 'keyword')).toEqual([5]);
  expect(searchSample('quantum gravity', 'keyword')).toMatchObject({ noWords: true, posts: [] });
});

test('the three modes differ on a question no post words the same way', () => {
  const q = EXAMPLES[0].query;
  expect(ids(q, 'keyword')).toEqual([]);
  expect(ids(q, 'semantic')[0]).toBe(1);
  expect(ids(q, 'hybrid')[0]).toBe(1);
  expect(searchSample(q, 'semantic').byMeaning.has(1)).toBe(true);
});

test('every example returns something in its own mode', () => {
  for (const e of EXAMPLES) expect(searchSample(e.query, e.mode).posts.length).toBeGreaterThan(0);
});

test('a category counts what sits beneath it', () => {
  expect(categoryCount('AI')).toBe(8);
});
