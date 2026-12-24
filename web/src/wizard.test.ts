import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { mergeSitting, nextOpen } from './wizard';

type Q = { id: number; status: 'open' | 'answered' | 'skipped' };
const open = (...ids: number[]): Q[] => ids.map((id) => ({ id, status: 'open' }));
const answered = (id: number): [number, Q] => [id, { id, status: 'answered' }];

describe('a sitting with the questions', () => {
  it('keeps an answered question in its place, so the count does not move', () => {
    const next = mergeSitting(open(1, 2, 3), open(1, 3), new Map([answered(2)]));
    expect(next.map((q) => [q.id, q.status])).toEqual([[1, 'open'], [2, 'answered'], [3, 'open']]);
  });
  it('drops one that was closed elsewhere and adds a new one at the end', () => {
    expect(mergeSitting(open(1, 2), open(2, 5), new Map()).map((q) => q.id)).toEqual([2, 5]);
  });
  it('shows a reopened question as open again', () => {
    expect(mergeSitting([answered(1)[1]], open(1), new Map([answered(1)]))).toEqual(open(1));
  });
  it('holds every open and every handled question exactly once', async () => {
    const ids = fc.uniqueArray(fc.integer({ min: 1, max: 12 }));
    await fc.assert(
      fc.property(ids, ids, ids, (before, now, done) => {
        const handled = new Map(done.filter((id) => before.includes(id)).map(answered));
        const result = mergeSitting(open(...before), open(...now), handled).map((q) => q.id);
        expect(new Set(result)).toEqual(new Set([...now, ...handled.keys()]));
        expect(result.length).toBe(new Set(result).size);
        const kept = result.filter((id) => before.includes(id));
        expect(kept).toEqual(before.filter((id) => result.includes(id)));
      }),
    );
  });
  it('goes on to the next open question, wrapping to one passed over', () => {
    const q: Q[] = [...open(1), answered(2)[1], ...open(3)];
    expect(nextOpen(q, 1)).toBe(3);
    expect(nextOpen(q, 3)).toBe(1);
    expect(nextOpen([answered(1)[1]], 1)).toBeNull();
  });
});
