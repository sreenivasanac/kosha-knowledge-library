"""Pydantic request and response shapes for the REST API."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Role = Literal["primary", "secondary", "other"]


# --- Captures ---------------------------------------------------------------
class CaptureIn(BaseModel):
    source: Literal["x", "linkedin"]
    kind: str
    meta: dict[str, Any] | None = None
    payload: dict[str, Any] | list[Any]


class CaptureOut(BaseModel):
    capture_id: int
    items_new: int
    items_updated: int
    items_unchanged: int


# --- Items ------------------------------------------------------------------
class AuthorOut(BaseModel):
    name: str | None
    handle: str | None
    avatar: str | None
    headline: str | None = None  # LinkedIn: the line under the author's name


class MediaOut(BaseModel):
    id: int
    type: str
    position: int
    url: str  # /media/{id}: the stored file, or a redirect to the remote one
    preview_url: str | None
    remote_url: str | None
    stored: bool
    mime_type: str | None
    width: int | None
    height: int | None
    duration_ms: int | None
    alt_text: str | None
    variants: list[dict[str, Any]] | None
    extract_status: str
    extract_kind: str | None
    extract_summary: str | None = None  # what a recording is about, beside its transcript
    extract_text: str | None = None  # item detail only


class LinkOut(BaseModel):
    url: str
    domain: str | None
    title: str | None
    description: str | None
    image_url: str | None


class ItemCategoryOut(BaseModel):
    category_id: int
    stable_id: str
    path: list[str]  # names from the root, for the breadcrumb
    role: Role
    source: str  # human, agent, classifier or import
    confidence: float | None
    color: str | None


class ItemFacetOut(BaseModel):
    value_id: int
    facet: str  # slugs, as `facet:use/try` takes them
    value: str
    facet_name: str
    name: str
    source: str


class NearMissOut(BaseModel):
    category_id: int
    path: list[str]
    score: float


class EvalStateOut(BaseModel):
    disposition: str  # placed, facet_only, unplaced, unscored or skipped (kosha.items_query.DISPOSITIONS)
    evaluated_hash: str | None = None
    skipped: bool = False
    doubtful_keys: list[str] = []
    near_misses: list[NearMissOut] = []


class HumanDecisionOut(BaseModel):
    id: int
    kind: str  # category, facet_value or state
    decision: str
    path: list[str]  # of the category; [facet, value] for a facet value; [state] for a state
    role: str | None


class LostCategoryOut(BaseModel):
    path: list[str]
    stable_id: str | None  # the same category in the run shown, when it has it


class ItemDiffOut(BaseModel):
    # Of the main category, against `diff_against`; "second": that one is the same, and the item gained or lost another.
    status: Literal["same", "moved", "added", "removed", "second"]
    previous: list[str] | None = None
    previous_stable_id: str | None = None  # the same category in the run shown, when it has it: the item can go back to it
    lost: list[LostCategoryOut] = []  # every category it had there and has no more


class CollectionRef(BaseModel):
    id: int
    name: str
    kind: str


class RelationOut(BaseModel):
    """A pointer to another post: the quoted one, or the one replied to."""

    source_id: str
    item_id: int | None
    target_state: str  # held, missing, unavailable
    author_handle: str | None = None


class ThreadInfo(BaseModel):
    root_source_id: str
    member_count: int  # posts of the thread held, besides the root


class ItemOut(BaseModel):
    id: int
    seq: int
    source: str
    source_id: str
    is_saved: bool
    url: str | None
    title: str | None
    body: str | None
    summary: str | None
    author: AuthorOut
    posted_at: datetime | None
    saved_at: datetime | None  # the real time, or the estimate
    saved_at_approximate: bool
    saved_order: int | None
    captured_at: datetime
    content_types: list[str]
    lang: str | None
    body_en: str | None = None  # the body in English, for an item in another language
    translation_source: str | None = None  # "x" (X's own translation) or the model that wrote it
    likes: int | None
    reposts: int | None
    replies: int | None
    views: int | None
    duration_s: int | None
    starred: bool
    note: str | None
    read: bool
    read_at: datetime | None
    archived: bool
    archived_at: datetime | None
    unavailable_reason: str | None
    media: list[MediaOut]
    links: list[LinkOut]
    categories: list[ItemCategoryOut]
    facets: list[ItemFacetOut]
    eval_state: EvalStateOut
    human_decisions: list[HumanDecisionOut]
    diff: ItemDiffOut | None = None  # only when the request named `diff_against`
    agent_note: str | None = None
    evidence: dict[str, Any] | None = None  # lines learned from elsewhere, by where they came from
    collections: list[CollectionRef]
    quote: RelationOut | None  # set when this post quotes another
    quoted: "ItemOut | None" = None  # the quoted post, nested one level, when held
    reply_to: RelationOut | None
    thread: ThreadInfo | None
    # Search results only. `snippet` is HTML-escaped text whose only tags are
    # <mark>…</mark> around the matching words; `score` is the fused rank score.
    snippet: str | None = None
    score: float | None = None


class ItemDetailOut(ItemOut):
    thread_items: list[ItemOut] = []  # the whole thread held, oldest first


class ItemPage(BaseModel):
    items: list[ItemOut]
    page: int
    page_size: int
    total: int
    pages: int
    # Set when `q` was given.
    mode: str | None = None  # hybrid, keyword, semantic or filter: what actually ran
    query: str | None = None  # the canonical form of `q`
    # A ranked result is a stored snapshot; send this back to page through it.
    snapshot_id: int | None = None
    refreshed: bool = False  # the snapshot sent had expired and the search ran again
    notice: str | None = None  # no_exact_matches | fuzzy_match | semantic_unavailable | rerank_unavailable
    weak_hidden: int = 0  # weaker matches left out of a ranked result; `weak=true` shows them
    took_ms: float | None = None


class ItemPatch(BaseModel):
    starred: bool | None = None
    note: str | None = None
    read: bool | None = None
    archived: bool | None = None


class BulkIn(ItemPatch):
    ids: list[int] = Field(min_length=1)


class BulkOut(BaseModel):
    updated: int
    undo_batch_id: int


# --- Categories, facets and the owner's rulings --------------------------------
class CategoryNode(BaseModel):
    id: int
    stable_id: str  # the same category in every run
    parent_id: int | None
    name: str
    slug: str
    description: str
    scorable: bool
    status: str
    origin: str
    color: str | None
    count: int  # items in it or anywhere inside it
    own_count: int
    # A trial run only, against the active one.
    gained: int | None = None
    lost: int | None = None
    doubtful: int | None = None  # items here, or inside it, that the classifier filed without being sure
    is_new: bool = False
    review: Literal["approved", "rejected"] | None = None
    children: list["CategoryNode"] = []


class FacetValueOut(BaseModel):
    id: int
    stable_id: str
    slug: str
    name: str
    description: str
    scorable: bool
    count: int


class FacetOut(BaseModel):
    id: int
    stable_id: str
    slug: str
    name: str
    description: str
    selection: Literal["single", "multi"]
    values: list[FacetValueOut]


class TaxonomyOut(BaseModel):
    run_id: int
    active_run_id: int
    previous_run_id: int | None
    max_categories: int
    categories: list[CategoryNode]
    facets: list[FacetOut]
    uncategorized_count: int
    unplaced_count: int
    unscored_count: int
    doubtful_count: int
    open_questions_count: int


class CategoryIn(BaseModel):
    name: str
    description: str
    parent_id: int | None = None
    scorable: bool = True
    color: str | None = None


class CategoryPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    parent_id: int | None = None
    scorable: bool | None = None
    color: str | None = None
    sort: int | None = None


class CategoryMove(BaseModel):
    parent_id: int | None


class CategoryMerge(BaseModel):
    into_id: int


class FacetValueIn(BaseModel):
    id: int | None = None  # a value that is kept; None is a new one
    name: str
    description: str
    scorable: bool | None = None


class FacetIn(BaseModel):
    name: str
    description: str
    selection: Literal["single", "multi"] = "multi"
    values: list[FacetValueIn] = []


class FacetPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    selection: Literal["single", "multi"] | None = None
    values: list[FacetValueIn] | None = None  # the whole list: one that is missing is deleted


class DecisionIn(BaseModel):
    """What it is about, by `path` (names from the root, or [facet, value]) or by stable id."""

    decision: Literal["pinned", "rejected", "rejected_subtree"] = "pinned"
    kind: Literal["category", "facet_value", "state"] = "category"
    path: list[str] | None = None
    target_stable_id: str | None = None
    role: Role | None = None
    pinned_state: Literal["unplaced", "skipped"] | None = None


class CategoryChoice(BaseModel):
    id: int
    role: Role | None = None


class FilingIn(BaseModel):
    ids: list[int] = Field(min_length=1)
    categories: list[CategoryChoice] = []
    facets: list[int] = []  # facet value ids
    replace: bool = False  # these are all of them: whatever else the items carry goes


class RunSwitch(BaseModel):
    confirm: str | None = None  # the token of a preview; without it the answer is one


class ReviewException(BaseModel):
    item_id: int
    to: Literal["previous", "uncategorized"] = "previous"


class ReviewIn(BaseModel):
    category_id: int
    verdict: Literal["approved", "rejected"] | None  # None takes a verdict back
    to: Literal["previous", "uncategorized"] = "previous"  # where a rejected category's items go
    exceptions: list[ReviewException] = []  # with `approved`: the items that do not belong here


class AnswerIn(BaseModel):
    answer_text: str | None = None
    selected_options: list[str] = []
    targets: list[Literal["ade_steer", "smriti_memory", "playbook"]] = ["ade_steer"]
    applied_rule: str | None = None


class RunControlIn(BaseModel):
    action: Literal["pause", "resume", "stop"]


class GateDecisionIn(BaseModel):
    decision: Literal["approve", "request_revision"] = "approve"
    body: str | None = None
    targets: list[Literal["ade_steer", "smriti_memory", "playbook"]] = ["ade_steer"]


class OwnerFeedbackIn(BaseModel):
    body: str = Field(min_length=1, max_length=8000)
    targets: list[Literal["ade_steer", "smriti_memory", "playbook"]] = ["ade_steer"]
    context_ref: dict[str, Any] | None = None


# --- Sidebar, stats, settings -------------------------------------------------
class CollectionOut(CollectionRef):
    source: str
    source_id: str
    count: int


class FacetCount(BaseModel):
    value: str
    count: int


class Facets(BaseModel):
    sources: list[FacetCount]
    years: list[FacetCount]


# --- Search bar, saved views, lists, removals ---------------------------------
class Suggestion(BaseModel):
    insert: str  # text that replaces `replace_range`
    label: str
    count: int | None  # results if this is added to the rest of the bar
    kind: str  # key, value, author, category, facet, set, recent, view, hint


class SuggestOut(BaseModel):
    replace_range: tuple[int, int]
    suggestions: list[Suggestion]


class ParseIn(BaseModel):
    q: str


class QueryErrorOut(BaseModel):
    message: str
    position: int


class ParseOut(BaseModel):
    ok: bool
    canonical: str | None = None
    # One per token: {start, end, text, kind (text|qualifier|set|operator), negated, key?, value?}
    chips: list[dict[str, Any]] = []
    has_text: bool = False  # there are words to rank by, so the search will be hybrid
    error: QueryErrorOut | None = None


class SavedViewIn(BaseModel):
    name: str = Field(min_length=1)
    query: str = ""
    params: dict[str, Any] | None = None  # the UI's own state (mode, sort, layout)


class SavedViewPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    query: str | None = None
    params: dict[str, Any] | None = None


class SavedViewOut(SavedViewIn):
    id: int
    created_at: datetime


class ListIn(BaseModel):
    name: str = Field(min_length=1)
    description: str | None = None


class ListPatch(BaseModel):
    name: str | None = Field(None, min_length=1)
    description: str | None = None


class ListOut(ListIn):
    id: int
    created_at: datetime
    count: int


class ListDetailOut(ListOut):
    items: list[ItemOut]  # in the list's own order


class ListItemsIn(BaseModel):
    item_ids: list[int] = Field(min_length=1)


class RemovalOut(BaseModel):
    item_id: int
    source: str
    source_id: str  # X: the numeric post id; LinkedIn: urn:li:activity:…
    url: str | None


class RemovalResultIn(BaseModel):
    item_id: int
    status: Literal["removed", "already_gone", "failed"]
    detail: str | None = None
