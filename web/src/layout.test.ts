import { describe, expect, it } from 'vitest';

/** The source of every screen, by file name. */
const sources = import.meta.glob<string>('./*.tsx', { query: '?raw', import: 'default', eager: true });
const files = Object.entries(sources);

describe('screens inside the shell', () => {
  it('go from two panes to one once as the window narrows', () => {
    // At the shell's breakpoint (960 px, 64rem at the 15 px root) the sidebar takes 16rem, the page's padding 2.5rem and a
    // scrollbar up to 1.2rem. A pane breakpoint above what is left collapses there, and opens again once the sidebar is a drawer.
    const narrowestBesideSidebar = 64 - 16 - 2.5 - 1.2;
    const breakpoints = files.flatMap(([file, text]) => [...text.matchAll(/@(?:min|max)-\[([\d.]+)rem\]/g)].map((m) => ({ file, rem: Number(m[1]) })));
    expect(breakpoints.length).toBeGreaterThan(0);
    expect(breakpoints.filter((b) => b.rem > narrowestBesideSidebar), `Use a container breakpoint of at most ${Math.floor(narrowestBesideSidebar)}rem`).toEqual([]);
  });
  it('get their one <main> from the shell', () => {
    // These are shown outside the shell, so each brings its own.
    const standalone = ['./main.tsx', './AuthPages.tsx', './Onboarding.tsx', './Landing.tsx'];
    const withMain = files.filter(([file, text]) => !standalone.includes(file) && /<main[\s>]/.test(text)).map(([file]) => file);
    expect(withMain, 'Shell.tsx renders <main> around every page; use a <section> inside it').toEqual(['./Shell.tsx']);
  });
});
