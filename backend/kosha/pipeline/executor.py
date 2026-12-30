"""Runs a pipeline (SEARCH_DESIGN.md section E).

    where from:a,b | grep ~retriev | semantic "retrieval augmented generation" | head 200
      | jev "about RAG / retrieval-augmented generation?" >= 0.9 | label "AI/RAG"

Three rules: a stage only sees the set that came in; the response holds counts
and only what `show` asks for; a write is the last stage, and one that covers
more than WRITE_DIRECT_MAX items is previewed first and applied only with a
confirm token issued for exactly that write on exactly that set. All work
happens here, on the server. Categories and facets are read and written in one
organization run: the active one, or the trial the caller names.
"""
import base64
import difflib
import hashlib
import math
import random
import re
import statistics
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from constella import core
from constella.core.groups import choose_k
from constella.providers import Question, get_cutoffs, preview_prompts
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from kosha import demo, jev, llm, runs, trace_store
from kosha import taxonomy_service as taxonomy
from kosha.config import CONFIRM_TTL_S, DECIDERS, DEFAULT_DECIDER, DEFAULT_SECONDARY_ACCEPT_CUTOFF, PIPELINE_MAX_CHARS, WRITE_DIRECT_MAX, get_settings
from kosha.confirm import confirm_ok, confirm_token, digest_of
from kosha.db import SessionLocal
from kosha.items_query import DISPOSITIONS, STABLE_ORDER, disposition
from kosha.models import Item, ItemEmbedding, MapCoord, OrganizationRun, ResultSet, SavedView
from kosha.pipeline import enrichment, writes
from kosha.pipeline.parser import Stage, Tok, number, split
from kosha.prefs import load_settings
from kosha.search import engine
from kosha.search.embeddings import DOC_MODEL, QUERY_MODEL, EmbeddingError, check_cap, embed_texts, query_vector, record_spend
from kosha.search import rerank as reranking
from kosha.search.text_sql import link_texts, media_gists
from kosha.search.query import KEYS, SORT_KEYS, And, Not, Or, QueryError, Text, compile_filter, order_by, parse, to_string
from kosha.summaries import item_text

# --- Tunables ---------------------------------------------------------------
RESPONSE_MAX_TOKENS = 1500  # hard cap on one response
CHARS_PER_TOKEN = 4  # the estimate used for the cap and reported in the docs
SET_TTL = timedelta(days=7)  # a named set lives this long after its last use
SAMPLE_SEED = 0  # `sample` without a seed repeats, so a confirmed write sees the set it previewed
DEFAULT_ROWS = 5  # rows shown when the pipeline has no `show`
DEFAULT_ROW_FIELDS = ("id", "author", "date", "text:60")
SHOW_MAX_ROWS = 300  # rows fetched for `show`; the token cap cuts sooner
SHOW_DEFAULT_CHARS = {"summary": 100, "body": 100, "body_en": 100, "media": 150, "text": 60, "title": 60, "url": 80, "categories": 80, "facets": 80, "agent_note": 100, "folder": 40, "domain": 40}
PREVIEW_SAMPLES = 5
COUNT_DEFAULT_TOP = 20
TERMS_DEFAULT_TOP = 15
TERMS_MIN_ITEMS = 3  # a stem in fewer items of the set than this is noise
TERMS_WEIGHTS = "bc"  # body and quoted text/links: author names (A) would only repeat `count by author`
TERMS_LIBRARY_TTL_S = 600
GROUPS_DEFAULT_K = 12  # about 80 tokens a group, so 12 fit the response cap
GROUPS_MAX_K = 200  # raised from 40 per v15.2 LD-35
GROUP_CARD_FIELDS = ("author", "domain")  # counted on each group's card
GROUP_CARDS_MAX_TOKENS = 5000  # dedicated cap for group_cards paging (DR-13)
ASYNC_VIZ_THRESHOLD = 1000  # run full-corpus UMAP in background above this size (Cloudflare 120s safety)
FULL_ITEMS = 3  # items `show full` and `explore` open when no number is given
FULL_MAX_TOKENS = 8000  # the response cap when items are read in full
DESCRIBE_MAX_USD = 0.25  # what one `enrich describe` may spend unless `max` says less or more
DESCRIBE_BATCH = 20  # items to a request
NOTE_MAX_CHARS = 300  # of the agent's own one-line note on an item
SHORTLIST_LABELS = 18  # widened from 8 per v15.2 LD-40 (override with `shortlist N|all`)
SCORE_ROUTINGS = ("flat", "coarse_to_fine", "hybrid")
ANSWER_BANDS = (0.2, 0.5, 0.8, 0.9)
COUNT_DIMS = ("author", "domain", "category", "facet", "state", "origin", "folder", "month", "year", "source", "type", "lang")
CRITERION_VECTORS_MAX = 5000
FULL_FIELD_CHARS = 500
FIT_LEVELS = ("Not about this at all.", "Touches on it in passing.", "Mostly about it.", "Exactly what the definition describes.")
SCORE_KINDS = ("noul", "choice", "score")  # yes/no for each category, one "which one?", or a four-level fit
STAT_FIELDS = {"likes": "likes", "views": "views", "reposts": "reposts", "replies": "replies",
               "duration": "duration_s", "len": "char_length(coalesce(body, ''))"}
SHOW_FIELDS = ("id", "author", "date", "source", "summary", "body", "body_en", "media", "text", "title", "categories", "facets",
               "state", "agent_note", "folder", "domain", "url", "score")
WRITE_STAGES = ("label", "unlabel", "facet", "unfacet", "enrich", "list", "save", *writes.STATE_WRITES)
NAME_RE = r"[A-Za-z_][\w.-]*"

GRAMMAR = """\
PIPELINE: stages joined by " | ". Start with `where <filter>`, `@name` (a saved set) or `all`.
A stage sees only the set that came in. Item text never comes back unless `show` asks for it.

FILTER (in `where`): from:a,b  category:"AI/RAG" (and everything inside it)  =category:"AI" (that one only)
  facet:format/tutorial (values of one facet are OR, two facets are AND)  state:placed|facet_only|unplaced|unscored|skipped
  state:uncategorized (= unplaced or unscored)  origin:human|agent|classifier|import (who filed it)  conf:<0.9
  is:starred|unread|thin  source:x|linkedin|web  type:video  has:link  domain:github.com  folder:"Name"
  saved:2026-03..  posted:30d..  likes:>100  lang:en
  word "a phrase" prefix* ~fuzzy /regex/  in:title,body word   -negated  (a OR b)  @set
  after a jev stage: p:>=0.9  p:0.5..0.8  (any answer name)

NARROW/RANK  where <filter> | grep [-v] word ~fuzzy /re/ [in:title,body] | semantic "text" [top N]
  hybrid "text" [top N] (keyword+meaning, best 400 at most) | similar <id|@set> [top N] (50 nearest unless top N, or head N follows)
  rerank [voyage|jev] ["text"] [top N]  (paid, about $0.0005 with voyage: a second reader reorders the first 50 of the set
  by how well each item answers the text; without "text", the text of the hybrid/semantic stage before it. Use after
  `hybrid ... | head 50` for long or project-style questions. voyage is the default; jev reads literally, so not for misspelled text)
  sort <saved|posted|likes|views|len|score|conf|p> [asc] | head N | tail N | skip N | sample N [seed]
JUDGE (paid, cached; the model reads the first 2,000 characters of each item, literally: ask a full question
  that says what counts. A fragment scores near 0.5 for everything. 0.8 is the tested cut-off.)
  jev "yes/no question, spelled out" [>= p] [as name]      attaches p (0..1); >= keeps only those
  jev score "question" ["level0;level1;level2;level3"] [>= p] [as name]   4-level usefulness, 0..1
  score_labels [scope "A/B"] [targets categories|facets|all] [shortlist N|all] [kind noul|choice|score]
    [provider fastino|gemini|typesafe|openai] [>= p] [new_as name] [apply]
    each item against its N (8) nearest categories and every facet value. kind noul asks yes/no for each, choice asks which one,
    needs_new_category or uncategorized (saving substantive misfits to @needs_new_folder or @<name>), score asks how well each fits.
    Without `apply` it only reports; with it the answers are filed (origin:classifier).
    Asked before = free, so change >= p and run it again for $0. What the owner or you filed stays.
COMBINE      union @a | intersect @a | except @a
SUMMARISE    count | count by author|domain|category|facet|state|origin|folder|month|year|source|type|lang [top N]
  stats [likes|views|len|duration|p] | terms [N] (stems distinctive to this set)
  groups [k] [as prefix] [viz] (embedding groups found with Leiden, saved as @prefix1..@prefixN with a card each: size, tightness,
  terms, top authors and domains, closest category, typical and edge samples; k is a target, not a limit: the stage trace says how
  many there are; viz adds a map as a picture)
SHOW         show id author date summary:80 body:200 title categories facets state folder domain url agent_note score p
             (categories: * main, ! pinned by the owner)
             also media:300 (what the pictures and videos say), body_en:500 (the English translation of a post in another language)
  show full | explore [N]   the first N (3) items whole: text, media, links, evidence, notes, filing
SAVE         as @name   (7 days from last use)
WRITE (last stage; over 25 items returns a preview and confirm token: call again with it)
  label "A/B" [role primary|secondary] [describe "one line"]   (describe is needed for a new category) | unlabel "A/B"
  facet "format/tutorial" | unfacet "format/tutorial"
  star | unstar | read | unread | archive | unarchive | list "name" | save view "name" (an existing name: preview, then confirm)
ENRICH (last stage) gives thin items more to be judged by:
  enrich fetch                              title and description of their links (free)
  enrich describe [max USD] [batch N]       one line each from a chat model: first the most it could cost and a confirm token
  enrich annotate "note"                    your own note on every item of the set ("" takes it off)

EXAMPLES
  all | count by author top 30
  where from:a,b,c | grep ~retriev | semantic "retrieval augmented generation" | head 200 | jev "about RAG / retrieval-augmented generation?" >= 0.9 | label "AI/RAG"
  where state:uncategorized | groups 12 as u    then: @u3 | groups 6 as u3.
  @u3 | terms 12                                then: all | grep retriev* | except @u3 | sample 8 | show id text:60
  all | hybrid "which posts explain how to evaluate a retrieval pipeline" | head 50 | rerank voyage top 10 | show id summary:120 score
  all | semantic "vector databases" top 300 | jev "Is this about vector databases or embedding search?" as vdb | as @vdb
  @vdb | where vdb:0.5..0.8 | sample 12 | show id summary:90 vdb
  @vdb | where vdb:>=0.8 | label "AI/Vector search"    (preview) then the same call with confirm="c_..."
  where state:unscored | score_labels                  then: the same with `apply`
  where id:1234 | explore
"""


class ServiceUnavailable(QueryError):
    """The pipeline is fine but a service it needs is not configured: the REST route answers 503, not 422."""


@dataclass
class Ctx:
    session: Session
    user_id: int
    text: str
    confirm: str | None = None
    run: OrganizationRun | None = None  # the run the caller named: its budget and trace apply
    run_id: int = 0  # whose categories and facets are read and written: that run's, or the active one's
    ids: list[int] = field(default_factory=list)
    scores: dict[int, float] = field(default_factory=dict)  # the last ranking score
    answers: dict[str, dict[int, float]] = field(default_factory=dict)  # Jev answers by name
    last_alias: str | None = None
    rank_text: str | None = None  # what the last `hybrid` or `semantic` stage ranked by: `rerank`'s default text
    out: list[str] = field(default_factory=list)  # body lines, in stage order
    rows: list[dict] = field(default_factory=list)  # what `show` produced, for the web app
    row_lines: tuple[int, int, int] | None = None  # (first line in `out`, rows shown, rows in set)
    spent: float = 0.0
    usd: float = 0.0  # of the stage running now
    confirm_out: str | None = None
    confirm_used: bool = False
    batch_id: int | None = None
    saved: str | None = None
    halted: bool = False
    source_query: str | None = None  # canonical filter of a `where` source, for `save view`
    stages: list[Stage] = field(default_factory=list)
    set_prefix: str = ""  # put before the name of every set this pipeline saves (Ask: "ask.")
    max_tokens: int = RESPONSE_MAX_TOKENS
    image: str | None = None  # base64 PNG of `groups ... viz`
    snippets: dict[str, str] = field(default_factory=dict)  # samples for the run's trace page

    def tree(self) -> taxonomy.Loaded:
        """The run's categories and facets, read fresh: a write stage may just have changed them."""
        return taxonomy.load(self.session, self.session.get(OrganizationRun, self.run_id))


def _in_set(ids: list[int]):
    return Item.id == func.any(ids)


def _filter(arg: str, offset: int):
    """Parse filter text, reporting errors at their place in the pipeline."""
    try:
        return parse(arg)
    except QueryError as exc:
        raise QueryError(exc.message, exc.position + offset) from None


def _conditions(ctx: Ctx, query, offset: int) -> list:
    try:
        return compile_filter(ctx.session, ctx.user_id, query, run_id=ctx.run_id, set_prefix=ctx.set_prefix)
    except QueryError as exc:
        raise QueryError(exc.message, exc.position + offset) from None


def _keep(ctx: Ctx, keep: set[int]) -> None:
    ctx.ids = [i for i in ctx.ids if i in keep]


def _quoted_text(ctx: Ctx, stage: Stage, toks: list[Tok], what: str) -> str:
    if not toks or not toks[0].text.strip():
        raise QueryError(f'{stage.name} needs {what} in quotes: {stage.name} "..."', stage.arg_pos if stage.arg else stage.pos)
    return toks[0].text


def _options(stage: Stage, toks: list[Tok], known: dict) -> dict:
    """`top 5`, `as name`, `>= 0.9` after a stage's main argument. `known`
    maps a keyword to the converter of its value."""
    out, i = {}, 0
    while i < len(toks):
        tok = toks[i]
        word = tok.text.lower()
        attached = re.fullmatch(r">=(.+)", tok.text)  # ">=0.9" written without a space
        if attached and ">=" in known and not tok.quoted:
            out[">="] = known[">="](Tok(attached.group(1), tok.pos + 2))
            i += 1
        elif word in known and not tok.quoted:
            if i + 1 >= len(toks):
                raise QueryError(f"{tok.text} needs a value", tok.pos)
            out[word] = known[word](toks[i + 1])
            i += 2
        else:
            raise QueryError(f'Unexpected "{tok.text}" in {stage.name}', tok.pos)
    return out


def _top(tok: Tok) -> int:
    return number(tok, int, 1)


def _threshold(tok: Tok) -> float:
    value = number(tok, float)
    if value > 1:
        raise QueryError("A threshold is between 0 and 1", tok.pos)
    return value


def _name(tok: Tok) -> str:
    name = tok.text.removeprefix("@")
    if not re.fullmatch(NAME_RE, name) or name.startswith(engine.SNAPSHOT_PREFIX):
        raise QueryError(f'"{tok.text}" is not a usable name (letters, digits, _ . -)', tok.pos)
    return name


def _alias(tok: Tok) -> str:
    name = _name(tok)
    if name.lower() in KEYS or name in ("score",) or not re.fullmatch(r"[A-Za-z_]\w*", name):
        raise QueryError(f'"{name}" cannot name an answer (it is a filter key or has punctuation)', tok.pos)
    return name


# --- Sets -------------------------------------------------------------------
def _scoped(ctx: Ctx, name: str) -> str:
    """The name a set is saved under: with the caller's prefix, once."""
    return name if name.startswith(ctx.set_prefix) else ctx.set_prefix + name


def _load_set(ctx: Ctx, name: str, pos: int) -> ResultSet:
    """A live set by name. A caller with a prefix reads its own `@name` first, then the user's."""
    row = None
    for wanted in dict.fromkeys((_scoped(ctx, name), name)):
        row = row or ctx.session.scalar(select(ResultSet).where(
            ResultSet.user_id == ctx.user_id, ResultSet.name == wanted,
            (ResultSet.expires_at.is_(None)) | (ResultSet.expires_at > func.now())))
    if row is None:
        raise QueryError(f"No result set named @{name} (sets expire {SET_TTL.days} days after last use)", pos)
    if not row.name.startswith("needs_you"):
        row.expires_at = datetime.now(UTC) + SET_TTL
    return row


def _live(ctx: Ctx, ids: list[int]) -> list[int]:
    """Drop ids whose item was deleted after the set was saved; keep the order."""
    alive = set(ctx.session.scalars(select(Item.id).where(Item.user_id == ctx.user_id, _in_set(ids))))
    return [i for i in ids if i in alive]


def save_set(ctx: Ctx, name: str, ids: list[int]) -> None:
    now = datetime.now(UTC)
    ctx.session.execute(delete(ResultSet).where(ResultSet.user_id == ctx.user_id, ResultSet.expires_at.is_not(None), ResultSet.expires_at < now))
    row = ctx.session.scalar(select(ResultSet).where(ResultSet.user_id == ctx.user_id, ResultSet.name == name))
    if row is None:
        row = ResultSet(user_id=ctx.user_id, name=name)
        ctx.session.add(row)
    inside = set(ids)
    # Open @needs_you* waiting sets are exempt from 7-day expiry (v15.2 LD-39)
    expires = None if name.startswith("needs_you") else now + SET_TTL
    row.run_id = ctx.run.id if ctx.run is not None else None
    row.query, row.item_ids, row.expires_at = ctx.text, list(ids), expires
    row.scores = [ctx.scores.get(i, 0.0) for i in ids] if ctx.scores else None
    row.answers = {alias: {str(i): v for i, v in values.items() if i in inside} for alias, values in ctx.answers.items()} or None


def _adopt(ctx: Ctx, row: ResultSet) -> None:
    """Take a saved set's scores and answers along with its ids."""
    if row.scores:
        ctx.scores.update(zip(row.item_ids, row.scores))
    for alias, values in (row.answers or {}).items():
        ctx.answers.setdefault(alias, {}).update({int(i): v for i, v in values.items()})
        ctx.last_alias = alias


# --- Sources and narrowing --------------------------------------------------
def _answer_tests(ctx: Ctx, stage: Stage) -> tuple[str, list]:
    """Pull `p:>=0.9`, `rag:0.5..0.9` and `score:>0.4` out of a filter: they
    test values attached to the set, which the SQL filter knows nothing about.
    Returns the filter with those blanked (positions kept) and the tests."""
    tests = []

    def take(m: re.Match) -> str:
        name = m.group(2)
        values = ctx.scores if name == "score" else ctx.answers.get(name)
        if values is None or name.lower() in KEYS:
            return m.group(0)
        if m.group(5) is not None or m.group(6) is not None:
            lo, hi = float(m.group(5) or 0), float(m.group(6) or 1)
            test = lambda v: lo <= v <= hi  # noqa: E731
        else:
            op, x = m.group(3) or "=", float(m.group(4))
            test = {">=": lambda v: v >= x, ">": lambda v: v > x, "<=": lambda v: v <= x,
                    "<": lambda v: v < x, "=": lambda v: v == x}[op]
        tests.append((values, test, bool(m.group(1))))
        return " " * len(m.group(0))

    number_ = r"(?:\d+(?:\.\d+)?|\.\d+)"  # each digit can match in one place only, so a long digit string costs linear time
    rest = re.sub(rf"(?<!\S)(-?)(\w+):(?:(>=|<=|>|<)?({number_})(?!\.\.)|({number_})?\.\.({number_})?)(?!\S)", take, stage.arg)
    return rest, tests


def s_where(ctx: Ctx, stage: Stage, source: bool = False):
    rest, tests = _answer_tests(ctx, stage)
    query = _filter(rest, stage.arg_pos)
    if query.similar:
        raise QueryError("similar: is a stage here: ... | similar <id|@set>", stage.arg_pos)
    where = _conditions(ctx, query, stage.arg_pos)
    if source:
        sort = query.sort if query.sort and query.sort[0] not in ("relevance", "random") else None
        ctx.ids = list(ctx.session.scalars(select(Item.id).where(*where).order_by(*(order_by(sort, ctx.run_id) if sort else STABLE_ORDER))))
        ctx.source_query = to_string(query)
    elif rest.strip():
        _keep(ctx, set(ctx.session.scalars(select(Item.id).where(*where, _in_set(ctx.ids)))))
    for values, test, negated in tests:
        ctx.ids = [i for i in ctx.ids if (i in values and test(values[i])) != negated]


def s_all(ctx: Ctx, stage: Stage):
    if stage.arg:
        raise QueryError('"all" takes nothing; filter with: all | where ...', stage.arg_pos)
    s_where(ctx, Stage("where", "", stage.pos, stage.pos), source=True)


def s_set(ctx: Ctx, stage: Stage):
    row = _load_set(ctx, _name(Tok(stage.arg.strip(), stage.arg_pos)), stage.pos)
    ctx.ids = _live(ctx, list(row.item_ids))
    _adopt(ctx, row)


def _only_text(node, offset: int) -> None:
    if node is None or isinstance(node, Text):
        return
    if isinstance(node, (And, Or)):
        for child in node.children:
            _only_text(child, offset)
    elif isinstance(node, Not):
        _only_text(node.child, offset)
    else:
        raise QueryError("grep takes words, ~fuzzy, /regex/ and in:fields only; use where for qualifiers",
                         offset + getattr(node, "pos", 0))


def s_grep(ctx: Ctx, stage: Stage):
    invert = bool(re.match(r"-v(\s|$)", stage.arg))
    arg = (" " * 2 + stage.arg[2:]) if invert else stage.arg  # blanked, so error positions stay right
    if not arg.strip():
        raise QueryError("grep needs a word, ~fuzzy or /regex/", stage.pos)
    query = _filter(arg, stage.arg_pos)
    _only_text(query.filter, stage.arg_pos)
    query.include = frozenset({"archived", "context"})  # the set decides what is in scope, not grep
    found = set(ctx.session.scalars(select(Item.id).where(*_conditions(ctx, query, stage.arg_pos), _in_set(ctx.ids))))
    _keep(ctx, set(ctx.ids) - found if invert else found)


def _rank_by_vector(ctx: Ctx, vector, top: int | None, exclude: int | None = None) -> str | None:
    """Order the set by cosine similarity to a vector (exact, no index). Items
    with no embedding yet drop out and are counted in the stage note."""
    distance = ItemEmbedding.vector.cosine_distance(vector)
    stmt = (select(ItemEmbedding.item_id, distance).where(ItemEmbedding.model == DOC_MODEL, ItemEmbedding.item_id == func.any(ctx.ids))
            .order_by(distance, ItemEmbedding.item_id))
    rows = [(i, d) for i, d in ctx.session.execute(stmt) if i != exclude]
    missing = len(ctx.ids) - len(rows) - (1 if exclude in ctx.ids else 0)
    rows = rows[:top] if top else rows
    ctx.ids = [i for i, _ in rows]
    ctx.scores = {i: round(1 - d, 4) for i, d in rows}
    return f"no_vector={missing}" if missing > 0 else None


def s_semantic(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    wanted = _quoted_text(ctx, stage, toks, "a description")
    top = _options(stage, toks[1:], {"top": _top}).get("top")
    ctx.rank_text = wanted
    try:
        vector = query_vector(ctx.session, ctx.user_id, wanted)
    except EmbeddingError as exc:
        raise QueryError(f"Semantic search is unavailable: {exc}", stage.pos) from None
    return _rank_by_vector(ctx, vector, top)


def s_hybrid(ctx: Ctx, stage: Stage):
    """The search bar's ranking inside the set: keyword and semantic rankers
    fused. ponytail: each ranker contributes engine.RANKER_TOP_N hits, so the
    result is at most twice that; for wider recall use `semantic "..." top N`
    and `union` it with a `grep`."""
    toks = stage.toks()
    wanted = _quoted_text(ctx, stage, toks, "search words")
    top = _options(stage, toks[1:], {"top": _top}).get("top")
    query = _filter(re.sub(r"[:()#@~/]", " ", wanted), toks[0].pos + 1)  # plain words, not filter syntax
    if not query.rank_text:
        raise QueryError("hybrid needs words to rank by", toks[0].pos)
    query.include = frozenset({"archived", "context"})
    ctx.rank_text = wanted
    ids, scores, notice = engine.rank(ctx.session, ctx.user_id, query, "hybrid", [_in_set(ctx.ids)])
    ctx.ids = ids[:top] if top else ids
    ctx.scores = dict(zip(ids, (round(s, 4) for s in scores)))
    return notice


def s_similar(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if not toks or not re.fullmatch(rf"\d+|@{NAME_RE}", toks[0].text):
        raise QueryError("similar needs an item id or a @set", stage.arg_pos if stage.arg else stage.pos)
    top = _options(stage, toks[1:], {"top": _top}).get("top")
    if top is None:  # the 50 nearest, unless the next stage is a `head N` that asks for more
        after = next((later for this, later in zip(ctx.stages, ctx.stages[1:]) if this is stage), None)
        top = max(engine.SIMILAR_TOP_N, _one_number(after) if after is not None and after.name == "head" else 0)
    target = toks[0].text
    if target.startswith("@"):
        target = "@" + _load_set(ctx, target[1:], toks[0].pos).name
    try:
        vector = engine._similar_vector(ctx.session, ctx.user_id, target)
    except QueryError as exc:
        raise QueryError(exc.message, toks[0].pos) from None
    return _rank_by_vector(ctx, vector, top, exclude=int(target) if target.isdigit() else None)


def s_rerank(ctx: Ctx, stage: Stage):
    """A paid second stage on the head of the set (kosha.search.rerank): the
    first RERANK_TOP_N items are reordered by how well each answers the text,
    the rest keep their place behind them. The scores replace `score`."""
    toks = stage.toks()
    method = "voyage"
    if toks and not toks[0].quoted and toks[0].text.lower() in ("voyage", "jev"):
        method, toks = toks[0].text.lower(), toks[1:]
    wanted = ctx.rank_text
    if toks and toks[0].quoted:
        wanted, toks = toks[0].text, toks[1:]
    top = _options(stage, toks, {"top": _top}).get("top")
    if not (wanted or "").strip():
        raise QueryError('rerank needs a text: rerank [voyage|jev] "what you are looking for" [top N] '
                         "(or put it after a hybrid or semantic stage, whose text it then uses)", stage.arg_pos if stage.arg else stage.pos)
    # Ask's allowance for the question. Jev checks its own estimate against it (jev.check_budget).
    # ponytail: a Voyage rerank of 50 items is about $0.0005 and its price is only known after the
    # call, so it is refused only once the allowance is used up; estimate from the texts if the head grows.
    allowance = jev.call_allowance.get()
    if method == "voyage" and allowance is not None and allowance <= 0:
        raise QueryError("rerank: this question has used up what it may spend; answer from the order you have", stage.pos)
    try:
        ids, scores, usd = reranking.rerank_with_cost(ctx.session, ctx.user_id, wanted, ctx.ids, method)
    except reranking.RerankError as exc:
        raise QueryError(f"rerank {method} is unavailable: {exc}", stage.pos) from None
    ctx.usd += usd
    ctx.ids = ids[:top] if top else ids
    ctx.scores = {i: round(s, 4) for i, s in scores.items()}
    return f"{method} judged={len(scores)}"


def s_sort(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if not toks or len(toks) > 2 or (len(toks) == 2 and toks[1].text.lower() not in ("asc", "desc")):
        raise QueryError("sort <key> [asc|desc]", stage.arg_pos if stage.arg else stage.pos)
    key, descending = toks[0].text, not (len(toks) == 2 and toks[1].text.lower() == "asc")
    values = ctx.scores if key in ("score", "relevance") else ctx.answers.get(key)
    if values is not None:  # in memory; items without a value go last
        have = sorted((i for i in ctx.ids if i in values), key=lambda i: values[i], reverse=descending)
        ctx.ids = have + [i for i in ctx.ids if i not in values]
    elif key == "random":
        random.Random(SAMPLE_SEED).shuffle(ctx.ids)
    elif key in SORT_KEYS:
        ctx.ids = list(ctx.session.scalars(select(Item.id).where(_in_set(ctx.ids)).order_by(*order_by((key, descending), ctx.run_id))))
    else:
        options = [k for k in SORT_KEYS if k != "relevance"] + ["score", *ctx.answers]
        raise QueryError(f'Unknown sort "{key}". Use one of: {", ".join(options)}', toks[0].pos)


def _one_number(stage: Stage) -> int:
    toks = stage.toks()
    if len(toks) != 1:
        raise QueryError(f"{stage.name} needs one number: {stage.name} 50", stage.arg_pos if stage.arg else stage.pos)
    return number(toks[0], int)


def s_head(ctx: Ctx, stage: Stage):
    ctx.ids = ctx.ids[:_one_number(stage)]


def s_tail(ctx: Ctx, stage: Stage):
    n = _one_number(stage)
    ctx.ids = ctx.ids[-n:] if n else []


def s_skip(ctx: Ctx, stage: Stage):
    ctx.ids = ctx.ids[_one_number(stage):]


def s_sample(ctx: Ctx, stage: Stage):
    toks = [t for t in stage.toks() if t.text.lower() != "seed"]
    if not 1 <= len(toks) <= 2:
        raise QueryError("sample N [seed]", stage.arg_pos if stage.arg else stage.pos)
    n, seed = number(toks[0], int), number(toks[1], int) if len(toks) == 2 else SAMPLE_SEED
    picked = set(random.Random(seed).sample(ctx.ids, min(n, len(ctx.ids))))
    _keep(ctx, picked)


def _other_set(ctx: Ctx, stage: Stage) -> ResultSet:
    toks = stage.toks()
    if len(toks) != 1 or not toks[0].text.startswith("@"):
        raise QueryError(f"{stage.name} needs a saved set: {stage.name} @name", stage.arg_pos if stage.arg else stage.pos)
    return _load_set(ctx, toks[0].text[1:], toks[0].pos)


def s_union(ctx: Ctx, stage: Stage):
    row = _other_set(ctx, stage)
    have = set(ctx.ids)
    ctx.ids += [i for i in _live(ctx, list(row.item_ids)) if i not in have]
    _adopt(ctx, row)


def s_intersect(ctx: Ctx, stage: Stage):
    _keep(ctx, set(_other_set(ctx, stage).item_ids))


def s_except(ctx: Ctx, stage: Stage):
    _keep(ctx, set(ctx.ids) - set(_other_set(ctx, stage).item_ids))


# --- Judging ----------------------------------------------------------------
def _ask(ctx: Ctx, stage: Stage, pairs: list, operation: str) -> tuple | None:
    """Estimate, check the budgets, then ask. Returns the answers, or None
    when the call stopped to ask for a confirm token (nothing spent)."""
    return _pay(ctx, stage, lambda: jev.estimate(ctx.user_id, pairs),
                lambda est: jev.ask(ctx.session, ctx.user_id, pairs, operation, ctx.run, est))


def _pay(ctx: Ctx, stage: Stage, estimate, ask) -> tuple | None:
    """`estimate()` then `ask(estimate)`, which returns (result, Spend). Gives back the result and a note for the stage line."""
    try:
        est = estimate()
    except jev.cj.JevError as exc:  # no key for the provider on this server: nothing was asked
        raise ServiceUnavailable(f"{stage.name}: Jev is not available on this server ({exc})", stage.pos) from None
    if est.to_ask > jev.JEV_CONFIRM_ITEMS:
        # Bound to the pipeline, to how many questions are new and to the estimate shown:
        # if the set or the cache changed since the preview, the token no longer fits.
        digest = digest_of("spend", ctx.text, est.to_ask, f"{est.usd:.4f}")
        if not confirm_ok(ctx.user_id, digest, ctx.confirm):
            ctx.confirm_out, ctx.halted = confirm_token(ctx.user_id, digest), True
            ctx.out.append(f"needs_confirm: {stage.name} would ask Jev {est.to_ask} new questions, est=${est.usd:.4f}. "
                           f'Nothing spent. Call again with confirm="{ctx.confirm_out}".')
            return None
        ctx.confirm_used = True
    try:
        answers, spend = ask(est)
    except jev.cj.JevError as exc:
        # Requests that got through before the failure were billed and their
        # answers are cached; `jev.ask` left that money in the ledger.
        paid = exc.partial[1] if exc.partial else None
        if paid is not None and paid.usd:
            raise QueryError(f"{stage.name}: {exc} (${paid.usd:.4f} was spent on {paid.asked} answers that are now cached; "
                             "send the same call again to ask only the rest)", stage.pos) from None
        raise QueryError(f"{stage.name}: {exc}", stage.pos) from None
    except jev.BudgetError as exc:
        raise QueryError(f"{stage.name}: {exc}", stage.pos) from None
    ctx.usd += spend.usd
    return answers, f"est=${est.usd:.4f} asked={spend.asked} cached={spend.cached}"


def _bands(values) -> str:
    edges = (0.0, *ANSWER_BANDS, 1.0001)
    counts = [sum(lo <= v < hi for v in values) for lo, hi in zip(edges, edges[1:])]
    labels = [f"<{ANSWER_BANDS[0]}", *(f"{lo}-{hi}" for lo, hi in zip(ANSWER_BANDS, ANSWER_BANDS[1:])), f">={ANSWER_BANDS[-1]}"]
    return "  ".join(f"{label}:{n}" for label, n in zip(labels, counts))


def s_jev(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    is_score = bool(toks) and not toks[0].quoted and toks[0].text.lower() == "score"
    toks = toks[1:] if is_score else toks
    if not toks or not toks[0].quoted or not toks[0].text.strip():
        raise QueryError('jev needs the question in quotes: jev "Is this about ...?" [>= 0.8] [as name]',
                         toks[0].pos if toks else (stage.arg_pos if stage.arg else stage.pos))
    levels, rest = jev.USEFULNESS_LEVELS, toks[1:]
    if is_score and rest and rest[0].quoted:  # custom level descriptions, low to high
        levels, rest = tuple(part.strip() for part in rest[0].text.split(";") if part.strip()), rest[1:]
        if not 2 <= len(levels) <= 10:
            raise QueryError("A score takes 2 to 10 levels, low to high, separated by ;", toks[1].pos)
    opts = _options(stage, rest, {">=": _threshold, "as": _alias})
    alias = opts.get("as", "p")
    wanted = toks[0].text.strip()
    question = Question("score", wanted, levels=levels) if is_score else Question("noul", wanted)
    texts = jev.item_texts(ctx.session, ctx.user_id, ctx.ids)
    skipped = len(ctx.ids) - len(texts)  # too little text to judge; they carry no answer
    asked = _ask(ctx, stage, [(question, i, texts[i]) for i in ctx.ids if i in texts], "jev")
    if asked is None:
        return None
    answers, note = asked
    values = {i: round(a.value, 4) for i, a in zip((i for i in ctx.ids if i in texts), answers)}
    ctx.answers[alias], ctx.last_alias = values, alias
    ctx.out.append(f"{alias}: {_bands(values.values())}")
    if ">=" in opts:
        ctx.ids = [i for i in ctx.ids if values.get(i, -1) >= opts[">="]]
    return note + (f" skipped_thin={skipped}" if skipped else "")


def _vectors(ctx: Ctx, ids: list[int]) -> tuple[list[int], np.ndarray]:
    """The embeddings of the set as a float32 matrix, in set order."""
    rows = dict(ctx.session.execute(text(
        "SELECT item_id, vector::real[] FROM item_embeddings WHERE model = :model AND item_id = ANY(:ids)"),
        {"model": DOC_MODEL, "ids": ids}).all())
    have = [i for i in ids if i in rows]
    return have, np.array([rows[i] for i in have], dtype=np.float32)


def _one_of(*allowed: str):
    def convert(tok: Tok) -> str:
        if tok.text.lower() not in allowed:
            raise QueryError(f'"{tok.text}" is not one of: {", ".join(allowed)}', tok.pos)
        return tok.text.lower()
    return convert


def _shortlist_size(tok: Tok) -> int | None:
    return None if tok.text.lower() == "all" else number(tok, int, 1)


_criterion_vectors: dict[str, list[float]] = {}  # text of a category -> its vector: descriptions change rarely, and each costs


def _embed_criteria(ctx: Ctx, criteria: list[core.Criterion]) -> np.ndarray:
    """A vector for each category, from its path and description. Raises EmbeddingError."""
    texts = [f"{c.path_or_slug}: {c.description}" for c in criteria]
    found = {t: _criterion_vectors[t] for t in texts if t in _criterion_vectors}
    if missing := [t for t in dict.fromkeys(texts) if t not in found]:
        check_cap(ctx.session, ctx.user_id)
        vectors, tokens = embed_texts(missing, QUERY_MODEL, "query")
        record_spend(ctx.session, ctx.user_id, QUERY_MODEL, "embed_labels", tokens, labels=len(missing), **({"run_id": ctx.run.id} if ctx.run else {}))
        found |= dict(zip(missing, vectors))
        if len(_criterion_vectors) > CRITERION_VECTORS_MAX:
            _criterion_vectors.clear()
        _criterion_vectors.update(found)
    return np.array([found[t] for t in texts], dtype=np.float32)


def _score(ctx: Ctx, stage: Stage, items: list, tree: taxonomy.Loaded, criteria: list, wanted: dict, kind: str, client,
           routing: str = "flat") -> tuple | None:
    """Ask about each item's candidates. Returns (constella's ScoreRun, note), or None when it stopped for a confirm token."""
    if kind != "score":
        return _pay(ctx, stage, lambda: jev.estimate_score(ctx.user_id, items, tree.core, kind=kind, shortlist=wanted, client=client),
                    lambda est: jev.score(ctx.session, ctx.user_id, items, tree.core, "score_labels", kind=kind, shortlist=wanted,
                                          routing=None if routing == "flat" else routing,
                                          run=ctx.run, client=client, expected=est))
    # Constella's scoring round asks yes/no or "which one"; a graded fit goes through the same cache and the same request layout.
    named = {c.target_stable_id: Question("score", f'How well does this item fit "{c.path_or_slug}"? Definition: {c.description}',
                                          levels=FIT_LEVELS) for c in criteria}
    texts = {i.id: core.scoring_text(i) for i in items}
    pairs = [(named[sid], i.id, texts[i.id]) for i in items for sid in wanted[i.id]]
    asked = _pay(ctx, stage, lambda: jev.estimate(ctx.user_id, pairs, "item", client),
                 lambda est: jev.ask(ctx.session, ctx.user_id, pairs, "score_labels", ctx.run, est, "item", client))
    if asked is None:
        return None
    answers, note = asked
    run = jev.cj.ScoreRun(scores={i: {} for i in texts}, classification_hashes={i: core.text_hash(t) for i, t in texts.items()})
    for (_, item_id, _), sid, answer in zip(pairs, (sid for i in items for sid in wanted[i.id]), answers):
        run.scores[item_id][sid] = answer.value
    return run, note


def _save_gap_set(ctx: Ctx, name: str, read: list[int], new_ids: list[int]) -> None:
    """Save items flagged as needing a new folder, accumulating across 1,000-item batches (keeping prior batches' hits
    that were not answered in this batch)."""
    existing = ctx.session.scalar(select(ResultSet.item_ids).where(ResultSet.user_id == ctx.user_id, ResultSet.name == name)) or []
    answered = set(read)
    kept = list(dict.fromkeys([*new_ids, *(i for i in existing if i not in answered)]))
    save_set(ctx, name, kept)


def s_score_labels(ctx: Ctx, stage: Stage):
    """One classification round over the run's categories and facets. The
    answers come from the cache or the provider; `core.assign` then turns them
    into a filing, with everything the owner, an agent or an import filed kept.
    Supports `preview` ($0 artifact-backed wire prompt manifest), `max_per_root N`,
    and `routing flat|coarse_to_fine|hybrid`."""
    toks = stage.toks()
    apply = bool(toks) and toks[-1].text.lower() == "apply" and not toks[-1].quoted
    preview_only = bool(toks) and not apply and toks[-1].text.lower() == "preview" and not toks[-1].quoted
    opt_toks = toks[:-1] if (apply or preview_only) else toks
    opts = _options(stage, opt_toks, {
        ">=": _threshold, "scope": lambda t: t, "targets": _one_of("categories", "facets", "all"), "shortlist": _shortlist_size,
        "max_per_root": _top, "routing": _one_of(*SCORE_ROUTINGS),
        "kind": _one_of(*SCORE_KINDS), "provider": _one_of(*DECIDERS), "new_as": _name})
    kind = opts.get("kind", "noul")
    provider = opts.get("provider", DEFAULT_DECIDER)
    routing = opts.get("routing", "flat")
    new_set_name = _scoped(ctx, opts.get("new_as", "needs_new_folder"))
    tree, within = ctx.tree(), None
    if "scope" in opts:
        top = tree.find(opts["scope"].text)
        if top is None:
            raise QueryError(f"No category at {opts['scope'].text}", opts["scope"].pos)
        within = tree.branch(str(top.stable_id))
    targets = opts.get("targets", "categories" if within else "all")
    if routing == "coarse_to_fine" and (within is not None or targets == "facets"):
        raise QueryError("routing coarse_to_fine applies to full category trees (targets categories, without scope)", stage.pos)
    criteria = tree.core.to_criteria("scorable" if targets == "all" else targets, within if targets != "facets" else None)
    if not criteria:
        raise QueryError("Nothing to score against: this run has no category or facet that may be asked about. Create some first.", stage.pos)
    categories = [c for c in criteria if c.kind == "category"]
    # Calibrated per-provider/mode/size cutoffs (decoupled from 0.85 in choice mode)
    profile = get_cutoffs(provider, "choice" if kind == "choice" else "noul", len(categories))
    accept = opts.get(">=", profile.accept)
    secondary_accept = profile.secondary_accept if kind == "choice" else max(accept, DEFAULT_SECONDARY_ACCEPT_CUTOFF)

    if apply and ctx.run is not None and not runs.gate_approved_for_apply(ctx.session, ctx.run):
        raise QueryError(
            f"Run {ctx.run.id} is gated=true: bulk `score_labels ... apply` requires Gate 3a or Gate 3b approval "
            f"for the current taxonomy in Kosha /runs/{ctx.run.id} (web session only).",
            stage.pos,
        )

    items = jev.scored_items(ctx.session, ctx.user_id, ctx.ids)
    thin, no_vector = len(ctx.ids) - len(items), 0
    size = opts.get("shortlist", SHORTLIST_LABELS)
    max_per_root = opts.get("max_per_root")
    if size is None or size >= len(categories):
        wanted = {i.id: [c.target_stable_id for c in criteria] for i in items}
    else:
        ids, vectors = _vectors(ctx, [int(i.id) for i in items])
        no_vector = len(items) - len(ids)
        held = set(map(str, ids))
        items = [i for i in items if i.id in held]
        try:
            near = core.shortlist_criteria(
                [str(i) for i in ids], vectors, categories, _embed_criteria(ctx, categories), size,
                taxonomy=tree.core if max_per_root else None, max_per_root=max_per_root,
            ) if ids else {}
        except EmbeddingError as exc:
            raise QueryError(f"score_labels cannot embed the category descriptions: {exc}. `shortlist all` needs no embeddings.", stage.pos) from None
        values = [c.target_stable_id for c in criteria if c.kind == "facet_value"]
        wanted = {i: [*sids, *values] for i, sids in near.items()}
    if not items:
        if kind == "choice" and categories and not preview_only:
            _save_gap_set(ctx, new_set_name, [], [])
        ctx.out.append("score_labels: no item in the set has enough text" + (" and an embedding (jobs: embed)" if no_vector else ""))
        return None
    try:
        client = jev.get_client(provider)
    except jev.cj.JevError as exc:
        raise ServiceUnavailable(f"score_labels: {exc}", stage.pos) from None

    if preview_only:
        prev = preview_prompts(client, items, tree.core, shortlist=wanted, kind="choice" if kind == "choice" else "noul", max_items=3)
        est = jev.estimate_score(ctx.user_id, items, tree.core, kind="choice" if kind == "choice" else "noul", shortlist=wanted, client=client)
        artifact_path = None
        if ctx.run is not None:
            artifact_path = trace_store.artifact_dir(ctx.run.id) / f"prompt_preview_{prev.manifest_hash[:12]}.json"
            artifact_path.write_text(prev.manifest_json, encoding="utf-8")
            ctx.run.params = {
                **(ctx.run.params or {}),
                "latest_prompt_hash": prev.manifest_hash,
                "latest_prompt_preview": {
                    "hash": prev.manifest_hash,
                    "provider": prev.provider,
                    "model": prev.model,
                    "kind": prev.kind,
                    "option_count": prev.option_count,
                    "total_bytes": prev.total_bytes,
                    "estimated_tokens": prev.estimated_tokens,
                    "est_usd": round(est.usd, 6),
                    "uncached_usd": round(est.uncached_usd, 6),
                    "excerpt": prev.excerpt,
                    "wire_name_warnings": list(prev.wire_name_warnings),
                },
            }
        ctx.out.append(
            f"prompt_preview ($0.00): provider={prev.provider} model={prev.model} kind={prev.kind} "
            f"options={prev.option_count} hash={prev.manifest_hash[:16]} bytes={prev.total_bytes} "
            f"est_tokens={prev.estimated_tokens} full_set_est=${est.usd:.4f} (uncached=${est.uncached_usd:.4f})"
        )
        if artifact_path is not None:
            ctx.out.append(f"  artifact: {artifact_path.name}")
        for w in prev.wire_name_warnings[:5]:
            ctx.out.append(f"  wire_name_warning: {w}")
        ctx.out.append(f"  excerpt:\n{prev.excerpt}")
        return f"preview hash={prev.manifest_hash[:12]}"

    try:
        asked = _score(ctx, stage, items, tree, criteria, wanted, kind, client, routing=routing)
    except jev.cj.JevError as exc:
        raise ServiceUnavailable(f"score_labels: {exc}", stage.pos) from None
    except ValueError as exc:  # e.g. more categories than one "which one?" question can hold
        raise QueryError(f"score_labels: {exc}", stage.pos) from None
    if asked is None:
        return None
    scored, note = asked
    # An item with an unanswered question keeps what it has; asking again retries only that question.
    read = [int(i.id) for i in items if i.id not in {*scored.failed_ids, *scored.withheld_ids}]

    taxonomy.lock_tree(ctx.session, ctx.user_id)
    if ctx.run is not None:
        halt, _ = runs.check_control(ctx.session, ctx.user_id, ctx.run)
        if halt:
            ctx.halted = True
            ctx.out.append(halt)
            return "halted"
        if apply and not runs.gate_approved_for_apply(ctx.session, ctx.run):
            raise QueryError(
                f"Run {ctx.run.id} taxonomy changed or gate approval was revoked before apply; re-approve Gate 3a/3b in Kosha /runs/{ctx.run.id}.",
                stage.pos,
            )
    before = taxonomy.snapshot(ctx.session, ctx.user_id, read, [ctx.run_id], evaluations=True)
    savepoint = ctx.session.begin_nested()
    tree, covered = ctx.tree(), {c.target_stable_id for c in criteria}
    held = taxonomy.held_labels(ctx.session, tree, read)
    for a in held.values():  # this round replaces the scorer's earlier word on what it covered
        a.categories = [m for m in a.categories if m.source != "classifier" or m.category_stable_id not in covered]
        a.facets = {slug: [m for m in ms if m.source != "classifier" or m.facet_value_stable_id not in covered] for slug, ms in a.facets.items()}
    result = taxonomy.reconcile(
        ctx.session, tree, read, held,
        scored=scored.scores,
        choices=scored.choice_selections,
        hashes=scored.classification_hashes,
        accept=accept,
        secondary_accept=secondary_accept,
        doubtful_below=profile.doubtful_below,
        branch_mass_rollup=(kind == "choice"),
    )
    found = core.diagnose({str(i): a for i, a in result.items()}, tree.core)
    new_ids = [int(i) for i in found["needs_new_category"]]
    _report(ctx, tree, result, criteria, accept, found=found)
    ctx.answers["p"], ctx.last_alias = {i: round(m.confidence, 4) for i, a in result.items() for m in a.categories
                                        if m.role == "primary" and m.confidence is not None}, "p"
    placed = sorted([(i, m.category_stable_id, m.role) for i, a in result.items() for m in a.categories]
                    + [(i, m.facet_value_stable_id, "facet") for i, a in result.items() for ms in a.facets.values() for m in ms])
    if apply and read and _gate(ctx, stage, read, f"{len(read)} items filed as above", placed):
        savepoint.commit()
        ctx.batch_id = taxonomy.save_batch(ctx.session, ctx.user_id, before)
        ctx.out.append(_done("score_labels apply", {"filed": len({i for i, _, _ in placed}), "of": len(read)}, ctx.batch_id))
    else:
        savepoint.rollback()
    if kind == "choice" and categories and not ctx.halted:  # keep source sets intact during apply previews or facet-only runs; preserve unresolved members on retry
        _save_gap_set(ctx, new_set_name, read, new_ids)
    if new_ids:
        suffix = f" (saved @{new_set_name})" if not ctx.halted else f" (will save @{new_set_name} on confirm)"
        ctx.out.append(f"  needs_new_folder: {len(new_ids)} items{suffix}")
    left = {"skipped_thin": thin, "no_vector": no_vector, "unanswered": len(scored.failed_ids), "withheld": len(scored.withheld_ids)}
    return note + "".join(f" {k}={n}" for k, n in left.items() if n)


def _report(ctx: Ctx, tree: taxonomy.Loaded, result: dict, criteria: list, accept: float,
            found: dict | None = None) -> None:
    found = core.diagnose({str(i): a for i, a in result.items()}, tree.core) if found is None else found
    states, hints = found["dispositions"], found["hints"]
    asked = Counter(c.kind for c in criteria)
    ctx.out.append(f"score_labels >= {accept}: placed {states['placed']} of {len(result)}, in more than one {found['multi_category']}, "
                   f"facet_only {states['facet_only']}, unplaced {states['unplaced']}, doubtful {found['doubtful']}; "
                   f"asked about {asked['category']} categories (empty {len(hints['empty'])}) and {asked['facet_value']} facet values")
    ctx.out += [f"  {tree.path(sid)}  {n}" for sid, n in sorted(hints["sizes"].items(), key=lambda kv: -kv[1])[:10] if n]
    ctx.out += [f"  facet {tree.core.path_or_slug(sid)}  {n}" for sid, n in sorted(found["facet_values"].items(), key=lambda kv: -kv[1])[:10] if n]
    ctx.out += [f"  just missed: {tree.path(sid)}  {n}" for sid, n in found["near_misses"][:5]]
    ctx.out += [f"  too broad: {tree.path(sid)} holds {share:.0%}" for sid, share in hints["broad"]]
    ctx.out += [f"  overlap: {tree.path(a)} / {tree.path(b)} share {shared}" for a, b, shared, _ in hints["overlap"][:5]]


# --- Summaries --------------------------------------------------------------
_COUNT_SQL = {
    "author": "SELECT coalesce('@' || i.author_handle, i.author_name, '(none)') AS v, count(*) AS n FROM items i WHERE i.id = ANY(:ids) GROUP BY 1",
    "source": "SELECT i.source AS v, count(*) AS n FROM items i WHERE i.id = ANY(:ids) GROUP BY 1",
    "lang": "SELECT coalesce(i.lang, '(none)') AS v, count(*) AS n FROM items i WHERE i.id = ANY(:ids) GROUP BY 1",
    "type": "SELECT t AS v, count(*) AS n FROM items i, unnest(i.content_types) t WHERE i.id = ANY(:ids) GROUP BY 1",
    "month": "SELECT to_char(coalesce(i.saved_at, i.saved_at_est, i.captured_at), 'YYYY-MM') AS v, count(*) AS n FROM items i WHERE i.id = ANY(:ids) GROUP BY 1",
    "year": "SELECT to_char(coalesce(i.saved_at, i.saved_at_est, i.captured_at), 'YYYY') AS v, count(*) AS n FROM items i WHERE i.id = ANY(:ids) GROUP BY 1",
    "domain": "SELECT l.domain AS v, count(DISTINCT l.item_id) AS n FROM item_links l WHERE l.item_id = ANY(:ids) AND l.domain IS NOT NULL GROUP BY 1",
    "folder": "SELECT c.name AS v, count(*) AS n FROM item_collections ic JOIN collections c ON c.id = ic.collection_id WHERE ic.item_id = ANY(:ids) GROUP BY 1",
    "category": "SELECT (SELECT string_agg(a.name, '/' ORDER BY a.depth) FROM categories a WHERE a.path @> c.path AND a.run_id = c.run_id) AS v, count(*) AS n "
                "FROM item_categories ic JOIN categories c ON c.id = ic.category_id WHERE ic.item_id = ANY(:ids) AND ic.run_id = :run GROUP BY c.id",
    "facet": "SELECT fa.slug || '/' || v.slug AS v, count(*) AS n FROM item_facets f JOIN facet_values v ON v.id = f.facet_value_id "
             "JOIN facets fa ON fa.id = f.facet_id WHERE f.item_id = ANY(:ids) AND f.run_id = :run GROUP BY 1",
    "origin": "SELECT ic.source AS v, count(DISTINCT ic.item_id) AS n FROM item_categories ic WHERE ic.item_id = ANY(:ids) AND ic.run_id = :run GROUP BY 1",
}


def s_count(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if not toks:
        ctx.out.append(f"count: {len(ctx.ids)}")
        return None
    if toks[0].text.lower() != "by" or len(toks) < 2 or toks[1].text.lower() not in COUNT_DIMS:
        raise QueryError(f"count by one of: {', '.join(COUNT_DIMS)}", (toks[1] if len(toks) > 1 else toks[0]).pos)
    dim = toks[1].text.lower()
    top = _options(stage, toks[2:], {"top": _top}).get("top", COUNT_DEFAULT_TOP)
    if dim == "state":
        found = dict(ctx.session.execute(select(disposition(ctx.run_id), func.count()).select_from(Item).where(_in_set(ctx.ids)).group_by(text("1"))).all())
        ctx.out += ["count by state:", *(f"  {state}  {found[state]}" for state in DISPOSITIONS if state in found)]
        return None
    order = "v DESC" if dim in ("month", "year") else "n DESC, v"
    rows = ctx.session.execute(text(f"SELECT v, n, count(*) OVER () AS total FROM ({_COUNT_SQL[dim]}) x ORDER BY {order} LIMIT :top"),
                               {"ids": ctx.ids, "run": ctx.run_id, "top": top}).all()
    ctx.out.append(f"count by {dim}:")
    ctx.out += [f"  {v}  {n}" for v, n, _ in rows]
    if rows and rows[0].total > len(rows):
        ctx.out.append(f"  ... {rows[0].total - len(rows)} more values (top {rows[0].total})")
    return None


def _summary(values: list[float]) -> str:
    if not values:
        return "n=0"
    fmt = lambda v: f"{v:.2f}" if isinstance(v, float) and not float(v).is_integer() else f"{int(v)}"  # noqa: E731
    return f"n={len(values)} min={fmt(min(values))} median={fmt(statistics.median(values))} max={fmt(max(values))} sum={fmt(sum(values))}"


def s_stats(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if len(toks) > 1:
        raise QueryError("stats takes one field at most", toks[1].pos)
    if toks:
        name = toks[0].text
        values = ctx.scores if name == "score" else ctx.answers.get(name)
        if values is not None:
            ctx.out.append(f"stats {name}: {_summary([values[i] for i in ctx.ids if i in values])}")
            ctx.out.append(f"  {_bands([values[i] for i in ctx.ids if i in values])}")
        elif name in STAT_FIELDS:
            found = ctx.session.scalars(text(f"SELECT {STAT_FIELDS[name]} FROM items WHERE id = ANY(:ids)"), {"ids": ctx.ids})
            ctx.out.append(f"stats {name}: {_summary([v for v in found if v is not None])}")
        else:
            raise QueryError(f"stats of one of: {', '.join([*STAT_FIELDS, 'score', *ctx.answers])}", toks[0].pos)
        return None
    row = ctx.session.execute(text("""
        SELECT count(*) AS n, count(DISTINCT i.author_handle) AS authors,
          min(coalesce(i.saved_at, i.saved_at_est, i.captured_at))::date AS first,
          max(coalesce(i.saved_at, i.saved_at_est, i.captured_at))::date AS last,
          coalesce(percentile_cont(0.5) WITHIN GROUP (ORDER BY char_length(coalesce(i.body, ''))), 0)::int AS median_len,
          count(*) FILTER (WHERE EXISTS (SELECT 1 FROM item_embeddings e WHERE e.item_id = i.id)) AS embedded,
          count(*) FILTER (WHERE i.starred) AS starred, count(*) FILTER (WHERE i.read_at IS NULL) AS unread
        FROM items i WHERE i.id = ANY(:ids)"""), {"ids": ctx.ids}).one()
    states = Counter(dict(ctx.session.execute(select(disposition(ctx.run_id), func.count()).select_from(Item).where(_in_set(ctx.ids)).group_by(text("1"))).all()))
    share = f"{states['placed'] / row.n:.0%}" if row.n else "0%"
    ctx.out.append(f"stats: n={row.n} authors={row.authors} saved={row.first}..{row.last} median_len={row.median_len} "
                   f"placed={states['placed']} ({share}) uncategorized={states['unplaced'] + states['unscored']} embedded={row.embedded} "
                   f"starred={row.starred} unread={row.unread}")
    for alias, values in ctx.answers.items():
        ctx.out.append(f"  {alias}: {_summary([values[i] for i in ctx.ids if i in values])}")
    return None


_library_terms: dict[int, tuple[float, int, dict[str, int]]] = {}  # user -> (time, items, stem -> items containing it)


def _stem_counts(ctx: Ctx, where_sql: str) -> dict[str, int]:
    """For each stem, how many of the selected items contain it (Postgres `ts_stat`)."""
    inner = f"SELECT tsv FROM items WHERE {where_sql}".replace("'", "''")
    return dict(ctx.session.execute(text(f"SELECT word, ndoc FROM ts_stat('{inner}', '{TERMS_WEIGHTS}')")).all())


def s_terms(ctx: Ctx, stage: Stage):
    """Stems distinctive to this set against the library, ranked by a
    smoothed log-odds z-score, so a stem must be both over-represented and
    frequent enough to trust. Feed one back as `grep stem*`."""
    toks = [t for t in stage.toks() if t.text.lower() != "top"]
    if len(toks) > 1:
        raise QueryError("terms [N]", toks[1].pos)
    top = number(toks[0], int, 1) if toks else TERMS_DEFAULT_TOP
    cached = _library_terms.get(ctx.user_id)
    if cached is None or time.monotonic() - cached[0] > TERMS_LIBRARY_TTL_S:
        scope = f"user_id = {int(ctx.user_id)} AND is_saved AND archived_at IS NULL"
        total = ctx.session.scalar(text(f"SELECT count(*) FROM items WHERE {scope}"))
        cached = _library_terms[ctx.user_id] = (time.monotonic(), total, _stem_counts(ctx, scope))
    _, lib_n, lib = cached
    set_n, rest_n = len(ctx.ids), lib_n - len(ctx.ids)
    if not ctx.ids or rest_n <= 0:
        ctx.out.append("terms: the set is empty or is the whole library; terms compares a subset with the rest")
        return None
    mine = _stem_counts(ctx, "id = ANY('{%s}'::bigint[])" % ",".join(str(int(i)) for i in ctx.ids))
    ranked = []
    for stem, a in mine.items():
        if a < TERMS_MIN_ITEMS or len(stem) < 3 or stem.isdigit() or "/" in stem or stem.startswith("http"):
            continue
        b = max(0, lib.get(stem, a) - a)  # items outside the set that contain the stem
        odds = math.log((a + 0.5) / (set_n - a + 0.5)) - math.log((b + 0.5) / (max(rest_n - b, 0) + 0.5))
        variance = 1 / (a + 0.5) + 1 / (set_n - a + 0.5) + 1 / (b + 0.5) + 1 / (max(rest_n - b, 0) + 0.5)
        ranked.append((odds / math.sqrt(variance), stem, a, a + b))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    ctx.out.append("terms (stem  z  in_set  in_library):")
    ctx.out += [f"  {stem}  {z:.1f}  {a}  {n}" for z, stem, a, n in ranked[:top]]
    return None


def _card_items(ctx: Ctx, ids: list[int]) -> list[core.Item]:
    """Build Constella Items carrying media extracts and link titles separately so sample_line renders
    independently truncated ``[author|domain] head150 ◇media100 →link70`` (DR-11)."""
    domains: dict[int, list[str]] = {}
    for item_id, domain in ctx.session.execute(text("SELECT DISTINCT item_id, domain FROM item_links WHERE item_id = ANY(:ids) AND domain IS NOT NULL"), {"ids": ids}):
        domains.setdefault(item_id, []).append(domain)
    rows = ctx.session.execute(
        text(f"""
            SELECT i.id, i.title, i.body, i.author_handle, i.author_name,
                   {media_gists()} AS media_gists,
                   {link_texts()} AS link_texts
            FROM items i WHERE i.id = ANY(:ids)
        """),
        {"ids": ids},
    )
    out = []
    for r in rows:
        meta: dict = {"author": f"@{r.author_handle}" if r.author_handle else r.author_name or "", "domain": domains.get(r.id, [])}
        if r.media_gists:
            meta["media"] = r.media_gists
        if r.link_texts:
            meta["link"] = r.link_texts
        out.append(core.Item(id=str(r.id), title=r.title, text=r.body or "", meta=meta))
    return out


_viz_jobs: dict[str, dict] = {}  # map_id -> {"status": "running"|"done"|"failed", "error": ...}


def _embedding_rev(ctx: Ctx, ids: list[int]) -> str:
    rows = ctx.session.execute(
        text("SELECT item_id, content_hash FROM item_embeddings WHERE model = :model AND item_id = ANY(:ids) ORDER BY item_id"),
        {"model": DOC_MODEL, "ids": ids},
    ).all()
    h = hashlib.sha256()
    for item_id, ch in rows:
        h.update(f"{item_id}:{ch};".encode())
    return h.hexdigest()[:16]


def _persist_map(user_id: int, run_id: int | None, map_id: str, emb_rev: str, vectors, names: list[str], groups: list,
                 prefix: str, snippets: dict[str, str]) -> Path:
    from constella.viz import compute_map_coords, draw_interactive_map, draw_map

    maps_dir = get_settings().kosha_trace_dir / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)
    gnames = {g.id: f"@{prefix}{g.id} ({g.size})" for g in groups}
    coords = compute_map_coords(vectors, names, groups, names=gnames)
    png_path = draw_map(None, names, groups, maps_dir / f"{map_id}.png", names=gnames, coords=coords)
    html_path = draw_interactive_map(coords, maps_dir / f"{map_id}.html", snippets=snippets, map_id=map_id)
    compact = [[int(item_id), round(float(pt[0]), 4), round(float(pt[1]), 4), int(gid)]
               for item_id, pt, gid in zip(coords.ids, coords.xy, coords.group_ids)]
    params = {
        "prefix": prefix,
        "group_sizes": {str(k): v for k, v in coords.group_sizes.items()},
        "group_names": {str(k): v for k, v in coords.group_names.items()},
        "png_path": str(png_path),
        "html_path": str(html_path),
    }
    with SessionLocal() as s:
        row = s.get(MapCoord, map_id)
        if row is None:
            row = MapCoord(map_id=map_id, user_id=user_id, run_id=run_id, embedding_rev=emb_rev, params=params, coords=compact)
            s.add(row)
        else:
            row.params, row.coords, row.embedding_rev, row.run_id = params, compact, emb_rev, run_id
        s.commit()
    return png_path


def s_groups(ctx: Ctx, stage: Stage):
    """Embedding groups (Constella `group`), each saved as a set and shown as a
    card. For k > 20 returns a compact index table covering ALL groups (DR-13);
    inspect media-rich cards selectively via ``group_cards @prefix 1..10``.
    ``viz`` generates a coordinate-gridded PNG + interactive HTML explorer (async
    background job above ASYNC_VIZ_THRESHOLD for Cloudflare 120s safety)."""
    toks = stage.toks()
    viz_async = False
    viz = False
    if toks and not toks[-1].quoted and toks[-1].text.lower() == "async" and len(toks) >= 2 and toks[-2].text.lower() == "viz":
        viz, viz_async, toks = True, True, toks[:-2]
    elif toks and not toks[-1].quoted and toks[-1].text.lower() == "viz":
        viz, toks = True, toks[:-1]
    k = None
    if toks and toks[0].text.isdigit():
        k = number(toks.pop(0), int, 1)
        if k > GROUPS_MAX_K:
            raise QueryError(f"At most {GROUPS_MAX_K} groups", stage.arg_pos)
    prefix = _scoped(ctx, _options(stage, toks, {"as": _name}).get("as", "g"))
    ids, vectors = _vectors(ctx, ctx.ids)
    if not ids:
        ctx.out.append("groups: no item in the set has an embedding yet (jobs: embed)")
        return None
    names = [str(i) for i in ids]
    # Numbered from 1, like the sets they are saved as.
    groups = [replace(g, id=g.id + 1) for g in core.group(vectors, names, k=k or min(GROUPS_DEFAULT_K, choose_k(len(ids))))]
    # Clear stale @prefix<N> sets from an earlier regrouping with a higher k
    old_sets = ctx.session.scalars(select(ResultSet).where(ResultSet.user_id == ctx.user_id, ResultSet.name.like(f"{prefix}%"))).all()
    new_names = {f"{prefix}{g.id}" for g in groups}
    for old in old_sets:
        if re.fullmatch(rf"{re.escape(prefix)}\d+", old.name) and old.name not in new_names:
            ctx.session.delete(old)
    for g in groups:
        save_set(ctx, f"{prefix}{g.id}", [int(i) for i in g.ids])
    criteria, criterion_vectors = [], None
    if not get_settings().kosha_demo:  # a demo pays for nothing, and naming the closest category embeds their descriptions
        criteria = ctx.tree().core.to_criteria("categories")
        try:
            criterion_vectors = _embed_criteria(ctx, criteria) if criteria else None
        except EmbeddingError:  # the cards are complete without the closest category
            criteria = []
    cards = core.cards(_card_items(ctx, ids), groups, fields=GROUP_CARD_FIELDS, criteria=criteria, criterion_vectors=criterion_vectors)
    ctx.snippets = {s.id: s.line for c in cards for s in (*c.typical, *c.edge)}
    if len(ctx.ids) > len(ids):
        ctx.out.append(f"groups: {len(ctx.ids) - len(ids)} items without an embedding left out")
    if len(groups) > 20:
        # Compact index table covering ALL k groups (never silently drops smallest niche clusters)
        ctx.max_tokens = max(ctx.max_tokens, 3500)
        for line in core.render_group_index(cards, prefix).split("\n"):
            ctx.out.append(re.sub(rf"^g{re.escape(prefix)}(?=\d)", f"@{prefix}", line))
        ctx.out.append(f"Inspect media-rich samples with: group_cards @{prefix} 1..10")
    else:
        for line in core.render_cards(cards, RESPONSE_MAX_TOKENS - 200, prefix).split("\n"):
            # Constella writes "g<prefix><n>"; here a group is a saved set, "@<prefix><n>".
            head, closest, rest = line.partition("  closest=")
            ctx.out.append((re.sub(rf"(^|=|,)g{re.escape(prefix)}(?=\d)", rf"\1@{prefix}", head) if re.match(rf"g{re.escape(prefix)}\d+  n=", line) else head) + closest + rest)
    if viz:
        _draw(ctx, ids, vectors, names, groups, prefix, force_async=viz_async)
    return f"saved @{prefix}1..@{prefix}{len(groups)}"


def _draw(ctx: Ctx, ids: list[int], vectors, names: list[str], groups: list, prefix: str, *, force_async: bool = False) -> None:
    """Persist 2-D UMAP map_coords + durable PNG & HTML explorer. Runs asynchronously above ASYNC_VIZ_THRESHOLD
    to stay well under Cloudflare's 120s timeout."""
    emb_rev = _embedding_rev(ctx, ids)
    rid_part = f"r{ctx.run.id}" if ctx.run is not None else "r0"
    map_id = f"m_{ctx.user_id}_{rid_part}_{emb_rev}_{prefix}_k{len(groups)}"
    if force_async or len(names) > ASYNC_VIZ_THRESHOLD:
        if _viz_jobs.get(map_id, {}).get("status") == "running":
            ctx.out.append(f"viz: map_id={map_id} is already computing in background")
            return
        _viz_jobs[map_id] = {"status": "running", "error": None}
        vec_copy = np.array(vectors, copy=True)
        snips_copy = dict(ctx.snippets)
        uid, rid = ctx.user_id, (ctx.run.id if ctx.run else None)

        def bg():
            try:
                _persist_map(uid, rid, map_id, emb_rev, vec_copy, list(names), list(groups), prefix, snips_copy)
                _viz_jobs[map_id] = {"status": "done", "error": None}
            except Exception as exc:
                _viz_jobs[map_id] = {"status": "failed", "error": str(exc)}

        threading.Thread(target=bg, name=f"kosha-viz-{map_id}", daemon=True).start()
        ctx.out.append(f"viz: started async full-corpus UMAP job map_id={map_id} ({len(names)} items, rev={emb_rev}); "
                       f"once ready, use map_region {map_id} ... or map_overlay {map_id} ...")
        return

    try:
        png_path = _persist_map(ctx.user_id, ctx.run.id if ctx.run else None, map_id, emb_rev, vectors, names, groups, prefix, ctx.snippets)
    except (ValueError, ImportError) as exc:
        ctx.out.append(f"viz: no map ({exc})")
        return
    ctx.image = base64.b64encode(png_path.read_bytes()).decode()
    ctx.out.append(f"viz: map_id={map_id} ({len(names)} items, gridded PNG + interactive HTML saved; use map_region {map_id} ... or map_overlay {map_id} ...)")


def s_group_cards(ctx: Ctx, stage: Stage):
    """Paged media-rich group cards: ``group_cards @prefix 1..10`` (8-10/page, ~5k token cap)."""
    toks = stage.toks()
    if not toks:
        raise QueryError("group_cards needs @prefix and range: group_cards @f 1..10", stage.pos)
    prefix = _scoped(ctx, toks[0].text.removeprefix("@"))
    start, end = 1, 10
    if len(toks) >= 2:
        m = re.fullmatch(r"(\d+)(?:\.\.(\d+))?", toks[1].text)
        if not m:
            raise QueryError("group_cards range must be N or start..end (e.g. 1..10)", toks[1].pos)
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start + 9
    if start < 1 or end < start:
        raise QueryError("group_cards range must satisfy 1 <= start <= end", stage.pos)

    rows = ctx.session.scalars(
        select(ResultSet).where(ResultSet.user_id == ctx.user_id, ResultSet.name.like(f"{prefix}%"))
    ).all()
    numbered: list[tuple[int, ResultSet]] = []
    for r in rows:
        m = re.fullmatch(rf"{re.escape(prefix)}(\d+)", r.name)
        if m:
            numbered.append((int(m.group(1)), r))
    numbered.sort(key=lambda x: x[0])
    if not numbered:
        raise QueryError(f"No saved group sets with prefix @{prefix}", toks[0].pos)
    picked = [(gid, r) for gid, r in numbered if start <= gid <= end]
    if not picked:
        raise QueryError(f"No groups in range {start}..{end} for @{prefix} (found 1..{numbered[-1][0]})", stage.pos)

    all_ids = list(dict.fromkeys(i for _, r in picked for i in (r.item_ids or [])))
    have_ids, vectors = _vectors(ctx, all_ids)
    vec_map = {item_id: vectors[idx] for idx, item_id in enumerate(have_ids)}
    rebuilt_groups = []
    for gid, r in picked:
        m_ids = [i for i in (r.item_ids or []) if i in vec_map]
        if not m_ids:
            continue
        mat = np.stack([vec_map[i] for i in m_ids])
        centroid = mat.mean(axis=0)
        norm = np.linalg.norm(centroid)
        if norm > 0:
            centroid = centroid / norm
        sims = mat @ centroid
        central = [str(m_ids[int(k)]) for k in np.argsort(-sims, kind="stable")[:3]]
        spread = [str(m_ids[int(k)]) for k in np.argsort(sims, kind="stable")[:2] if str(m_ids[int(k)]) not in central]
        rebuilt_groups.append(core.Group(id=gid, ids=[str(i) for i in m_ids], size=len(r.item_ids or []),
                                         centroid=centroid.astype(np.float32), cohesion=float(sims.mean()),
                                         central=central, spread=spread))
    ctx.max_tokens = GROUP_CARDS_MAX_TOKENS
    cards = core.cards(_card_items(ctx, have_ids), rebuilt_groups, fields=GROUP_CARD_FIELDS)
    ctx.ids = have_ids
    ctx.out.append(f"Showing groups @{prefix}{start}..@{prefix}{end} of {len(numbered)}:")
    for line in core.render_cards(cards, GROUP_CARDS_MAX_TOKENS - 200, prefix).split("\n"):
        ctx.out.append(re.sub(rf"(^|=|,)g{re.escape(prefix)}(?=\d)", rf"\1@{prefix}", line))
    return f"cards {len(rebuilt_groups)}"


def _load_map(ctx: Ctx, map_id: str, pos: int) -> tuple[MapCoord, "MapData"]:
    from constella.viz import MapData

    row = ctx.session.get(MapCoord, map_id)
    if row is None or row.user_id != ctx.user_id:
        job = _viz_jobs.get(map_id)
        if job and job.get("status") == "running":
            raise QueryError(f"Map {map_id} is still computing in background; retry shortly", pos)
        raise QueryError(f"No saved map {map_id!r}", pos)
    raw = row.coords or []
    ids = tuple(str(pt[0]) for pt in raw)
    xy = np.array([[pt[1], pt[2]] for pt in raw], dtype=np.float32) if raw else np.zeros((0, 2), dtype=np.float32)
    gids = tuple(int(pt[3]) for pt in raw)
    params = row.params or {}
    data = MapData(
        ids=ids,
        xy=xy,
        group_ids=gids,
        group_sizes={int(k): int(v) for k, v in (params.get("group_sizes") or {}).items()},
        group_names={int(k): str(v) for k, v in (params.get("group_names") or {}).items()},
    )
    return row, data


def s_map_region(ctx: Ctx, stage: Stage):
    """Select items inside a 2-D box, circle, or polygon from a persisted map_id:
    ``map_region <map_id> box <x1> <y1> <x2> <y2>``
    ``map_region <map_id> circle <cx> <cy> <r>``
    ``map_region <map_id> polygon <x1,y1;x2,y2;...>``
    """
    from constella.viz import map_region

    toks = stage.toks()
    if len(toks) < 3:
        raise QueryError("map_region <map_id> box|circle|polygon ...", stage.pos)
    map_id = toks[0].text
    shape = toks[1].text.lower()
    _, data = _load_map(ctx, map_id, toks[0].pos)
    try:
        if shape in ("box", "circle"):
            params = [float(t.text) for t in toks[2:]]
            matched = map_region(data, shape, params)
        elif shape == "polygon":
            raw_poly = " ".join(t.text for t in toks[2:])
            verts = []
            for pair in raw_poly.split(";"):
                pair = pair.strip()
                if not pair:
                    continue
                x_s, y_s = pair.split(",", 1)
                verts.append((float(x_s.strip()), float(y_s.strip())))
            matched = map_region(data, "polygon", verts)
        else:
            raise QueryError(f'Unknown map_region shape "{shape}"; use box, circle, or polygon', toks[1].pos)
    except ValueError as exc:
        raise QueryError(f"map_region: {exc}", stage.pos) from None
    ctx.ids = [int(i) for i in matched]
    return f"{shape} matched={len(ctx.ids)}"


def s_map_overlay(ctx: Ctx, stage: Stage):
    """Re-render cached map PNG highlighting one or more @sets or `state:uncategorized` at $0.00 (zero UMAP recompute)."""
    from constella.viz import map_overlay

    toks = stage.toks()
    if len(toks) < 2:
        raise QueryError("map_overlay <map_id> <@set|state:uncategorized> [...]", stage.pos)
    map_id = toks[0].text
    row, data = _load_map(ctx, map_id, toks[0].pos)
    highlights: dict[str, set[str]] = {}
    for tok in toks[1:]:
        label = tok.text
        if label.startswith("@"):
            rset = _load_set(ctx, label[1:], tok.pos)
            highlights[label] = {str(i) for i in (rset.item_ids or [])}
        else:
            q = _filter(label, tok.pos)
            where = _conditions(ctx, q, tok.pos)
            found_ids = list(ctx.session.scalars(select(Item.id).where(*where)))
            highlights[label] = {str(i) for i in found_ids}
    maps_dir = get_settings().kosha_trace_dir / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)
    out_path = maps_dir / f"{map_id}_overlay.png"
    try:
        map_overlay(data, highlights, out_path, title=f"Overlay on {map_id}: {', '.join(highlights)}")
    except (ValueError, ImportError) as exc:
        raise QueryError(f"map_overlay: {exc}", stage.pos) from None
    row.params = {**(row.params or {}), "overlay_png_path": str(out_path)}
    ctx.image = base64.b64encode(out_path.read_bytes()).decode()
    counts = ", ".join(f"{k}={len(v)}" for k, v in highlights.items())
    ctx.out.append(f"map_overlay {map_id} ($0.00, cached coords): {counts}")
    return f"overlay {counts}"


def s_neighbors(ctx: Ctx, stage: Stage):
    """Exact 1024-d cosine neighbor folder summary (decoupled from 2-D UMAP): ``@uncat | neighbors [k=5]``."""
    toks = stage.toks()
    k = 5
    for t in toks:
        m = re.fullmatch(r"k=(\d+)", t.text.lower())
        if m:
            k = max(1, int(m.group(1)))
        elif t.text.isdigit():
            k = max(1, int(t.text))
        elif t.text.lower() != "k":
            raise QueryError("neighbors [k=5]", t.pos)
    q_ids, q_vecs = _vectors(ctx, ctx.ids)
    if not q_ids:
        ctx.out.append("neighbors: no item in set has an embedding")
        return None
    # Reference set: all categorized items in the current run
    cat_rows = ctx.session.execute(text(_FILING_SQL["categories"]), {"ids": list(ctx.session.scalars(
        select(Item.id).where(Item.user_id == ctx.user_id, Item.is_saved, Item.archived_at.is_(None)))), "run": ctx.run_id}).all()
    ref_labels: dict[str, list[str]] = {}
    for item_id, path in cat_rows:
        ref_labels.setdefault(str(item_id), []).append(path.rstrip("*!"))
    ref_item_ids = [int(i) for i in ref_labels]
    r_ids, r_vecs = _vectors(ctx, ref_item_ids)
    if not r_ids:
        ctx.out.append("neighbors: no categorized items with embeddings to compare against")
        return None
    summary = core.neighbors_summary([str(i) for i in q_ids], q_vecs, [str(i) for i in r_ids], r_vecs, ref_labels, k=k)
    ctx.out.append(f"neighbors (exact 1024-d cosine, k={k}, items={summary['items']}):")
    for lbl, count, mean_sim in summary["top_labels"][:20]:
        ctx.out.append(f"  {lbl}  hits={count}  mean_cos={mean_sim:.3f}")
    return f"k={k} top={len(summary['top_labels'])}"


def s_outliers(ctx: Ctx, stage: Stage):
    """Exact 1024-d cosine outliers furthest from the set's unit centroid: ``where category:X | outliers [top 20]``."""
    toks = [t for t in stage.toks() if t.text.lower() != "top"]
    top = number(toks[0], int, 1) if toks else 20
    ids, vecs = _vectors(ctx, ctx.ids)
    if not ids:
        ctx.out.append("outliers: no item in set has an embedding")
        return None
    found = core.cluster_outliers([str(i) for i in ids], vecs, top=top)
    ctx.ids = [int(i) for i, _ in found]
    ctx.scores = {int(i): round(sim, 4) for i, sim in found}
    ctx.out.append(f"outliers (lowest cosine to centroid, top {len(found)}):")
    for item_id, sim in found:
        ctx.out.append(f"  id={item_id}  cos={sim:.3f}")
    return f"top={len(found)}"


# --- Rows -------------------------------------------------------------------
def _cut(value, chars: int | None) -> str:
    value = " ".join(str(value if value is not None else "").split())
    return value if not chars or len(value) <= chars else value[:chars].rstrip() + "…"


def _texts(ctx: Ctx, ids: list[int], chars: int) -> dict[int, str]:
    rows = ctx.session.execute(select(Item.id, Item.title, Item.body).where(_in_set(ids)))
    return {i: _cut(item_text(title, body), chars) for i, title, body in rows}


# What each item is filed under in one run, most important first: * main, ! pinned by the owner.
_FILING_SQL = {
    "categories": """
        SELECT ic.item_id, (SELECT string_agg(a.name, '/' ORDER BY a.depth) FROM categories a WHERE a.path @> c.path AND a.run_id = c.run_id)
          || CASE ic.role WHEN 'primary' THEN '*' ELSE '' END || CASE ic.source WHEN 'human' THEN '!' ELSE '' END
        FROM item_categories ic JOIN categories c ON c.id = ic.category_id WHERE ic.item_id = ANY(:ids) AND ic.run_id = :run
        ORDER BY array_position(ARRAY['primary','secondary','other'], ic.role), c.name""",
    "facets": """
        SELECT f.item_id, fa.slug || '/' || v.slug || CASE f.source WHEN 'human' THEN '!' ELSE '' END
        FROM item_facets f JOIN facet_values v ON v.id = f.facet_value_id JOIN facets fa ON fa.id = f.facet_id
        WHERE f.item_id = ANY(:ids) AND f.run_id = :run ORDER BY fa.sort, v.sort""",
}


def _rows(ctx: Ctx, ids: list[int], fields: list[tuple[str, int | None]]) -> list[dict]:
    """The asked-for fields of each item, cut to the asked-for length."""
    items = {i.id: i for i in ctx.session.scalars(select(Item).where(Item.user_id == ctx.user_id, _in_set(ids)))}
    names = {name for name, _ in fields}
    extra: dict[str, dict[int, list[str]]] = {}
    for name in names & _FILING_SQL.keys():
        extra[name] = {}
        for item_id, value in ctx.session.execute(text(_FILING_SQL[name]), {"ids": ids, "run": ctx.run_id}):
            extra[name].setdefault(item_id, []).append(value)
    if "state" in names:
        extra["state"] = {i: [state] for i, state in ctx.session.execute(select(Item.id, disposition(ctx.run_id)).where(_in_set(ids)))}
    if "media" in names:
        extra["media"] = {i: [gists] for i, gists in ctx.session.execute(text(
            f"SELECT i.id, {media_gists()} FROM items i WHERE i.id = ANY(:ids)"), {"ids": ids}) if gists}
    for name, sql in (("folder", "SELECT ic.item_id, c.name FROM item_collections ic JOIN collections c ON c.id = ic.collection_id WHERE ic.item_id = ANY(:ids)"),
                      ("domain", "SELECT DISTINCT item_id, domain FROM item_links WHERE item_id = ANY(:ids) AND domain IS NOT NULL")):
        if name in names:
            extra[name] = {}
            for item_id, value in ctx.session.execute(text(sql), {"ids": ids}):
                extra[name].setdefault(item_id, []).append(value)

    def value(item: Item, name: str):
        if name in extra:
            return ", ".join(extra[name].get(item.id, []))
        if name == "author":
            return f"@{item.author_handle}" if item.author_handle else (item.author_name or "")
        if name == "date":
            when = item.saved_at or item.saved_at_est or item.posted_at or item.captured_at
            return when.date().isoformat() if when else ""
        if name == "text":
            return item_text(item.title, item.body)
        if name == "score":
            return ctx.scores.get(item.id, "")
        if name in ctx.answers:
            return ctx.answers[name].get(item.id, "")
        return getattr(item, name)

    return [{name: (value(items[i], name) if name in ("id", "score") or name in ctx.answers
                    else _cut(value(items[i], name), chars or SHOW_DEFAULT_CHARS.get(name)))
             for name, chars in fields} for i in ids if i in items]


def _lines(rows: list[dict]) -> list[str]:
    return [" | ".join(str(v) for v in row.values()) for row in rows]


def _fields(ctx: Ctx, specs: list[Tok]) -> list[tuple[str, int | None]]:
    fields = []
    for tok in specs:
        for part in filter(None, tok.text.split(",")):
            name, _, chars = part.partition(":")
            if name not in SHOW_FIELDS and name not in ctx.answers:
                close = difflib.get_close_matches(name, [*SHOW_FIELDS, *ctx.answers], 1)
                raise QueryError(f'Unknown field "{name}"' + (f'; did you mean "{close[0]}"?' if close else
                                 f". Fields: {', '.join([*SHOW_FIELDS, *ctx.answers])}"), tok.pos)
            if chars and not chars.isdigit():
                raise QueryError(f'"{chars}" is not a length: {name}:80', tok.pos)
            fields.append((name, int(chars) if chars else None))
    return fields


def s_show(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if not toks:
        raise QueryError(f"show needs fields: show id author summary:80 (fields: {', '.join(SHOW_FIELDS)})", stage.pos)
    if toks[0].text.lower() == "full":
        return s_explore(ctx, Stage(stage.name, stage.arg[len("full"):], stage.pos, stage.arg_pos + len("full"), stage.raw))
    rows = _rows(ctx, ctx.ids[:SHOW_MAX_ROWS], _fields(ctx, toks))
    ctx.rows = rows
    ctx.row_lines = (len(ctx.out), len(rows), len(ctx.ids))
    ctx.out += _lines(rows)
    return None


def _full(ctx: Ctx, ids: list[int]) -> list[dict]:
    """Everything held about each item, as one block of text."""
    lines = {row["id"]: row for row in _rows(ctx, ids, [(name, FULL_FIELD_CHARS) for name in ("id", "categories", "facets", "state", "folder")])}
    media, links = ({i: value for i, value in ctx.session.execute(text(sql), {"ids": ids}) if value} for sql in (
        """SELECT m.item_id, string_agg(concat_ws(E'\\n', m.type || ': ' || coalesce(m.alt_text, ''), m.extract_summary, m.extract_text), E'\\n' ORDER BY m.position)
           FROM item_media m WHERE m.item_id = ANY(:ids) AND (m.alt_text IS NOT NULL OR m.extract_text IS NOT NULL) GROUP BY 1""",
        """SELECT l.item_id, string_agg(concat_ws(' — ', l.url, l.title, l.description), E'\\n' ORDER BY l.position)
           FROM item_links l WHERE l.item_id = ANY(:ids) GROUP BY 1"""))
    items = {i.id: i for i in ctx.session.scalars(select(Item).where(Item.user_id == ctx.user_id, _in_set(ids)))}
    out = []
    for i in (i for i in ids if i in items):
        item, row = items[i], lines[i]
        when = {k: v.date().isoformat() for k, v in (("saved", item.saved_at or item.saved_at_est), ("posted", item.posted_at)) if v}
        numbers = {k: getattr(item, k) for k in ("likes", "reposts", "replies", "views") if getattr(item, k)}
        learned = [f"{source}: {line}" for source, found in (item.evidence or {}).items() for line in ([found] if isinstance(found, str) else found)]
        parts = [("", f"## {i} {'@' + item.author_handle if item.author_handle else item.author_name or ''} {item.source} {item.url or ''}".rstrip()),
                 ("", " ".join(f"{k}={v}" for k, v in {**when, "lang": item.lang, **numbers}.items() if v)),
                 ("filed", " | ".join(filter(None, (row["state"], row["categories"], row["facets"])))), ("folder", row["folder"]),
                 ("title", item.title), ("text", item.body), ("english", item.body_en), ("media", media.get(i)), ("links", links.get(i)),
                 ("evidence", "\n".join(learned)), ("agent_note", item.agent_note), ("note", item.note), ("summary", item.summary)]
        out.append({"id": i, "full": "\n".join(f"{name}: {value}" if name else value for name, value in parts if value)})
    return out


def s_explore(ctx: Ctx, stage: Stage):
    """The first items of the set, whole. The last one that fits is cut where the response ends."""
    toks = stage.toks()
    if len(toks) > 1:
        raise QueryError(f"{stage.name} takes one number", toks[1].pos)
    n = number(toks[0], int, 1) if toks else FULL_ITEMS
    ctx.max_tokens = FULL_MAX_TOKENS
    left, rows = FULL_MAX_TOKENS * CHARS_PER_TOKEN - 1000, []  # room for the header and the closing hint
    for row in _full(ctx, ctx.ids[:n]):
        if left <= 0:
            break
        if len(row["full"]) > left:
            row["full"] = row["full"][:left] + "\n(cut here: the response is full)"
        left -= len(row["full"])
        rows.append(row)
    ctx.rows, ctx.row_lines = rows, (len(ctx.out), len(rows), len(ctx.ids))
    ctx.out += [row["full"] for row in rows]
    return None


def s_as(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if len(toks) != 1 or not toks[0].text.startswith("@"):
        raise QueryError("as @name", stage.arg_pos if stage.arg else stage.pos)
    ctx.saved = _scoped(ctx, _name(toks[0]))
    save_set(ctx, ctx.saved, ctx.ids)
    return f"saved @{ctx.saved}"


# --- Writes -----------------------------------------------------------------
def _gate(ctx: Ctx, stage: Stage, ids: list[int], what: str, plan=()) -> bool:
    """True when the write may be applied now. Otherwise the response becomes a
    preview with a confirm token bound to this stage, the run, this exact set
    and `plan` (what is written, when the stage alone does not say it)."""
    if len(ids) <= WRITE_DIRECT_MAX:
        return True
    digest = digest_of(stage.raw, ctx.run_id, ",".join(map(str, sorted(ids))), plan)
    if confirm_ok(ctx.user_id, digest, ctx.confirm):
        return True
    stale = ctx.confirm and not ctx.confirm_used
    ctx.confirm_out, ctx.halted = confirm_token(ctx.user_id, digest), True
    ctx.out.append(f"PREVIEW {stage.raw} -> {what}. Nothing written.")
    if stale:
        ctx.out.append("The confirm token sent does not match this write (it expired, or the set changed since the preview).")
    ctx.out += [f"  {line}" for line in _lines(_rows(ctx, ids[:PREVIEW_SAMPLES], _fields(ctx, [Tok(f, 0) for f in DEFAULT_ROW_FIELDS])))]
    ctx.out.append(f'To apply, call again with confirm="{ctx.confirm_out}" (valid {CONFIRM_TTL_S // 60} min).')
    return False


def _done(what: str, counts: dict, batch_id: int) -> str:
    return f"{what}: " + " ".join(f"{k}={v}" for k, v in counts.items()) + f" batch={batch_id} (undo: runs undo {batch_id})"


def _file(ctx: Ctx, stage: Stage, what: str, change) -> None:
    """One bulk change of filing. `change()` makes it and returns its counts; it
    is made inside a savepoint, so the preview shows what would really happen,
    and is kept only when the gate lets it through."""
    if not ctx.ids:
        return
    taxonomy.lock_tree(ctx.session, ctx.user_id)
    before = taxonomy.snapshot(ctx.session, ctx.user_id, ctx.ids, [ctx.run_id])
    savepoint = ctx.session.begin_nested()
    counts = change()
    if _gate(ctx, stage, ctx.ids, f"{len(ctx.ids)} items: " + " ".join(f"{k}={v}" for k, v in counts.items())):
        savepoint.commit()
        ctx.batch_id = taxonomy.save_batch(ctx.session, ctx.user_id, before)
        ctx.out.append(_done(what, counts, ctx.batch_id))
    else:
        savepoint.rollback()


def s_label(ctx: Ctx, stage: Stage):
    """File the set under a category as an agent. The owner's pins and rejections
    stand, and so does the run's limit of categories to an item."""
    toks = stage.toks()
    if not toks:
        raise QueryError('label needs a path: label "AI/RAG" [role primary|secondary] [describe "one line"]', stage.pos)
    opts = _options(stage, toks[1:], {"role": _one_of("primary", "secondary"), "describe": lambda t: t.text})
    path, known = "/".join(taxonomy.split_path(toks[0].text)), ctx.tree().find(toks[0].text)
    if known is None and not opts.get("describe", "").strip():
        raise QueryError(f'No category at "{path}". To create it, say in one line what belongs there: label "{path}" describe "..."', toks[0].pos)
    confidence = ctx.answers.get(ctx.last_alias, {})

    def change() -> dict:
        row = known or taxonomy.ensure_path(ctx.session, ctx.session.get(OrganizationRun, ctx.run_id), path, opts["describe"], status="proposed", origin="agent")
        return taxonomy.label(ctx.session, ctx.tree(), [(i, str(row.stable_id), opts.get("role"), confidence.get(i)) for i in ctx.ids])

    _file(ctx, stage, f'label "{path}"' + ("" if known else " (new, proposed)"), change)


def s_facet(ctx: Ctx, stage: Stage):
    """Set or take off one facet value, as an agent."""
    toks = stage.toks()
    if len(toks) != 1:
        raise QueryError(f'{stage.name} needs one value: {stage.name} "format/tutorial"', stage.arg_pos if stage.arg else stage.pos)
    tree = ctx.tree()
    value = tree.facet_value(toks[0].text)
    if value is None:
        options = ", ".join(tree.core.path_or_slug(s) for s in tree.values)
        raise QueryError(f'No facet value "{toks[0].text}". ' + (f"There are: {options[:300]}" if options else "This run has no facets."), toks[0].pos)
    stable_id = str(value.stable_id)
    _file(ctx, stage, stage.raw, lambda: taxonomy.label(ctx.session, tree, [(i, stable_id, None, None) for i in ctx.ids])
          if stage.name == "facet" else taxonomy.unlabel(ctx.session, tree, ctx.ids, stable_id))


def s_unlabel(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if len(toks) != 1:
        raise QueryError('unlabel needs one path: unlabel "AI/RAG"', stage.arg_pos if stage.arg else stage.pos)
    tree = ctx.tree()
    category = tree.find(toks[0].text)
    if category is None:
        raise QueryError(f'No category at "{toks[0].text}"', toks[0].pos)
    _file(ctx, stage, stage.raw, lambda: taxonomy.unlabel(ctx.session, tree, ctx.ids, str(category.stable_id)))


def s_enrich(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    action = toks[0].text.lower() if toks and not toks[0].quoted else ""
    if action not in ("fetch", "describe", "annotate"):
        raise QueryError('enrich fetch | enrich describe [max USD] [batch N] | enrich annotate "note"', stage.arg_pos if stage.arg else stage.pos)
    if not ctx.ids:
        return None
    if action == "fetch":
        if len(toks) > 1:
            raise QueryError("enrich fetch takes nothing more", toks[1].pos)
        counts = enrichment.fetch_links(ctx.session, ctx.user_id, ctx.ids)
        ctx.out.append("enrich fetch: links " + " ".join(f"{k}={v}" for k, v in counts.items()) + ("; run it again for the rest" if counts["left"] else ""))
        return None
    if action == "annotate":
        if len(toks) != 2 or not toks[1].quoted:
            raise QueryError('enrich annotate needs one note in quotes ("" takes it off)', toks[0].pos)
        note = " ".join(toks[1].text.split())
        if len(note) > NOTE_MAX_CHARS:
            raise QueryError(f"A note is one line of at most {NOTE_MAX_CHARS} characters", toks[1].pos)
        if _gate(ctx, stage, ctx.ids, f"{len(ctx.ids)} items, replacing the agent's note they have"):
            counts, ctx.batch_id = writes.annotate(ctx.session, ctx.user_id, ctx.ids, note or None)
            ctx.out.append(_done("enrich annotate", counts, ctx.batch_id))
        return None
    opts = _options(stage, toks[1:], {"max": lambda t: number(t, float), "batch": _top})
    limits = {"max_usd": opts.get("max", DESCRIBE_MAX_USD), "batch_size": opts.get("batch", DESCRIBE_BATCH)}
    try:
        dry, _ = enrichment.describe(ctx.session, ctx.user_id, ctx.ids, dry_run=True, **limits)
        if dry.unsent_ids:
            digest = digest_of("describe", ctx.text, ctx.run_id, sorted(dry.unsent_ids), f"{dry.usd:.6f}")
            if not confirm_ok(ctx.user_id, digest, ctx.confirm):
                ctx.confirm_out, ctx.halted = confirm_token(ctx.user_id, digest), True
                ctx.out.append(f"needs_confirm: enrich describe would send {len(dry.unsent_ids)} items in {dry.requests} requests, at most ${dry.usd:.4f} "
                               f"(it stops at ${limits['max_usd']:.2f}); {dry.cached} are described already. "
                               f'Nothing spent. Call again with confirm="{ctx.confirm_out}".')
                return None
        found, ctx.batch_id = enrichment.describe(ctx.session, ctx.user_id, ctx.ids, dry_run=False, run=ctx.run, **limits)
    except llm.NoKeyError as exc:
        raise ServiceUnavailable(f"enrich describe: {exc}", stage.pos) from None
    except (llm.LLMError, jev.BudgetError) as exc:
        raise QueryError(f"enrich describe: {exc}", stage.pos) from None
    ctx.usd += found.usd
    counts = {"described": len(found.lines), "cached": found.cached, "nothing_to_say": len(found.skipped_ids), "not_sent": len(found.unsent_ids)}
    ctx.out.append(_done("enrich describe", counts, ctx.batch_id) if ctx.batch_id else "enrich describe: " + " ".join(f"{k}={v}" for k, v in counts.items()))
    if found.error:
        ctx.out.append(f"  the last failure: {found.error}")
    return None


def s_state(ctx: Ctx, stage: Stage):
    if stage.arg:
        raise QueryError(f"{stage.name} takes nothing", stage.arg_pos)
    if ctx.ids and _gate(ctx, stage, ctx.ids, f"{len(ctx.ids)} items"):
        counts, ctx.batch_id = writes.set_state(ctx.session, ctx.user_id, ctx.ids, stage.name)
        ctx.out.append(_done(stage.name, counts, ctx.batch_id))


def s_list(ctx: Ctx, stage: Stage):
    toks = stage.toks()
    if len(toks) != 1 or not toks[0].text.strip():
        raise QueryError('list needs a name: list "To read"', stage.arg_pos if stage.arg else stage.pos)
    if ctx.ids and _gate(ctx, stage, ctx.ids, f"{len(ctx.ids)} items appended to the list"):
        counts, ctx.batch_id = writes.add_to_list(ctx.session, ctx.user_id, ctx.ids, toks[0].text.strip())
        ctx.out.append(_done(stage.raw, counts, ctx.batch_id))


def s_save(ctx: Ctx, stage: Stage):
    """`save view "name"`: keeps the pipeline's filter (and sort) as a saved
    view. A view is a live filter, so only `where ... [| sort ...]` can be one."""
    toks = stage.toks()
    if len(toks) != 2 or toks[0].text.lower() != "view" or not toks[1].text.strip():
        raise QueryError('save view "name"', stage.arg_pos if stage.arg else stage.pos)
    middle = ctx.stages[1:-1]
    if ctx.source_query is None or len(middle) > 1 or (middle and (middle[0].name != "sort" or middle[0].toks()[0].text not in SORT_KEYS)):
        raise QueryError('A saved view is a filter and a sort only: where <filter> [| sort <key>] | save view "name". '
                         "To keep a set of items, use: list \"name\"", stage.pos)
    query = ctx.source_query
    if middle:
        sort = middle[0].toks()
        query = f"{query} sort:{sort[0].text}" + ("-asc" if len(sort) == 2 and sort[1].text.lower() == "asc" else "")
    name = toks[1].text.strip()
    view = ctx.session.scalar(select(SavedView).where(SavedView.user_id == ctx.user_id, SavedView.name == name))
    if view is None:
        view = SavedView(user_id=ctx.user_id, name=name)
        ctx.session.add(view)
    elif view.query != query.strip():
        # Replacing someone's saved view needs a confirm token bound to the old and the new filter.
        digest = digest_of(stage.raw, view.query, query.strip())
        if not confirm_ok(ctx.user_id, digest, ctx.confirm):
            ctx.confirm_out, ctx.halted = confirm_token(ctx.user_id, digest), True
            ctx.out.append(f'PREVIEW {stage.raw}: a view with this name exists ({view.query or "(everything)"}) and would be '
                           f'replaced by: {query.strip() or "(everything)"}. Nothing written.')
            ctx.out.append(f'To replace it, call again with confirm="{ctx.confirm_out}" (valid {CONFIRM_TTL_S // 60} min), or pick another name.')
            return
    view.query = query.strip()
    ctx.out.append(f'saved view "{name}": {view.query or "(everything)"}')


STAGES = {
    "where": s_where, "grep": s_grep, "semantic": s_semantic, "hybrid": s_hybrid, "similar": s_similar, "rerank": s_rerank, "sort": s_sort,
    "head": s_head, "tail": s_tail, "skip": s_skip, "sample": s_sample, "jev": s_jev, "score_labels": s_score_labels,
    "union": s_union, "intersect": s_intersect, "except": s_except, "count": s_count, "stats": s_stats, "terms": s_terms,
    "groups": s_groups, "neighbors": s_neighbors, "outliers": s_outliers,
    "show": s_show, "explore": s_explore, "as": s_as, "label": s_label, "unlabel": s_unlabel, "facet": s_facet,
    "unfacet": s_facet, "enrich": s_enrich, "list": s_list,
    "save": s_save, **{name: s_state for name in writes.STATE_WRITES},
}


def _is_write(stage: Stage) -> bool:
    return stage.name in WRITE_STAGES or (stage.name == "score_labels" and stage.arg.rstrip().lower().endswith("apply"))


def _render(ctx: Ctx, trace: list[dict]) -> str:
    """Header, one trace line, then the body, cut at whole lines to stay under
    the response cap; a cut inside `show` rows says how to get the rest."""
    head = f"n={len(ctx.ids)} spent=${ctx.spent:.4f}"
    if ctx.run is not None:
        budget = jev.run_budget(load_settings(ctx.session, ctx.user_id), (ctx.run.params or {}).get("budget_usd"))
        head += f" run={ctx.run.id} ${jev.run_spend(ctx.session, ctx.user_id, ctx.run.id):.4f}/${budget:.2f}"
    if ctx.saved:
        head += f" saved=@{ctx.saved} ({SET_TTL.days}d)"
    steps = " | ".join(f"{t['stage']} {t['in']}→{t['out']}" + (f" ${t['usd']:.4f}" if t["usd"] else "")
                       + (f" ({t['note']})" if t["note"] else "") for t in trace)
    lines = [head, steps]
    budget = ctx.max_tokens * CHARS_PER_TOKEN - len(head) - len(steps) - 120  # room for the closing hint
    for n, line in enumerate(ctx.out):
        budget -= len(line) + 1
        if budget < 0:
            if ctx.row_lines and ctx.row_lines[0] <= n:
                shown = n - ctx.row_lines[0]
                ctx.rows = ctx.rows[:shown]
                lines.append(f'showing {shown} of {ctx.row_lines[2]}; more: add "| skip {shown}" before show')
            else:
                lines.append("(cut at the response cap; narrow with head / top N, or ask for fewer fields)")
            return "\n".join(lines)
        lines.append(line)
    if ctx.row_lines and ctx.row_lines[1] < ctx.row_lines[2]:
        lines.append(f'showing {ctx.row_lines[1]} of {ctx.row_lines[2]}; more: add "| skip {ctx.row_lines[1]}" before show')
    return "\n".join(lines)


def run_query(session: Session, user_id: int, pipeline: str, confirm: str | None = None, run_id: int | None = None,
              set_prefix: str = "", reason: str | None = None) -> dict:
    """Run one pipeline and commit. Raises `QueryError` (message, position)
    for anything wrong with the text. Returns `text` (what an agent reads)
    plus the same facts as fields for the web app. With `set_prefix` (Ask),
    every set the pipeline saves gets that prefix, so it cannot replace a set
    saved elsewhere. With `run_id` (an open trial), categories and facets are
    read and written there, the run's budget applies, and each stage is a step
    of the run's trace, with `reason` as the agent gave it."""
    pipeline = (pipeline or "").strip()
    if pipeline.lower() in ("help", "?"):
        return {"text": GRAMMAR, "n": 0, "stages": [], "spent_usd": 0.0}
    if len(pipeline) > PIPELINE_MAX_CHARS:
        raise QueryError(f"A pipeline is at most {PIPELINE_MAX_CHARS} characters; save a long id list as a set first (as @name)", PIPELINE_MAX_CHARS)
    ctx = Ctx(session, user_id, pipeline, confirm, set_prefix=set_prefix)
    ctx.run_id = taxonomy.active_run_id(session, user_id)
    if run_id is not None and run_id != ctx.run_id:
        ctx.run = session.get(OrganizationRun, run_id)
        if ctx.run is None or ctx.run.user_id != user_id or ctx.run.status not in taxonomy.TRIAL_STATUSES:
            raise QueryError(f"No open trial run {run_id}", 0)
        ctx.run_id = run_id
    stages = ctx.stages = split(pipeline)
    first = stages[0]
    if first.name not in ("where", "@", "all", "group_cards", "map_region", "map_overlay"):
        raise QueryError('A pipeline starts with "where <filter>", "@name", "all", "group_cards", "map_region", or "map_overlay"', first.pos)
    for stage in stages[1:]:
        if stage.name not in STAGES:
            close = difflib.get_close_matches(stage.name, STAGES, 1)
            raise QueryError(f'Unknown stage "{stage.name}"' + (f'; did you mean "{close[0]}"?' if close else '. Send "help" for the grammar.'), stage.pos)
    demo.check_stages(stages)
    for stage in stages[:-1]:
        if _is_write(stage):
            raise QueryError(f"{stage.name} writes, so it must be the last stage", stage.pos)

    queued_feedback: list[dict] = []
    if ctx.run is not None:
        halt, queued_feedback = runs.check_control(session, user_id, ctx.run)
        if halt:
            lines = [halt]
            if queued_feedback:
                lines.append(f"queued_owner_feedback ({len(queued_feedback)}):")
                for fb in queued_feedback:
                    ctx_str = f" context={fb['context_ref']}" if fb.get("context_ref") else ""
                    lines.append(f"  id={fb['id']} targets={','.join(fb['targets'])}{ctx_str} body={fb['body']!r}")
            session.commit()
            return {"text": "\n".join(lines), "n": 0, "stages": [], "spent_usd": 0.0, "rows": [], "set": None,
                    "confirm": None, "batch_id": None, "image": None}

    trace = []
    for n, stage in enumerate(stages):
        entered, started, ctx.usd = len(ctx.ids), time.perf_counter(), 0.0
        if n and not entered and stage.name in WRITE_STAGES and stage.name != "save":
            ctx.out.append(f"{stage.name}: nothing to write, the set is empty")
        if n == 0:
            note = {
                "where": lambda: s_where(ctx, stage, source=True),
                "@": lambda: s_set(ctx, stage),
                "all": lambda: s_all(ctx, stage),
                "group_cards": lambda: s_group_cards(ctx, stage),
                "map_region": lambda: s_map_region(ctx, stage),
                "map_overlay": lambda: s_map_overlay(ctx, stage),
            }[stage.name]()
        else:
            try:
                note = STAGES[stage.name](ctx, stage)
            except taxonomy.TaxonomyError as exc:
                raise QueryError(f"{stage.name}: {exc.message}", stage.pos) from None
        ctx.spent += ctx.usd
        # Ask's allowance is for the whole question: a later paid stage sees what this one left
        # (Ask's own `_run_tool` puts the variable back when the pipeline ends).
        allowance = jev.call_allowance.get()
        if allowance is not None and ctx.usd:
            jev.call_allowance.set(max(allowance - ctx.usd, 0.0))
        trace.append({"stage": "@" + stage.arg.strip() if stage.name == "@" else stage.name, "in": entered, "out": len(ctx.ids),
                      "usd": round(ctx.usd, 6), "ms": round((time.perf_counter() - started) * 1000), "note": note})
        if ctx.run is not None:
            trace_store.step(ctx.run_id, {"@": "set"}.get(stage.name, stage.name), reason or stage.raw, counts={"items_in": entered, "items_out": len(ctx.ids)},
                             params={"stage": stage.raw}, item_ids=ctx.ids, spend={"usd": round(ctx.usd, 6)} if ctx.usd else None, snippets=ctx.snippets or None)
            ctx.snippets = {}
        if ctx.halted:
            break
    if not ctx.out and not ctx.halted:  # no stage asked for anything: a few compact rows
        ctx.out = _lines(_rows(ctx, ctx.ids[:DEFAULT_ROWS], _fields(ctx, [Tok(f, 0) for f in DEFAULT_ROW_FIELDS])))
    if queued_feedback:
        ctx.out.append(f"queued_owner_feedback ({len(queued_feedback)}, ack via runs ack_feedback):")
        for fb in queued_feedback:
            ctx_str = f" context={fb['context_ref']}" if fb.get("context_ref") else ""
            ctx.out.append(f"  id={fb['id']} targets={','.join(fb['targets'])}{ctx_str} body={fb['body']!r}")
    session.commit()
    return {"text": _render(ctx, trace), "n": len(ctx.ids), "stages": trace, "spent_usd": round(ctx.spent, 6),
            "rows": ctx.rows, "set": ctx.saved, "confirm": ctx.confirm_out, "batch_id": ctx.batch_id,
            "image": ctx.image}
