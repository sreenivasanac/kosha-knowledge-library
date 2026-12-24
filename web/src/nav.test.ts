import { describe, expect, it } from 'vitest';
import { validateOrganizeSearch, validateProposedSearch, validateTaxonomySearch } from './nav';

/** What is left of a URL once the values that mean nothing are gone. */
const kept = (search: object) => Object.fromEntries(Object.entries(search).filter(([, v]) => v !== undefined));

describe('what a page reads from its URL', () => {
  it('keeps what the pages write', () => {
    expect(kept(validateTaxonomySearch({ tab: 'facets', open: 'new' }))).toEqual({ tab: 'facets', open: 'new' });
    expect(kept(validateTaxonomySearch({ open: 7 }))).toEqual({ open: 7 });
    expect(kept(validateOrganizeSearch({ show: 'skipped', question: 3 }))).toEqual({ show: 'skipped', question: 3 });
    expect(kept(validateProposedSearch({ run: 2, show: 'doubtful', cat: 'doubtful', page: 2 }))).toEqual({ run: 2, show: 'doubtful', cat: 'doubtful', page: 2 });
    expect(kept(validateProposedSearch({ cat: 'no-arrival' }))).toEqual({ cat: 'no-arrival' });
    expect(kept(validateProposedSearch({ cat: 12 }))).toEqual({ cat: 12 });
  });
  it('drops anything else', () => {
    expect(kept(validateTaxonomySearch({ tab: 'tags', open: 'old' }))).toEqual({});
    expect(kept(validateOrganizeSearch({ show: 'constructor', question: -1 }))).toEqual({});
    expect(kept(validateProposedSearch({ run: 'x', show: 'none', cat: {}, page: 0, more: 1 }))).toEqual({});
  });
});
