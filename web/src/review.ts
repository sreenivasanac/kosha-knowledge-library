/** Approving a category's posts: everything is ticked to begin with, and only the few that do not belong are unticked. No React here, so it can be tested. */
import type { ItemCategory, ItemDiff } from './taxonomy';

/** Where an unticked post goes: back where the library has it now, or out of every category. */
export type Destination = 'previous' | 'uncategorized';
export interface Picks {
  /** Whether a post nobody touched is ticked. "Select all" and "select none" set it, for the pages not loaded as well. */
  all: boolean;
  /** The posts that differ from `all`. */
  flipped: ReadonlySet<number>;
  /** Where unticked posts go, unless one of them says otherwise. */
  to: Destination;
  own: ReadonlyMap<number, Destination>;
}
export const allPicked = (to: Destination = 'previous'): Picks => ({ all: true, flipped: new Set(), to, own: new Map() });

export const isPicked = (p: Picks, id: number) => p.all !== p.flipped.has(id);
export const pickedCount = (p: Picks, total: number) => (p.all ? total - p.flipped.size : p.flipped.size);
/** The one box above the list. A mixed state goes to all first: the fast way back to approving everything. */
export const pickAll = (p: Picks, total: number): Picks => ({ ...p, all: pickedCount(p, total) < total, flipped: new Set() });
export function pick(p: Picks, id: number): Picks {
  const flipped = new Set(p.flipped);
  if (!flipped.delete(id)) flipped.add(id);
  return { ...p, flipped };
}
/** One choice for every unticked post; it replaces what single posts said before. */
export const sendAll = (p: Picks, to: Destination): Picks => ({ ...p, to, own: new Map() });
export const sendOne = (p: Picks, id: number, to: Destination): Picks => ({ ...p, own: new Map([...p.own, [id, to]]) });
/** Whether a post unticked in the category at `branch` can go back to its main category in the library: the run has that one too,
 *  and going back is a change. A post the run left where it was in this branch has no other place to return to. */
type Filed = { diff?: Pick<ItemDiff, 'previous_stable_id'> | null; categories?: Pick<ItemCategory, 'stable_id' | 'path'>[] };
const isInside = (path: string[], branch: string[]) => branch.every((name, i) => name === path[i]);
export const canGoBack = ({ diff, categories = [] }: Filed, branch: string[]) =>
  !!diff?.previous_stable_id && categories.some((c) => isInside(c.path, branch) && c.stable_id !== diff.previous_stable_id);
/** What a post keeps when it is taken out of the category at `branch` with everything inside it. */
export const keptOutside = ({ categories = [] }: Filed, branch: string[]) => categories.filter((c) => !isInside(c.path, branch)).map((c) => c.path);
/** A post that was nowhere before, or whose category this run dropped, can only become uncategorized. */
export const destinationOf = (p: Picks, id: number, canGoBack: boolean): Destination => (canGoBack ? (p.own.get(id) ?? p.to) : 'uncategorized');

/** What the server is told: the unticked posts out of all the ids in view, each with where it goes. */
export const exceptionsOf = (p: Picks, posts: Iterable<{ id: number; canGoBack: boolean }>) =>
  [...posts].filter(({ id }) => !isPicked(p, id)).map(({ id, canGoBack }) => ({ item_id: id, to: destinationOf(p, id, canGoBack) }));
