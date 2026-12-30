/** Categories, facets, runs and the agent's questions: the shapes the API sends (plan §7.2) and the queries for them. */
import { api, type Item } from './api';
import { CATEGORY_COLORS } from './constants';
import { quoteValue, removeToken, tokenize } from './query';

export type Provenance = 'human' | 'agent' | 'classifier' | 'import';
export interface CategoryNode {
  id: number;
  stable_id: string;
  parent_id: number | null;
  name: string;
  description: string;
  scorable: boolean;
  color: string | null;
  count: number;
  /** Filled for a trial run: what it adds to and takes from this category, against the active run. */
  gained?: number;
  lost?: number;
  /** Posts here, or inside it, that the classifier filed without being sure. */
  doubtful?: number;
  is_new?: boolean;
  review?: 'approved' | 'rejected' | null;
  children: CategoryNode[];
}
export interface FacetValue {
  id: number;
  slug: string;
  name: string;
  description: string;
  scorable: boolean;
  count: number;
}
export interface Facet {
  id: number;
  slug: string;
  name: string;
  description: string;
  selection: 'single' | 'multi';
  values: FacetValue[];
}
export interface Taxonomy {
  run_id: number;
  active_run_id: number;
  previous_run_id: number | null;
  max_categories: number;
  categories: CategoryNode[];
  facets: Facet[];
  uncategorized_count: number;
  unplaced_count: number;
  unscored_count: number;
  doubtful_count: number;
  open_questions_count: number;
}
export interface ItemCategory {
  category_id: number;
  stable_id: string;
  path: string[];
  role: 'primary' | 'secondary' | 'other';
  source: Provenance;
  confidence: number | null;
  color: string | null;
}
export interface ItemFacet {
  facet: string;
  facet_name: string;
  value: string;
  name: string;
  source: Provenance;
}
export interface EvalState {
  disposition: 'placed' | 'facet_only' | 'unplaced' | 'unscored' | 'skipped';
  near_misses: { category_id: number; path: string[]; score: number }[];
}
export interface HumanDecision {
  id: number;
  kind: 'category' | 'facet_value' | 'state';
  decision: 'pinned' | 'rejected' | 'rejected_subtree';
  path: string[];
}
export interface ItemDiff {
  /** What became of the main category; `second`: it is the same, and the post gained or lost another one. */
  status: 'same' | 'moved' | 'added' | 'removed' | 'second';
  /** The main category it had. */
  previous: string[] | null;
  /** The same category in the run shown, when it has it: the post can go back to it. The run may call it something else. */
  previous_stable_id: string | null;
  /** Every category it had in the library and has no more. */
  lost: { path: string[]; stable_id: string | null }[];
}
export type FeedbackTarget = 'ade_steer' | 'smriti_memory' | 'playbook';
export interface OwnerFeedbackRow {
  id: number;
  run_id: number;
  revision: number;
  body: string;
  targets: FeedbackTarget[];
  context_ref: { kind?: string; id?: string | number; label?: string; decision?: string } | null;
  status: 'queued' | 'acknowledged';
  receipts: Record<string, string>;
  created_at: string;
  acknowledged_at: string | null;
}
export interface RunLiveState {
  run: number;
  name: string;
  strategy: string;
  status: string;
  items: number;
  placed: number;
  coverage: number;
  unplaced: number;
  unscored: number;
  doubtful: number;
  categories: number;
  spend_usd: number;
  budget_usd: number | null;
  minutes: number;
  control_state: 'running' | 'pause_requested' | 'pausing' | 'paused' | 'stop_requested' | 'stopped' | 'awaiting_gate';
  active_gate: string | null;
  gated: boolean;
  last_agent_seen_at: string | null;
  agent_idle: boolean;
  approved_digests: Record<string, { taxonomy_digest?: string; approved_at?: string }>;
  phase_summary: { at: string; phase: string; kind: string; summary: string; metrics?: Record<string, unknown> }[];
  feedback: OwnerFeedbackRow[];
  maps: { map_id: string; embedding_rev: string; points: number; created_at: string; png_url: string | null; overlay_png_url: string | null; html_url: string | null }[];
  latest_prompt_preview: {
    hash: string;
    provider: string;
    model: string;
    kind: string;
    option_count: number;
    total_bytes: number;
    estimated_tokens: number;
    est_usd: number;
    uncached_usd: number;
    excerpt: string;
    wire_name_warnings: string[];
  } | null;
  has_trace: boolean;
}
export interface Run {
  id: number;
  name: string;
  status: 'trial' | 'active' | 'previous';
  created_at: string;
  total: number;
  placed: number;
  uncategorized: number;
  doubtful: number;
  moved: number;
  spend_usd: number;
  /** The agent's steps were recorded, so there is a page to open. */
  has_trace: boolean;
  control_state?: string;
  active_gate?: string | null;
  gated?: boolean;
}
export interface PromotePreview {
  confirm_token: string;
  moved: number;
  newly_placed: number;
  no_longer_placed: number;
  /** Posts that keep their main category and gain or lose a second one. */
  second_changed: number;
  decisions_kept: number;
  /** The owner's pins and rejections whose category this run does not have. */
  missing_targets: string[];
}
export interface Question {
  id: number;
  question: string;
  context_summary: string;
  kind: 'single' | 'multi' | 'text';
  options: { label: string; description: string }[];
  sample_items: Item[];
  /** Posts set aside until this is answered. */
  parked_count: number;
  status: 'open' | 'answered' | 'skipped';
  answer_text: string | null;
  /** Labels. */
  selected_options: string[];
  targets?: FeedbackTarget[];
  applied_rule: string | null;
  answered_at: string | null;
}

export const taxonomyQuery = (runId?: number) => ({ queryKey: ['taxonomy', runId ?? 'active'], queryFn: () => api<Taxonomy>(`/api/taxonomy${runId ? `?run_id=${runId}` : ''}`) });
export const runsQuery = { queryKey: ['runs'], queryFn: () => api<Run[]>('/api/runs') };
export const runLiveQuery = (runId: number) => ({
  queryKey: ['run-live', runId],
  queryFn: () => api<RunLiveState>(`/api/runs/${runId}/live`),
  refetchInterval: 3000,
});
export type QuestionStatus = Question['status'];
export interface QuestionList {
  questions: Question[];
  open_count: number;
  answered_count: number;
  skipped_count: number;
  local_profile_path: string;
}
export const questionsQuery = (status: QuestionStatus) => ({
  queryKey: ['questions', status],
  queryFn: () => api<QuestionList>(`/api/intent/questions?status=${status}`),
});

export interface FlatCategory {
  id: number;
  path: string[];
  depth: number;
  node: CategoryNode;
}
export const flattenCategories = (nodes: CategoryNode[], prefix: string[] = []): FlatCategory[] =>
  nodes.flatMap((node) => {
    const path = [...prefix, node.name];
    return [{ id: node.id, path, depth: prefix.length, node }, ...flattenCategories(node.children, path)];
  });

/** The colours to choose from: ours, after the category's own when an agent or an import gave it another. */
export const colorsFor = (stored: string | null) => (stored && !CATEGORY_COLORS.includes(stored) ? [stored, ...CATEGORY_COLORS] : CATEGORY_COLORS);
export const showPath = (path: string[]) => path.join(' › ');
export const categoryToken = (path: string[]) => `category:${quoteValue(path.join('/'))}`;
export const facetToken = (facet: string, value: string) => `facet:${facet}/${value}`;
export const UNCATEGORIZED = 'state:uncategorized';
export const STATE_TOKENS = [UNCATEGORIZED, 'state:unplaced', 'state:unscored'];

/** The values of one facet that the query asks for. Several of one facet widen the result; two facets narrow it. */
export const facetValuesIn = (q: string, facet: string): string[] =>
  tokenize(q)
    .filter((t) => t.key === 'facet' && !t.negated && t.value?.startsWith(`${facet}/`))
    .map((t) => t.value!.slice(facet.length + 1));
/** The query without any value of this facet (or of every facet). */
export function clearFacet(q: string, facet?: string): string {
  const found = tokenize(q).find((t) => t.key === 'facet' && (!facet || t.value?.startsWith(`${facet}/`)));
  return found ? clearFacet(removeToken(q, found), facet) : q;
}
/** The query with its `state:` replaced: the three views of Uncategorized exclude each other. */
export function withState(q: string, state: string): string {
  const found = tokenize(q).find((t) => t.key === 'state');
  return found ? withState(removeToken(q, found), state) : `${state} ${q}`.trim();
}
