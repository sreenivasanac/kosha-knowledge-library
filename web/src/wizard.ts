/** The order of one sitting with the agent's questions, kept free of React and the network so it can be tested. */
interface Asked {
  id: number;
  status: 'open' | 'answered' | 'skipped';
}

/**
 * The server sends only open questions, so an answered one drops out of its list. The sitting keeps it, in
 * its place: "2 of 6" stays 2 of 6, and going back shows the answer. `handled` are the ones dealt with here.
 * A question closed somewhere else leaves, and a new one joins at the end.
 */
export function mergeSitting<Q extends Asked>(sitting: readonly Q[], open: readonly Q[], handled: ReadonlyMap<number, Q>): Q[] {
  const now = new Map(open.map((q) => [q.id, q]));
  const known = new Set(sitting.map((q) => q.id));
  return [...sitting.flatMap((q) => now.get(q.id) ?? handled.get(q.id) ?? []), ...open.filter((q) => !known.has(q.id))];
}

/** After an answer: the next question still open, looking forward first and then from the start. Null when all are done. */
export function nextOpen(sitting: readonly Asked[], from: number): number | null {
  const at = sitting.findIndex((q) => q.id === from);
  return [...sitting.slice(at + 1), ...sitting.slice(0, Math.max(at, 0))].find((q) => q.status === 'open')?.id ?? null;
}
