import { describe, expect, it } from 'vitest';
import { languageName, shownText, summaryParts } from './text';

describe('shownText', () => {
  const ja = { body: 'こんにちは', body_en: 'Hello', lang: 'ja' };
  it('shows English by default and the original for a kept language', () => {
    expect(shownText(ja, ['ta'])).toEqual({ text: 'Hello', translated: true, canSwitch: true });
    expect(shownText(ja, ['ja'])).toEqual({ text: 'こんにちは', translated: false, canSwitch: true });
  });
  it('flips for one item', () => {
    expect(shownText(ja, ['ta'], true).text).toBe('こんにちは');
    expect(shownText(ja, ['ja'], true).text).toBe('Hello');
  });
  it('has nothing to switch without a translation', () => {
    expect(shownText({ body: 'Hi', lang: 'en' }, ['ta'])).toEqual({ text: 'Hi', translated: false, canSwitch: false });
    expect(shownText({ body: 'x', body_en: null, lang: null }, []).canSwitch).toBe(false);
  });
});

describe('summaryParts', () => {
  it('splits the gist from the title and key terms', () => {
    expect(summaryParts('A diagram of RAG.\nTitle: RAG Stack\nKey terms: CLIP, GPT-4V')).toEqual({ gist: 'A diagram of RAG.', title: 'RAG Stack', terms: ['CLIP', 'GPT-4V'] });
    expect(summaryParts('Old text only')).toEqual({ gist: 'Old text only', title: null, terms: [] });
  });
});

it('names a language, or gives the code back', () => {
  expect(languageName('ta')).toBe('Tamil');
  expect(languageName('zh-TW')).toBe('Chinese');
  expect(languageName('xx')).toBe('xx');
});
