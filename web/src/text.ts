/** Which text of a post is shown (original or English), and the parts of a media summary. */
import { LANGUAGES } from './constants';

export const languageName = (code: string | null | undefined) => (code ? (LANGUAGES[code] ?? LANGUAGES[code.split('-')[0]] ?? code) : 'another language');

interface Translatable {
  body: string | null;
  body_en?: string | null;
  lang: string | null;
}
/** The text to show and whether it is the translation. English is the default, except for a language the
 *  user keeps in the original; `flipped` is the reader's own switch for this one item. */
export function shownText(item: Translatable, originals: readonly string[], flipped = false): { text: string; translated: boolean; canSwitch: boolean } {
  const body = item.body ?? '';
  if (!item.body_en || item.body_en === body) return { text: body, translated: false, canSwitch: false };
  const keep = !!item.lang && originals.includes(item.lang);
  const translated = keep === flipped;
  return { text: translated ? item.body_en : body, translated, canSwitch: true };
}

/** A media summary as the server writes it: the gist, then optional "Title: …" and "Key terms: a, b" lines. */
export function summaryParts(text: string): { gist: string; title: string | null; terms: string[] } {
  let title: string | null = null;
  let terms: string[] = [];
  const gist: string[] = [];
  for (const line of text.split('\n')) {
    if (line.startsWith('Title: ')) title = line.slice(7).trim() || null;
    else if (line.startsWith('Key terms: ')) terms = line.slice(11).split(',').map((t) => t.trim()).filter(Boolean);
    else gist.push(line);
  }
  return { gist: gist.join('\n').trim(), title, terms };
}
