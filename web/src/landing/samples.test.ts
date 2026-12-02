import { expect, test } from 'vitest';
import { EXAMPLES, SAMPLE_POSTS, searchSample, tagCount } from './samples';

const ids = (q: string) => searchSample(q).posts.map((p) => p.id);

test('qualifiers narrow the sample', () => {
  expect(ids('from:maya has:video')).toEqual([1, 3]);
  expect(ids('#AI/RAG likes:>500')).toEqual([2, 6, 11]);
  expect(ids('-#AI')).toEqual([5, 8, 9, 10]);
  expect(ids('')).toHaveLength(SAMPLE_POSTS.length);
});

test('words match the post and the text made from its media', () => {
  expect(ids('recall')).toEqual([11]);
  expect(ids('temple')).toEqual([5]);
});

test('every example returns something, and a meaning example returns its stored posts', () => {
  for (const e of EXAMPLES) expect(searchSample(e.query).posts.length).toBeGreaterThan(0);
  expect(searchSample(EXAMPLES[0].query)).toMatchObject({ byMeaning: true });
});

test('free text with no match is left to the server', () => {
  expect(searchSample('quantum gravity')).toMatchObject({ needsServer: true, posts: [] });
});

test('a tag counts what sits beneath it', () => {
  expect(tagCount('AI')).toBe(8);
});
