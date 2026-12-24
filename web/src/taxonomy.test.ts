import { describe, expect, it } from 'vitest';
import { categoryToken, clearFacet, facetValuesIn, withState } from './taxonomy';
import { tokenize } from './query';

describe('filing in the search bar', () => {
  it('writes a category as one token, whatever its name', () => {
    expect(categoryToken(['AI', 'RAG'])).toBe('category:AI/RAG');
    for (const name of ['RAG & Search', 'Food, drink', 'Notes (old)']) {
      const token = categoryToken([name]);
      expect(token).toBe(`category:"${name}"`);
      expect(tokenize(token)).toHaveLength(1);
      expect(tokenize(token)[0].value).toBe(name);
    }
  });
  it('reads and clears the values of one facet, leaving the others', () => {
    const q = 'facet:use/try -facet:use/keep facet:format/video from:ann facet:use/read';
    expect(facetValuesIn(q, 'use')).toEqual(['try', 'read']);
    expect(clearFacet(q, 'format')).toBe('facet:use/try -facet:use/keep from:ann facet:use/read');
  });
  it('has one state at a time', () => {
    expect(withState('state:uncategorized from:ann', 'state:unscored')).toBe('state:unscored from:ann');
  });
});
