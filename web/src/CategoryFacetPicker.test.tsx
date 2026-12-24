// @vitest-environment happy-dom
import { QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { queryClient } from './api';
import { CategoryFacetPicker } from './CategoryFacetPicker';
import type { CategoryNode, Taxonomy } from './taxonomy';

const category = (id: number, name: string): CategoryNode => ({ id, stable_id: `s${id}`, parent_id: null, name, description: name, scorable: true, color: null, count: 1, children: [] });
const value = (id: number, slug: string) => ({ id, slug, name: slug, description: slug, scorable: true, count: 1 });
const TAXONOMY = {
  max_categories: 2,
  categories: [category(1, 'AI'), category(2, 'Cooking'), category(3, 'Robotics')],
  facets: [{ id: 1, slug: 'format', name: 'Format', description: 'Format', selection: 'single', values: [value(11, 'video'), value(12, 'paper')] }],
} as unknown as Taxonomy;
const filing = (...categories: [number, string][]) => ({ id: 7, categories: categories.map(([category_id, role]) => ({ category_id, role })), facets: [{ facet: 'format', value: 'video' }] });

let root: Root;
let item: object;
let sent: { ids: number[]; categories: { id: number; role: string }[]; facets: number[]; replace: boolean }[];

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  sent = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path === '/api/items/filing') sent.push(JSON.parse(String(init?.body)));
    const answer = path === '/api/taxonomy' ? TAXONOMY : path === '/api/items/7' ? item : { updated: 1, undo_batch_id: null };
    return new Response(JSON.stringify(answer));
  });
});
afterEach(async () => {
  await act(async () => root.unmount());
  queryClient.clear();
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
});

async function open(ids: number[]) {
  root = createRoot(document.body.appendChild(document.createElement('div')));
  await act(async () => root.render(<QueryClientProvider client={queryClient}><CategoryFacetPicker ids={ids} /></QueryClientProvider>));
  await vi.waitFor(() => act(async () => expect(option('AI')).toBeTruthy()));
}
const option = (name: string) => [...document.querySelectorAll('[cmdk-item]')].find((o) => o.textContent?.includes(name)) as HTMLElement;
const button = (name: string) => [...document.querySelectorAll('button')].find((b) => b.textContent?.startsWith(name))!;
const press = (el: HTMLElement) => act(async () => el.click());

it('starts from the filing the server has now, not from the copy in the list', async () => {
  queryClient.setQueryData(['items', 'list'], { items: [filing([2, 'primary'])] });
  queryClient.setQueryData(['item', 7], filing([2, 'primary']));
  item = filing([1, 'primary']); // filed again a moment ago
  await open([7]);
  await press(option('Robotics'));
  await press(button('Save'));
  expect(sent).toEqual([{ ids: [7], categories: [{ id: 1, role: 'primary' }, { id: 3, role: 'secondary' }], facets: [11], replace: true }]);
});

it('keeps to the category limit, and moves the main one on when it is unticked', async () => {
  item = filing([1, 'primary'], [2, 'secondary']);
  await open([7]);
  await press(option('Robotics'));
  expect(document.querySelector('[role=status]')?.textContent).toContain('at most 2 categories');
  await press(option('AI'));
  await press(option('paper')); // a one-value facet: it replaces "video"
  await press(button('Save'));
  expect(sent).toEqual([{ ids: [7], categories: [{ id: 2, role: 'primary' }], facets: [12], replace: true }]);
});

it('adds to several posts instead of replacing their filing', async () => {
  item = filing([1, 'primary']);
  await open([7, 8]);
  expect(button('Save').disabled).toBe(true); // nothing ticked yet
  await press(option('Cooking'));
  await press(button('Save'));
  expect(sent).toEqual([{ ids: [7, 8], categories: [{ id: 2, role: 'primary' }], facets: [], replace: false }]);
});
