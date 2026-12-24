import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { applySuggestion, chipsOf, hasToken, quoteValue, removeToken, toggleToken, tokenize } from './query';

/** The same text, which throws when it is read far more often than its length explains: an endless loop fails here and does not hang the run. */
function bounded(text: string): string {
  let reads = 200 * (text.length + 1);
  return new Proxy(new String(text), {
    get(target, key) {
      if (reads-- <= 0) throw new Error(`tokenize() does not get past a character of ${JSON.stringify(text)}`);
      const value: unknown = Reflect.get(target, key);
      return typeof value === 'function' ? value.bind(target) : value;
    },
  }) as unknown as string;
}

describe('search-bar tokeniser', () => {
  it('splits words and qualifiers', () => {
    const tokens = tokenize('rag from:karpathy category:ai/agents is:unread');
    expect(tokens.map((t) => t.kind)).toEqual(['text', 'qualifier', 'qualifier', 'qualifier']);
    expect(tokens[1]).toMatchObject({ key: 'from', value: 'karpathy', start: 4, end: 17 });
    expect(tokens[2]).toMatchObject({ key: 'category', value: 'ai/agents' });
    expect(tokenize('=category:ai')[0]).toMatchObject({ key: '=category', value: 'ai' }); // that category alone
    expect(tokenize('#ai')[0].kind).toBe('text'); // a hashtag is a word to search for
  });

  it('keeps quoted phrases and quoted values whole', () => {
    const tokens = tokenize('"exact phrase" folder:"Coding with AI" x');
    expect(tokens.map((t) => t.raw)).toEqual(['"exact phrase"', 'folder:"Coding with AI"', 'x']);
    expect(tokens[0]).toMatchObject({ kind: 'text', value: 'exact phrase' });
    expect(tokens[1]).toMatchObject({ kind: 'qualifier', key: 'folder', value: 'Coding with AI' });
  });

  it('handles negation, operators, parentheses, comparisons and regex', () => {
    const tokens = tokenize('(-category:spam OR -from:bot) likes:>1000 posted:2026-03..2026-05 /re g+/');
    expect(tokens.map((t) => t.kind)).toEqual(['operator', 'qualifier', 'operator', 'qualifier', 'operator', 'qualifier', 'qualifier', 'text']);
    expect(tokens[1]).toMatchObject({ negated: true, value: 'spam' });
    expect(tokens[3]).toMatchObject({ negated: true, key: 'from', value: 'bot' });
    expect(tokens[5]).toMatchObject({ key: 'likes', value: '>1000' });
    expect(tokens[7].raw).toBe('/re g+/');
  });

  it('keeps a comma inside its token, as the server does', () => {
    expect(tokenize(bounded('from:simonw,karpathy facet:use/try,use/keep')).map((t) => t.value)).toEqual(['simonw,karpathy', 'use/try,use/keep']);
    expect(tokenize(bounded('cheap, fast ,')).map((t) => t.raw)).toEqual(['cheap,', 'fast', ',']);
  });

  it('ends on any text, with every character in a token except the spaces between them', async () => {
    const text = fc.string({ unit: fc.constantFrom(...'ab:,/"()-=# \\\n<>.'), maxLength: 40 });
    await fc.assert(
      fc.property(text, (input) => {
        const tokens = tokenize(bounded(input));
        expect(tokens.every((t) => t.raw.length > 0 && input.slice(t.start, t.end) === t.raw)).toBe(true);
        const between = tokens.map((t, i) => input.slice(tokens[i - 1]?.end ?? 0, t.start)).join('') + input.slice(tokens.at(-1)?.end ?? 0);
        expect(between.trim()).toBe('');
      }),
    );
  });

  it('does not treat a URL-like word or an unfinished quote as a qualifier crash', () => {
    expect(tokenize('"open').map((t) => t.raw)).toEqual(['"open']);
    expect(tokenize('').length).toBe(0);
    expect(tokenize('   ')).toEqual([]);
  });

  it('lists chips and removes one by position', () => {
    const q = 'rag from:a  category:x is:starred';
    const chips = chipsOf(q);
    expect(chips.map((c) => c.raw)).toEqual(['from:a', 'category:x', 'is:starred']);
    expect(removeToken(q, chips[1])).toBe('rag from:a is:starred');
    expect(removeToken('is:read', chipsOf('is:read')[0])).toBe('');
  });

  it('toggles a token on and off', () => {
    expect(toggleToken('rag', 'from:a')).toBe('rag from:a');
    expect(toggleToken('rag from:a', 'FROM:A')).toBe('rag');
    expect(toggleToken('', 'is:unread')).toBe('is:unread');
    expect(hasToken('a is:unread', 'is:unread')).toBe(true);
    expect(hasToken('a is:unreadx', 'is:unread')).toBe(false);
  });

  it('quotes values with spaces and applies a suggestion at the caret', () => {
    expect(quoteValue('Coding with AI')).toBe('"Coding with AI"');
    expect(quoteValue('Food, drink')).toBe('"Food, drink"'); // a bare comma starts a second value
    expect(quoteValue('github.com')).toBe('github.com');
    expect(applySuggestion('rag fr', [4, 6], 'from:')).toEqual({ text: 'rag from:', caret: 9 });
    expect(applySuggestion('rag from:ka more', [4, 11], 'from:karpathy')).toEqual({ text: 'rag from:karpathy more', caret: 17 });
    expect(applySuggestion('is:un', [0, 5], 'is:unread')).toEqual({ text: 'is:unread ', caret: 10 });
  });
});
