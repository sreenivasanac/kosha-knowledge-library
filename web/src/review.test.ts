import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { allPicked, canGoBack, destinationOf, exceptionsOf, isPicked, keptOutside, pick, pickAll, pickedCount, sendAll, sendOne, type Picks } from './review';

const posts = [1, 2, 3, 4].map((id) => ({ id, canGoBack: id !== 4 }));

describe('approving with a few exceptions', () => {
  it('starts with everything ticked and no exceptions', () => {
    expect(pickedCount(allPicked(), 4)).toBe(4);
    expect(exceptionsOf(allPicked(), posts)).toEqual([]);
  });
  it('sends an unticked post back, or nowhere when it had no place before', () => {
    const p = pick(pick(allPicked(), 2), 4);
    expect(pickedCount(p, 4)).toBe(2);
    expect(exceptionsOf(p, posts)).toEqual([{ item_id: 2, to: 'previous' }, { item_id: 4, to: 'uncategorized' }]);
  });
  it('lets one post differ from the choice for all, until that choice is made again', () => {
    const p = sendOne(pick(pick(allPicked(), 1), 2), 1, 'uncategorized');
    expect(exceptionsOf(p, posts).map((e) => e.to)).toEqual(['uncategorized', 'previous']);
    expect(exceptionsOf(sendAll(p, 'previous'), posts).map((e) => e.to)).toEqual(['previous', 'previous']);
    expect(destinationOf(sendAll(p, 'uncategorized'), 2, true)).toBe('uncategorized');
  });
  it('offers the way back only where it changes something', () => {
    const post = (previous: string | null, ...categories: [string, ...string[]][]) => ({ diff: { previous_stable_id: previous }, categories: categories.map(([stable_id, ...path]) => ({ stable_id, path })) });
    expect(canGoBack(post('cooking', ['rag', 'AI', 'RAG']), ['AI'])).toBe(true);
    expect(canGoBack(post('ai', ['rag', 'AI', 'RAG']), ['AI'])).toBe(true); // it went deeper
    expect(canGoBack(post('rag', ['rag', 'AI', 'RAG'], ['agents', 'AI', 'Agents']), ['AI'])).toBe(true);
    // What the run added is elsewhere. Whatever the run calls the category now, it is the one the post had.
    expect(canGoBack(post('rag', ['rag', 'AI', 'Retrieval'], ['cooking', 'Cooking']), ['AI'])).toBe(false);
    expect(canGoBack(post(null, ['ai', 'AI']), ['AI'])).toBe(false);
  });
  it('knows what a post keeps outside the category', () => {
    const categories = [{ stable_id: 'cooking', path: ['Cooking'] }, { stable_id: 'rag', path: ['AI', 'RAG'] }];
    expect(keptOutside({ categories }, ['AI'])).toEqual([['Cooking']]);
    expect(keptOutside({ categories: categories.slice(1) }, ['AI'])).toEqual([]);
  });
  it('goes from some to all, and from all to none', () => {
    const some = pick(allPicked(), 3);
    const all = pickAll(some, 4);
    expect(pickedCount(all, 4)).toBe(4);
    expect(pickedCount(pickAll(all, 4), 4)).toBe(0);
    expect(exceptionsOf(pick(pickAll(all, 4), 3), posts).map((e) => e.item_id)).toEqual([1, 2, 4]);
  });
  it('every post is either approved or an exception, whatever was clicked', async () => {
    const step = fc.oneof(fc.constant('all' as const), fc.integer({ min: 1, max: 6 }));
    await fc.assert(
      fc.property(fc.array(step, { maxLength: 30 }), (steps) => {
        const every = [1, 2, 3, 4, 5, 6].map((id) => ({ id, canGoBack: true }));
        const p = steps.reduce<Picks>((s, x) => (x === 'all' ? pickAll(s, every.length) : pick(s, x)), allPicked());
        const out = new Set(exceptionsOf(p, every).map((e) => e.item_id));
        expect(every.filter(({ id }) => isPicked(p, id)).length).toBe(pickedCount(p, every.length));
        expect(out.size + pickedCount(p, every.length)).toBe(every.length);
      }),
    );
  });
});
