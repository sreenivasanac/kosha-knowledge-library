/** Filtering by facet (chips in the sidebar) and by state (above the uncategorized posts). Both edit the query in the search bar. */
import { useQuery } from '@tanstack/react-query';
import { cn } from '@/lib/utils';
import { goQuery, pathname, setSearch } from './nav';
import { hasToken, toggleToken } from './query';
import { clearFacet, facetToken, facetValuesIn, STATE_TOKENS, taxonomyQuery, withState } from './taxonomy';

/** The three views of Uncategorized: all of it, the posts no category fits, and the ones not looked at yet. */
export function StateFilter({ q }: { q: string }) {
  const data = useQuery(taxonomyQuery()).data;
  const state = STATE_TOKENS.find((t) => hasToken(q, t));
  const views = [
    [STATE_TOKENS[0], 'All', data?.uncategorized_count],
    [STATE_TOKENS[1], 'No match', data?.unplaced_count],
    [STATE_TOKENS[2], 'Not scored', data?.unscored_count],
  ] as const;
  return (
    <div role="radiogroup" aria-label="Uncategorized posts" className="flex w-fit rounded-md border border-line bg-surface p-0.5">
      {views.map(([token, label, count]) => (
        <button key={token} role="radio" aria-checked={state === token} onClick={() => setSearch({ q: withState(q, token), page: undefined, item: undefined })} className={cn('flex h-[1.625rem] items-center gap-1.5 rounded px-2 text-sm font-medium max-sm:h-10', state === token ? 'bg-accent text-primary' : 'text-ink-2 hover:text-ink')}>
          {label}
          <span className="min-w-4 text-xs font-normal tabular-nums">{count?.toLocaleString()}</span>
        </button>
      ))}
    </div>
  );
}

/** On the library a chip narrows what is shown; from any other page it opens the library with it. */
const goFacet = (q: string, token: string) => (pathname() === '/' ? setSearch({ q: toggleToken(q, token), page: undefined, item: undefined }) : goQuery(token));

/** Every facet value in view as a chip under its facet's name. */
export function FacetChips({ q }: { q: string }) {
  const facets = useQuery(taxonomyQuery()).data?.facets ?? [];
  return (
    <div className="space-y-2 px-2 pt-0.5">
      {facets.filter((f) => f.values.length).map((f) => (
        <div key={f.id} role="group" aria-label={f.name}>
          <p className="mb-1 flex min-h-4 items-baseline justify-between text-xs text-ink-3">
            {f.name}
            {facetValuesIn(q, f.slug).length > 0 && (
              <button aria-label={`Clear ${f.name}`} className="rounded font-medium text-primary hover:underline max-lg:min-h-11 max-lg:px-2" onClick={() => setSearch({ q: clearFacet(q, f.slug), page: undefined, item: undefined })}>
                Clear
              </button>
            )}
          </p>
          <div className="flex flex-wrap gap-1">
            {f.values.map((v) => {
              const token = facetToken(f.slug, v.slug);
              const on = hasToken(q, token);
              return (
                <button key={v.id} aria-pressed={on} title={v.description} onClick={() => goFacet(q, token)} className={cn('inline-flex max-w-full items-center gap-1 rounded-sm border px-1.5 py-0.5 text-xs max-lg:min-h-11 max-lg:px-3', on ? 'border-primary bg-accent text-primary' : 'border-line bg-surface text-ink-2 hover:border-ink-3')}>
                  <span className="truncate">{v.name}</span>
                  <span className={cn('tabular-nums', !on && 'text-ink-3')}>{v.count.toLocaleString()}</span>
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
