"""The qualifier language (SEARCH_DESIGN.md section B).

`parse()` turns the search-bar text into one filter AST plus the query-level
parts (rank text, `similar:`, `sort:`, `include:`). `compile_filter()` turns the
AST into SQLAlchemy conditions on `Item`. Every error is a `QueryError` with a
character position, so the bar can underline the offending token.
"""
from __future__ import annotations

import difflib
import re
from collections.abc import Collection as Ids
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, cast, exists, func, literal, literal_column, not_, or_, select, true
from sqlalchemy.orm import Session, aliased

from kosha.items_query import DISPOSITIONS, STABLE_ORDER, STABLE_ORDER_ASC, UNCATEGORIZED, state_condition
from kosha.models import (
    Category,
    Collection,
    Facet,
    FacetValue,
    Item,
    ItemCategory,
    ItemCollection,
    ItemFacet,
    ItemLink,
    ItemMedia,
    ItemRelation,
    List,
    ListItem,
    Ltree,
    ResultSet,
    UserActiveRun,
)

# --- Tunables ---------------------------------------------------------------
LONG_BODY_CHARS = 1000  # `is:long`
THIN_TEXT_CHARS = 40  # `is:thin`: less text than this and no media extract
TS_CONFIGS = ("english", "simple")  # a query term is tried stemmed and as written
# `has:code`: a link to one of these hosts, or text that shows code or an install command.
CODE_DOMAINS = ("github.com", "gist.github.com", "gitlab.com", "git.new", "colab.research.google.com", "kaggle.com", "replit.com")
CODE_TEXT_REGEX = "```|(pip|npm|pnpm|brew|cargo) install|npx |uvx |git clone|docker run"
# `domain:` also matches the same site's other host names.
DOMAIN_ALIASES = {"youtube.com": ("youtu.be",), "x.com": ("twitter.com",), "twitter.com": ("x.com",), "github.com": ("git.new",)}
# `from:name` with no exact handle or name falls back to authors containing
# the text, then to the closest by trigram similarity (a misspelling).
FROM_SIMILARITY = 0.45
FROM_MAX_AUTHORS = 20
# Words a date qualifier takes besides dates and `30d`: `saved:today`, `posted:lastmonth`.
DATE_WORDS = ("today", "yesterday", "thisweek", "lastweek", "thismonth", "lastmonth", "thisyear", "lastyear")

# `in:` field -> (tsvector column, weight label); see kosha.search.index.
FIELDS = {
    "title": ("tsv", "a"), "body": ("tsv", "b"), "quote": ("tsv", "c"), "link": ("tsv", "c"),
    "summary": ("tsv", "d"), "note": ("tsv_extra", "a"), "transcript": ("tsv_extra", "b"),
    "image": ("tsv_extra", "c"),
}
CONTENT_TYPES = ("text", "image", "video", "audio", "article", "document", "link")
SORT_KEYS = ("relevance", "saved", "posted", "captured", "likes", "views", "reposts", "replies",
             "duration", "len", "conf", "random")
DEFAULT_DESC = True  # every sort key defaults to largest / newest first


@dataclass(frozen=True)
class Key:
    type: str  # str | enum | int | float | duration | date | category | facet | field | special
    hint: str
    example: str
    values: tuple[str, ...] = ()


KEYS: dict[str, Key] = {
    "from": Key("str", "author: @handle is exact; a name also matches part of a name or a near spelling", "from:@simonw"),
    "quotes": Key("str", "quotes a post by this author, or this item id", "quotes:@karpathy"),
    "replies-to": Key("str", "replies to this author", "replies-to:@karpathy"),
    "thread": Key("int", "every held post of this item's thread", "thread:1234"),
    "source": Key("str", "where it was saved from", "source:x"),
    "folder": Key("str", "source folder or playlist", 'folder:"Coding with AI"'),
    "list": Key("str", "one of your lists", 'list:"To read"'),
    "id": Key("int", "these items", "id:18234,9912"),
    "type": Key("enum", "content type", "type:video", CONTENT_TYPES),
    "has": Key("enum", "a part is present", "has:link",
               ("image", "video", "audio", "article", "document", "link", "quote", "note", "summary",
                "transcript", "image-text", "media", "code", "translation")),
    "lang": Key("str", "language code", "lang:en"),
    "len": Key("int", "characters of body", "len:>1000"),
    "duration": Key("duration", "longest video or audio", "duration:<5m"),
    "domain": Key("str", "a link points at this domain", "domain:github.com"),
    "site": Key("str", "same as domain:", "site:github.com"),
    "link": Key("str", "a link's URL or title contains this", "link:pgvector"),
    "posted": Key("date", "when it was posted", "posted:2026-03..2026-05"),
    "after": Key("date", "posted on or after", "after:30d"),
    "before": Key("date", "posted before", "before:2026-01"),
    "saved": Key("date", "when you saved it (approximate where estimated)", "saved:2026-03..2026-05"),
    "captured": Key("date", "when Kosha first stored it", "captured:1d.."),
    "recent": Key("int", "the N most recently saved", "recent:500"),
    "is": Key("enum", "state", "is:starred",
              ("starred", "read", "unread", "archived", "thread", "reply", "thin", "long", "moved")),
    "likes": Key("int", "likes at the source", "likes:>1000"),
    "reposts": Key("int", "reposts at the source", "reposts:>100"),
    "replies": Key("int", "replies at the source", "replies:>50"),
    "views": Key("int", "views at the source", "views:>100000"),
    "category": Key("category", "filed here or anywhere inside it; =category: is this one only", "category:AI/RAG"),
    "facet": Key("facet", "a facet value; several of one facet widen, two facets narrow", "facet:use/try"),
    "state": Key("enum", "where filing stands; uncategorized is unplaced and unscored together", "state:uncategorized",
                 (UNCATEGORIZED, *DISPOSITIONS)),
    "origin": Key("enum", "who filed it", "origin:human", ("human", "agent", "classifier", "import")),
    "conf": Key("float", "how sure the scorer was of a category", "conf:<0.9"),
    "title": Key("field", "words in the title", "title:hnsw"),
    "note": Key("field", "words in your note", "note:todo"),
    "in": Key("special", "search only these fields", "in:title,note", tuple(FIELDS)),
    "sort": Key("special", "order of results", "sort:likes", SORT_KEYS),
    "similar": Key("special", "rank by similarity to an item or @set", "similar:18234"),
    "include": Key("special", "also show archived or context items", "include:archived", ("archived", "context")),
}
# In the design but needing data Kosha does not hold yet.
NOT_YET = {"mentions", "kind", "linkkind", "stars", "bookmarks"}
FILING_KEYS = ("origin", "conf")  # read together with the category or facet in the same group
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600}
RELATIVE_UNITS = {"h": 3600, "d": 86400, "w": 7 * 86400, "y": 365 * 86400}


class QueryError(ValueError):
    def __init__(self, message: str, position: int):
        super().__init__(message)
        self.message, self.position = message, position

    def as_dict(self) -> dict:
        return {"message": self.message, "position": self.position}


# --- AST --------------------------------------------------------------------
# `raw` is the canonical source text of an atom (used to print the query back);
# `pos` is where it started. Neither takes part in equality.
@dataclass(frozen=True)
class And:
    children: tuple


@dataclass(frozen=True)
class Or:
    children: tuple


@dataclass(frozen=True)
class Not:
    child: Any


@dataclass(frozen=True)
class Pred:
    key: str
    op: str  # eq | gt | ge | lt | le | range (inclusive numbers; half-open [start, end) dates)
    value: Any
    raw: str = field(default="", compare=False)
    pos: int = field(default=0, compare=False)


@dataclass(frozen=True)
class CategoryRef:
    path: str
    exact: bool = False  # this category only, not what is inside it
    raw: str = field(default="", compare=False)
    pos: int = field(default=0, compare=False)


@dataclass(frozen=True)
class FacetRef:
    facet: str
    value: str
    raw: str = field(default="", compare=False)
    pos: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Text:
    kind: str  # word | phrase | prefix | fuzzy | regex
    value: str
    fields: tuple[str, ...] = ()
    raw: str = field(default="", compare=False)
    pos: int = field(default=0, compare=False)


@dataclass(frozen=True)
class SetRef:
    name: str
    raw: str = field(default="", compare=False)
    pos: int = field(default=0, compare=False)


@dataclass
class Query:
    filter: Any = None  # the whole tree, or None for "everything"
    # Bare words and phrases at the top level: in ranked modes they leave the
    # filter and feed the rankers instead (SEARCH_DESIGN C.1).
    rank_atoms: tuple[Text, ...] = ()
    rank_terms: tuple[str, ...] = ()  # every positive word and "phrase", for the rankers
    rank_text: str = ""  # the same, joined: what gets embedded
    similar: str | None = None  # an item id, or "@name"
    sort: tuple[str, bool] | None = None  # (key, descending)
    include: frozenset[str] = frozenset()
    chips: list[dict] = field(default_factory=list)  # one per token, for the UI


# --- Tokenizer --------------------------------------------------------------
@dataclass(frozen=True)
class Token:
    kind: str  # lparen | rparen | or | and | not | minus | term
    text: str
    start: int
    end: int


def tokenize(q: str) -> list[Token]:
    """Split on whitespace and parentheses, keeping "quoted text" and /regex/
    whole. A `-` at the start of a term is its own token."""
    tokens: list[Token] = []
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
        elif c in "()":
            tokens.append(Token("lparen" if c == "(" else "rparen", c, i, i + 1))
            i += 1
        elif c == "-" and i + 1 < n and not q[i + 1].isspace() and q[i + 1] != ")":
            tokens.append(Token("minus", c, i, i + 1))
            i += 1
        else:
            start = i
            closing = _regex_end(q, i) if c == "/" else None
            if closing:
                i = closing
            else:
                while i < n and not q[i].isspace() and q[i] not in "()":
                    if q[i] == '"':
                        close = q.find('"', i + 1)
                        if close < 0:
                            raise QueryError('Missing closing quote "', i)
                        i = close
                    i += 1
            text = q[start:i]
            tokens.append(Token(text.lower() if text in ("OR", "AND", "NOT") else "term", text, start, i))
    return tokens


def _regex_end(q: str, start: int) -> int | None:
    """Index just past the closing slash of a /regex/ starting at `start`, or
    None when this is only a word that begins with a slash."""
    i = start + 1
    while i < len(q):
        if q[i] == "\\":
            i += 2
            continue
        if q[i] == "/":
            ends_term = i + 1 == len(q) or q[i + 1].isspace() or q[i + 1] == ")"
            return i + 1 if ends_term and i > start + 1 else None
        i += 1
    return None


# --- Value parsing ----------------------------------------------------------
def _unquote(value: str) -> str:
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


def _split_commas(value: str) -> list[str]:
    """Split on commas that are outside quotes."""
    return [p for p in re.findall(r'(?:"[^"]*"|[^,"])+', value) if p]


def _int(value: str, pos: int) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmM]?)", value.replace("_", ""))
    if not match:
        raise QueryError(f'"{value}" is not a number', pos)
    return int(float(match.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[match.group(2).lower()])


def _float(value: str, pos: int) -> float:
    try:
        return float(value)
    except ValueError:
        raise QueryError(f'"{value}" is not a number', pos) from None


def _duration(value: str, pos: int) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smh]?)", value)
    if not match:
        raise QueryError(f'"{value}" is not a duration; use 90s, 5m or 2h', pos)
    return int(float(match.group(1)) * DURATION_UNITS[match.group(2) or "s"])


def _word_period(word: str, now: datetime) -> tuple[datetime, datetime]:
    """The [start, end) span of a DATE_WORDS value, in UTC. Weeks start on Monday."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    last_month = (month - timedelta(days=1)).replace(day=1)
    week = day - timedelta(days=day.weekday())
    return {
        "today": (day, day + timedelta(days=1)), "yesterday": (day - timedelta(days=1), day),
        "thisweek": (week, week + timedelta(days=7)), "lastweek": (week - timedelta(days=7), week),
        "thismonth": (month, (month + timedelta(days=32)).replace(day=1)), "lastmonth": (last_month, month),
        "thisyear": (day.replace(month=1, day=1), day.replace(year=day.year + 1, month=1, day=1)),
        "lastyear": (day.replace(year=day.year - 1, month=1, day=1), day.replace(month=1, day=1)),
    }[word]


def _period(value: str, pos: int, now: datetime) -> tuple[datetime, datetime]:
    """A date bound as the [start, end) span it covers: a day, month or year,
    a word such as `lastmonth`, or the single instant "N units ago" for a
    relative value such as 30d."""
    if value.lower() in DATE_WORDS:
        return _word_period(value.lower(), now)
    match = re.fullmatch(r"(\d+)([hdwy])", value)
    if match:
        instant = now - timedelta(seconds=int(match.group(1)) * RELATIVE_UNITS[match.group(2)])
        return instant, instant
    match = re.fullmatch(r"(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", value)
    try:
        if not match:
            raise ValueError
        year, month, day = (int(g) if g else None for g in match.groups())
        start = datetime(year, month or 1, day or 1, tzinfo=UTC)
        if day:
            end = start + timedelta(days=1)
        elif month:
            end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
        else:
            end = datetime(year + 1, 1, 1, tzinfo=UTC)
        return start, end
    except ValueError:
        raise QueryError(f'"{value}" is not a date; use 2026-03-14, 2026-03, 2026, 30d or one of: {", ".join(DATE_WORDS)}', pos) from None


def _date_pred(key: str, value: str, raw: str, pos: int, now: datetime) -> Pred:
    """Every date qualifier becomes a half-open range on its column."""
    relative = bool(re.fullmatch(r"\d+[hdwy]", value))
    column = "posted" if key in ("after", "before") else key
    if ".." in value:
        lo, hi = value.split("..", 1)
        span = (_period(lo, pos, now)[0] if lo else None, _period(hi, pos, now)[1] if hi else None)
    else:
        match = re.match(r"(>=|<=|>|<)?(.*)", value)
        op, bound = match.group(1), match.group(2)
        start, end = _period(bound, pos, now)
        if key == "after":
            op = op or ">="
        elif key == "before":
            op = op or "<"
        elif op is None and relative:
            op = ">="  # `saved:7d` means "in the last 7 days"
        span = {None: (start, end), ">=": (start, None), ">": (end, None), "<": (None, start), "<=": (None, end)}[op]
    return Pred(column, "range", span, raw, pos)


def _number_pred(key: str, value: str, raw: str, pos: int) -> Pred:
    convert = {"float": _float, "duration": _duration}.get(KEYS[key].type, _int)
    if ".." in value:
        lo, hi = value.split("..", 1)
        return Pred(key, "range", (convert(lo, pos) if lo else None, convert(hi, pos) if hi else None), raw, pos)
    match = re.match(r"(>=|<=|>|<)?(.*)", value)
    op = {None: "eq", ">": "gt", ">=": "ge", "<": "lt", "<=": "le"}[match.group(1)]
    return Pred(key, op, convert(match.group(2), pos), raw, pos)


def _category_ref(value: str, exact: bool, pos: int) -> CategoryRef:
    path = "/".join(part.strip() for part in _unquote(value).split("/") if part.strip())
    if not path:
        raise QueryError("category: needs a name, for example category:AI/RAG", pos)
    return CategoryRef(path, exact, f"{'=' if exact else ''}category:{_quote(path)}", pos)


def _facet_ref(value: str, pos: int) -> FacetRef:
    facet, _, name = _unquote(value).partition("/")
    if not facet.strip() or not name.strip():
        raise QueryError("facet: needs a facet and a value, for example facet:use/try", pos)
    return FacetRef(facet.strip(), name.strip(), f"facet:{_quote(f'{facet.strip()}/{name.strip()}')}", pos)


def parse_sort(value: str, pos: int = 0) -> tuple[str, bool]:
    """`likes`, `likes-asc`, `posted-desc` -> (key, descending)."""
    match = re.fullmatch(r"([a-z]+)(?:-(asc|desc))?", value.lower())
    if not match or match.group(1) not in SORT_KEYS:
        raise QueryError(f'Unknown sort "{value}". Use one of: {", ".join(SORT_KEYS)}', pos)
    return match.group(1), (match.group(2) != "asc" if match.group(2) else DEFAULT_DESC)


def _nearest(word: str, options) -> str | None:
    match = difflib.get_close_matches(word, list(options), n=1, cutoff=0.5)
    return match[0] if match else None


def _quote(value: str) -> str:
    return f'"{value}"' if re.search(r'[\s(),]', value) or not value else value


# --- Parser -----------------------------------------------------------------
class _In:
    def __init__(self, fields: tuple[str, ...]):
        self.fields = fields


def _scope(node, fields: tuple[str, ...]):
    """Apply an `in:` field list to every text atom of a group that has none."""
    if isinstance(node, Text):
        # printed back as its own group so the scope survives a round trip
        return node if node.fields else Text(node.kind, node.value, fields, f"(in:{','.join(fields)} {node.raw})", node.pos)
    if isinstance(node, (And, Or)):
        return type(node)(tuple(_scope(c, fields) for c in node.children))
    if isinstance(node, Not):
        return Not(_scope(node.child, fields))
    return node


def _flat(kind, children: list) -> list:
    """(a b) c is the same tree as a b c."""
    return [g for c in children for g in (c.children if isinstance(c, kind) else (c,))]


class _Parser:
    def __init__(self, q: str, now: datetime):
        self.tokens, self.i, self.now, self.query = tokenize(q), 0, now, Query()

    def peek(self) -> Token | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def chip(self, token: Token, kind: str, negated: bool = False, **extra) -> None:
        self.query.chips.append({"start": token.start - (1 if negated else 0), "end": token.end,
                                 "text": ("-" if negated else "") + token.text, "kind": kind, "negated": negated, **extra})

    def parse_or(self):
        children = [self.parse_and()]
        while (token := self.peek()) and token.kind == "or":
            self.chip(token, "operator")
            self.i += 1
            after = self.peek()
            if children[-1] is None or after is None or after.kind in ("or", "rparen"):
                raise QueryError("OR needs a term on both sides", token.start)
            children.append(self.parse_and())
        children = _flat(Or, [c for c in children if c is not None])
        return children[0] if len(children) == 1 else Or(tuple(children)) if children else None

    def parse_and(self):
        children, fields = [], None
        while (token := self.peek()) and token.kind not in ("or", "rparen"):
            if token.kind == "and":
                self.chip(token, "operator")
                self.i += 1
                continue
            node = self.parse_unary()
            if isinstance(node, _In):
                fields = node.fields
            elif node is not None:
                children.append(node)
        if fields:
            children = [_scope(c, fields) for c in children]
        children = _flat(And, children)
        return children[0] if len(children) == 1 else And(tuple(children)) if children else None

    def parse_unary(self):
        token = self.peek()
        negated = token.kind in ("minus", "not")
        if negated:
            self.i += 1
            if token.kind == "not":
                self.chip(token, "operator")
            after = self.peek()
            if after is None or after.kind in ("or", "and", "rparen"):
                raise QueryError(f"{token.text} needs a term after it", token.start)
        node = self.parse_atom(negated and token.kind == "minus")
        if negated and node is not None:
            if isinstance(node, _In):
                raise QueryError("in: cannot be negated", token.start)
            return Not(node)
        return node

    def parse_atom(self, minus: bool):
        token = self.peek()
        self.i += 1
        if token.kind == "lparen":
            node = self.parse_or()
            closing = self.peek()
            if closing is None or closing.kind != "rparen":
                raise QueryError("Missing closing )", token.start)
            self.i += 1
            return node
        if token.kind == "rparen":
            raise QueryError("Unexpected )", token.start)
        return self.term(token, minus)

    def term(self, token: Token, minus: bool):
        text, pos = token.text, token.start
        if text.startswith("@") and len(text) > 1:
            self.chip(token, "set", minus, value=text[1:])
            return SetRef(text[1:], text, pos)
        if text.startswith("~") and len(text) > 1:
            self.chip(token, "text", minus, value=text[1:])
            return Text("fuzzy", text[1:], (), text, pos)
        if len(text) > 2 and text[0] == "/" and text[-1] == "/" and _regex_end(text, 0):
            try:
                re.compile(text[1:-1])
            except re.error as exc:
                raise QueryError(f"Invalid regular expression: {exc}", pos) from None
            self.chip(token, "text", minus, value=text[1:-1])
            return Text("regex", text[1:-1], (), text, pos)
        if text.startswith('"'):
            return self.words(token, text, (), minus)
        if text.lower() in ("union", "intersect", "except"):
            raise QueryError(
                f'"{text}" is a pipeline stage, not a filter operator. Use `| {text.lower()} @set` after `where`, '
                f'or quote "{text}" to search for the word literally.',
                pos,
            )
        match = re.fullmatch(r"(=?)([A-Za-z][A-Za-z-]*):(.*)", text, re.S)
        if match and (not match.group(1) or match.group(2).lower() == "category"):
            return self.qualifier(token, match.group(2).lower(), match.group(3), minus, exact=bool(match.group(1)))
        return self.words(token, text, (), minus)

    def words(self, token: Token, text: str, fields: tuple[str, ...], minus: bool, key: str = ""):
        """A bare word, "phrase" or prefix*."""
        prefix = f"{key}:" if key else ""
        if text.startswith('"'):
            value = _unquote(text).strip()
            kind = "phrase" if " " in value else "word"
            raw = prefix + f'"{value}"'
        elif text.endswith("*") and len(text) > 1:
            value, kind, raw = text[:-1], "prefix", prefix + text
        else:
            value, kind, raw = text, "word", prefix + text
        if not key:
            self.chip(token, "text", minus, value=value)
        return Text(kind, value, fields, raw, token.start) if value else None

    def qualifier(self, token: Token, key: str, value: str, minus: bool, exact: bool = False):
        pos = token.start
        if key not in KEYS:
            if key in NOT_YET:
                raise QueryError(f"{key}: is not available yet (Kosha does not hold that data)", pos)
            near = _nearest(key, KEYS)
            hint = f' Did you mean "{near}:"?' if near else ""
            raise QueryError(f'Unknown key "{key}:".{hint} To search for the text itself, put it in quotes.', pos)
        spec = KEYS[key]
        if not value:
            raise QueryError(f"{key}: needs a value, for example {spec.example}", token.end)
        value_pos = pos + len(key) + 1 + exact
        self.chip(token, "qualifier", minus, key="=category" if exact else key, value=value)

        if key == "sort":
            self.query.sort = parse_sort(value, value_pos)
            return None
        if key == "similar":
            if not re.fullmatch(r"\d+|@[\w.-]+", value):
                raise QueryError("similar: takes an item id or an @set", value_pos)
            self.query.similar = value
            return None
        parts = _split_commas(value)
        if key in ("include", "in"):
            chosen = tuple(_unquote(p).lower() for p in parts)
            for name in chosen:
                if name not in spec.values:
                    raise QueryError(f'Unknown value "{name}" for {key}:. Use one of: {", ".join(spec.values)}', value_pos)
            if key == "in":
                return _In(chosen)
            self.query.include |= set(chosen)
            return None

        if spec.type == "category":
            nodes = [_category_ref(part, exact, value_pos) for part in parts]
        elif spec.type == "facet":
            nodes = [_facet_ref(part, value_pos) for part in parts]
        else:
            nodes = [self.value(key, spec, part, value_pos, token) for part in parts]
        return nodes[0] if len(nodes) == 1 else Or(tuple(nodes))

    def value(self, key: str, spec: Key, part: str, pos: int, token: Token):
        plain = _unquote(part)
        raw = f"{key}:{part}"
        if spec.type == "field":
            return self.words(token, part, (key,), False, key)
        if spec.type == "date":
            return _date_pred(key, plain, raw, pos, self.now)
        if key in ("id", "recent", "thread"):
            return Pred(key, "eq", _int(plain, pos), raw, pos)
        if spec.type in ("int", "float", "duration"):
            return _number_pred(key, plain, raw, pos)
        if spec.type == "enum":
            plain = plain.lower()
            if plain not in spec.values:
                near = _nearest(plain, spec.values)
                hint = f' Did you mean "{near}"?' if near else f' Use one of: {", ".join(spec.values)}'
                raise QueryError(f'Unknown value "{plain}" for {key}:.{hint}', pos)
        return Pred("domain" if key == "site" else key, "eq", plain, raw, pos)


def _texts(node, positive: bool = True):
    """Every text atom with whether it is reached through an even number of NOTs."""
    if isinstance(node, Text):
        yield node, positive
    elif isinstance(node, (And, Or)):
        for child in node.children:
            yield from _texts(child, positive)
    elif isinstance(node, Not):
        yield from _texts(node.child, not positive)


def parse(q: str, now: datetime | None = None) -> Query:
    parser = _Parser(q or "", now or datetime.now(UTC))
    tree = parser.parse_or()
    leftover = parser.peek()
    if leftover is not None:  # only a stray ")" can stop the top-level loop
        raise QueryError("Unexpected )", leftover.start)
    query = parser.query
    query.filter = tree
    rankable = lambda n: isinstance(n, Text) and n.kind in ("word", "phrase")  # noqa: E731
    top = tree.children if isinstance(tree, And) else (tree,)
    query.rank_atoms = tuple(n for n in top if rankable(n))
    query.rank_terms = tuple(f'"{t.value}"' if t.kind == "phrase" else t.value
                             for t, positive in _texts(tree) if positive and rankable(t))
    query.rank_text = " ".join(query.rank_terms)
    return query


def to_string(query: Query) -> str:
    """The canonical text of a query; `parse(to_string(q))` gives the same tree.
    Saved views and recent searches store this."""
    def show(node, nested: bool = False) -> str:
        if isinstance(node, And):
            return " ".join(show(c, True) for c in node.children)
        if isinstance(node, Or):
            text = " OR ".join(show(c, True) for c in node.children)
            return f"({text})" if nested else text
        if isinstance(node, Not):
            inner = show(node.child, True)
            return "-" + (f"({inner})" if isinstance(node.child, And) else inner)
        return node.raw

    parts = [show(query.filter)] if query.filter is not None else []
    parts += [f"include:{name}" for name in sorted(query.include)]
    if query.similar:
        parts.append(f"similar:{query.similar}")
    if query.sort:
        parts.append(f"sort:{query.sort[0]}" + ("" if query.sort[1] == DEFAULT_DESC else "-asc"))
    return " ".join(parts)


# --- Compiler ---------------------------------------------------------------
def ts_config(config: str):
    return literal_column(f"'{config}'")


def text_condition(node: Text, stop_words_pass: bool = True) -> ColumnElement[bool]:
    """One text atom as a condition on the search columns. A term made only
    of stop words has nothing to match and lets every row pass; with
    `stop_words_pass` off it matches by the word index alone (what the keyword
    ranker counts with, so the count stays an index lookup)."""
    if node.kind == "fuzzy":  # pg_trgm word similarity, default threshold 0.6
        return literal(node.value).op("<%")(Item.search_text)
    if node.kind == "regex":
        return Item.search_text.op("~*")(node.value)
    if node.fields:
        labels: dict[str, set[str]] = {}
        for name in node.fields:
            column, label = FIELDS[name]
            labels.setdefault(column, set()).add(label)
        vectors = [func.ts_filter(getattr(Item, column), literal_column("'{%s}'::\"char\"[]" % ",".join(sorted(ls))))
                   for column, ls in labels.items()]
    else:
        vectors = [Item.tsv, Item.tsv_extra]
    if node.kind == "prefix":
        make, arg = func.to_tsquery, "'" + node.value.replace("'", "''").replace("\\", "") + "':*"
    else:
        make, arg = (func.phraseto_tsquery if node.kind == "phrase" else func.plainto_tsquery), node.value
    matches = [vector.op("@@")(make(ts_config(config), arg)) for config in TS_CONFIGS for vector in vectors]
    if not stop_words_pass:
        return or_(*matches)
    # A term made only of stop words ("the") has nothing to match; let it pass.
    return or_(func.numnode(make(ts_config("english"), arg)) == 0, *matches)


def _compare(column, op: str, value) -> ColumnElement[bool]:
    if op == "range":
        lo, hi = value
        return and_(column >= lo if lo is not None else true(), column <= hi if hi is not None else true())
    return {"eq": column == value, "gt": column > value, "ge": column >= value,
            "lt": column < value, "le": column <= value}[op]


def _relation(kind: str, *where) -> ColumnElement[bool]:
    return exists().where(ItemRelation.from_item_id == Item.id, ItemRelation.relation == kind, *where)


SAVED_TIME = func.coalesce(Item.saved_at, Item.saved_at_est)
BODY_LEN = func.char_length(func.coalesce(Item.body, ""))


PLAIN_COLUMNS = {"likes": Item.likes, "reposts": Item.reposts, "replies": Item.replies, "views": Item.views,
                 "duration": Item.duration_s, "len": BODY_LEN}
DATE_COLUMNS = {"posted": Item.posted_at, "saved": SAVED_TIME, "captured": Item.captured_at}


class _Compiler:
    def __init__(self, session: Session, user_id: int, skip: tuple = (), run_id: int | None = None, set_prefix: str = "",
                 moved: Ids[int] | None = None):
        self.session, self.user_id, self.skip = session, user_id, {id(n) for n in skip}
        self.set_prefix = set_prefix  # a caller that saves its sets under a prefix (Ask) reads `@name` there first
        self._run_id = run_id  # the run `category:`, `facet:`, `state:` and the like read; None: the active one
        self.moved = moved  # what `is:moved` means: only a trial compared with another run has it
        self._categories: list[tuple[Category, str]] | None = None

    @property
    def run_id(self) -> int:
        if self._run_id is None:
            self._run_id = self.session.scalar(select(UserActiveRun.active_run_id).where(UserActiveRun.user_id == self.user_id)) or 0
        return self._run_id

    def node(self, n) -> ColumnElement[bool]:
        if isinstance(n, And):
            return self.group(n.children)
        if isinstance(n, Or):
            return or_(*(self.node(c) for c in n.children))
        if isinstance(n, Not):
            return not_(self.node(n.child))
        if isinstance(n, Text):
            return text_condition(n)
        if isinstance(n, CategoryRef):
            return self.category(n, [])
        if isinstance(n, FacetRef):
            return self.facet([n], [])
        if isinstance(n, SetRef):
            return self.result_set(n)
        if n.key in FILING_KEYS:
            return self.filed([n])
        return self.pred(n)

    def group(self, children) -> ColumnElement[bool]:
        """AND. `origin:` and `conf:` describe one filing, so inside a group they
        apply to the same row as any `category:` or `facet:` beside them. Values
        of one facet widen each other; two facets both have to hold."""
        children = [c for c in children if id(c) not in self.skip]
        mods = [c for c in children if isinstance(c, Pred) and c.key in FILING_KEYS]
        categories = [c for c in children if isinstance(c, CategoryRef)]
        facets: dict[str, list[FacetRef]] = {}
        for c in children:
            if isinstance(c, FacetRef):
                facets.setdefault(c.facet.casefold(), []).append(c)
        conds = [self.node(c) for c in children if not isinstance(c, (CategoryRef, FacetRef)) and c not in mods]
        conds += [self.category(c, mods) for c in categories]
        # `conf:` beside a category is about the category; a facet takes the modifiers only when it stands alone.
        conds += [self.facet(refs, [] if categories else mods) for refs in facets.values()]
        if mods and not categories and not facets:
            conds.append(self.filed(mods))
        return and_(true(), *conds)

    @staticmethod
    def _mods(model, mods: list[Pred]) -> list[ColumnElement[bool]]:
        return [_compare(model.confidence, p.op, p.value) if p.key == "conf" else model.source == p.value for p in mods]

    def _held(self, model, *where) -> ColumnElement[bool]:
        return exists().where(model.item_id == Item.id, model.run_id == self.run_id, *where)

    def filed(self, mods: list[Pred]) -> ColumnElement[bool]:
        """`origin:` and `conf:` on their own: any category; `origin:` also any facet value."""
        category = self._held(ItemCategory, *self._mods(ItemCategory, mods))
        return category if any(p.key == "conf" for p in mods) else or_(category, self._held(ItemFacet, *self._mods(ItemFacet, mods)))

    def category(self, ref: CategoryRef, mods: list[Pred]) -> ColumnElement[bool]:
        found = self.resolve_category(ref)
        inside = Category.id == found.id if ref.exact else Category.path.op("<@")(cast(str(found.path), Ltree()))
        return self._held(ItemCategory, ItemCategory.category_id == Category.id, inside, *self._mods(ItemCategory, mods))

    def facet(self, refs: list[FacetRef], mods: list[Pred]) -> ColumnElement[bool]:
        ids = [self.resolve_value(r) for r in refs]
        return self._held(ItemFacet, ItemFacet.facet_value_id.in_(ids), *self._mods(ItemFacet, mods))

    def resolve_value(self, ref: FacetRef) -> int:
        """A value by the slugs or names of its facet and itself."""
        rows = self.session.execute(select(FacetValue.id, Facet.slug, Facet.name, FacetValue.slug, FacetValue.name).join(
            Facet, Facet.id == FacetValue.facet_id).where(FacetValue.user_id == self.user_id, FacetValue.run_id == self.run_id)).all()
        facet, value = ref.facet.casefold(), ref.value.casefold()
        same = [r for r in rows if facet in (r[1], r[2].casefold())]
        if not same:
            raise QueryError(f'No facet named "{ref.facet}"', ref.pos)
        found = [r[0] for r in same if value in (r[3], r[4].casefold())]
        if not found:
            raise QueryError(f'"{ref.value}" is not a value of {same[0][2]}. Use one of: {", ".join(r[3] for r in same)}', ref.pos)
        return found[0]

    def resolve_category(self, ref: CategoryRef) -> Category:
        """A full path from the root, or any unique tail of one (`category:rag`)."""
        if self._categories is None:
            rows = {c.id: c for c in self.session.scalars(
                select(Category).where(Category.user_id == self.user_id, Category.run_id == self.run_id))}
            self._categories = [(c, "/".join(rows[int(i)].name for i in str(c.path).split("."))) for c in rows.values()]
        wanted = ref.path.casefold()
        found = [(c, path) for c, path in self._categories if path.casefold() == wanted or path.casefold().endswith("/" + wanted)]
        exact = [f for f in found if f[1].casefold() == wanted]
        if len(exact) == 1 or len(found) == 1:
            return (exact or found)[0][0]
        if not found:
            raise QueryError(f'No category named "{ref.path}"', ref.pos)
        raise QueryError(f'"{ref.path}" matches several categories: ' + ", ".join(path for _, path in found[:8]), ref.pos)

    def result_set(self, ref: SetRef) -> ColumnElement[bool]:
        ids = None
        for wanted in dict.fromkeys((self.set_prefix + ref.name, ref.name)):  # the same order as the pipeline's `@name` source
            if ids is None:
                ids = self.session.scalar(select(ResultSet.item_ids).where(
                    ResultSet.user_id == self.user_id, ResultSet.name == wanted,
                    or_(ResultSet.expires_at.is_(None), ResultSet.expires_at > func.now())))
        if ids is None:
            raise QueryError(f"No result set named @{ref.name}. For an author, use from:@{ref.name}", ref.pos)
        return Item.id.in_(ids)

    def pred(self, p: Pred) -> ColumnElement[bool]:  # noqa: C901 (one branch per qualifier)
        key, v = p.key, p.value
        if key in PLAIN_COLUMNS:
            return _compare(PLAIN_COLUMNS[key], p.op, v)
        if key == "state":
            return state_condition(v, self.run_id)
        if key in DATE_COLUMNS:
            lo, hi = v
            column = DATE_COLUMNS[key]
            return and_(column >= lo if lo is not None else true(), column < hi if hi is not None else true())
        if key == "from":
            by_handle = func.lower(Item.author_handle).in_(self.authors(v))
            if v.startswith("@"):
                return by_handle
            # An author the source gave no handle for can only be found by the exact name.
            return or_(by_handle, and_(Item.author_handle.is_(None), func.lower(Item.author_name) == v.lower()))
        if key in ("quotes", "replies-to"):
            kind = "quotes" if key == "quotes" else "replies_to"
            if v.isdigit():
                return _relation(kind, or_(ItemRelation.to_item_id == int(v), ItemRelation.to_source_id == v))
            # Only targets Kosha holds have an author to compare with.
            target = aliased(Item)
            return _relation(kind, ItemRelation.to_item_id == target.id,
                             func.lower(target.author_handle) == v.lstrip("@").lower())
        if key == "thread":
            same = aliased(Item)
            mine = select(same.id).where(same.id == v, same.user_id == self.user_id).scalar_subquery()  # the user's own item only
            root = func.coalesce(
                select(ItemRelation.to_source_id).where(
                    ItemRelation.from_item_id == mine, ItemRelation.relation == "thread_member").limit(1).scalar_subquery(),
                select(same.source_id).where(same.id == v, same.user_id == self.user_id).scalar_subquery())
            return or_(Item.source_id == root, _relation("thread_member", ItemRelation.to_source_id == root))
        if key == "folder":
            return exists().where(ItemCollection.item_id == Item.id, ItemCollection.collection_id == Collection.id,
                                  Collection.user_id == self.user_id, func.lower(Collection.name) == v.lower())
        if key == "list":
            return exists().where(ListItem.item_id == Item.id, ListItem.list_id == List.id,
                                  List.user_id == self.user_id, func.lower(List.name) == v.lower())
        if key == "id":
            return Item.id == v
        if key == "source":
            return Item.source == v.lower()
        if key == "lang":
            return Item.lang == v.lower()
        if key == "type":
            return Item.content_types.contains([v])
        if key == "domain":
            domain = v.lower().removeprefix("www.")
            return exists().where(ItemLink.item_id == Item.id,
                                  or_(ItemLink.domain.in_((domain, *DOMAIN_ALIASES.get(domain, ()))),
                                      ItemLink.domain.endswith("." + domain, autoescape=True)))
        if key == "link":
            return exists().where(ItemLink.item_id == Item.id,
                                  or_(ItemLink.url.icontains(v, autoescape=True), ItemLink.title.icontains(v, autoescape=True)))
        if key == "recent":
            newest = select(Item.id).where(Item.user_id == self.user_id, Item.is_saved, Item.archived_at.is_(None))
            return Item.id.in_(newest.order_by(*STABLE_ORDER).limit(v))
        if key == "has":
            return self.has(v)
        if key == "is" and v == "moved":
            if self.moved is None:
                raise QueryError("is:moved compares a trial run with another one, on the Proposed page", p.pos)
            return Item.id.in_(self.moved)
        if key == "is":
            return self.state(v)
        raise QueryError(f"{key}: cannot be used here", p.pos)

    def authors(self, value: str) -> list[str]:
        """The lower-case handles `from:value` means. `@handle` is exact.
        Without the @: the author with that handle; if there is none, the
        authors whose handle or name contains it (most saved first); if still
        none, the closest by spelling. An unknown author matches nothing."""
        v = value.lstrip("@").lower()
        handle, name = func.lower(Item.author_handle), func.lower(func.coalesce(Item.author_name, ""))
        held = (select(handle).where(Item.user_id == self.user_id, Item.author_handle.is_not(None))
                .group_by(handle).order_by(func.count().desc()).limit(FROM_MAX_AUTHORS))
        if value.startswith("@") or self.session.scalar(held.where(handle == v)):
            return [v]
        for match in (or_(handle.contains(v, autoescape=True), name.contains(v, autoescape=True)),
                      or_(func.similarity(handle, v) >= FROM_SIMILARITY, func.word_similarity(v, name) >= FROM_SIMILARITY)):
            found = list(self.session.scalars(held.where(match)))
            if found:
                return found
        return [v]

    def has(self, v: str) -> ColumnElement[bool]:
        media = lambda *where: exists().where(ItemMedia.item_id == Item.id, *where)  # noqa: E731
        if v in ("image", "video", "audio", "article", "document"):
            return Item.content_types.contains([v])
        return {
            "link": lambda: exists().where(ItemLink.item_id == Item.id),
            "quote": lambda: _relation("quotes"),
            "note": lambda: func.coalesce(Item.note, "") != "",
            "summary": lambda: func.coalesce(Item.summary, "") != "",
            "transcript": lambda: media(ItemMedia.extract_kind == "transcript", ItemMedia.extract_text.is_not(None)),
            "image-text": lambda: media(or_(ItemMedia.alt_text.is_not(None), and_(
                ItemMedia.extract_text.is_not(None), ItemMedia.extract_kind.is_distinct_from("transcript")))),
            "media": media,
            "translation": lambda: Item.body_en.is_not(None),
            "code": lambda: or_(exists().where(ItemLink.item_id == Item.id, ItemLink.domain.in_(CODE_DOMAINS)),
                                Item.search_text.op("~")(CODE_TEXT_REGEX)),
        }[v]()

    def state(self, v: str) -> ColumnElement[bool]:
        other = aliased(ItemRelation)
        return {
            "starred": lambda: Item.starred,
            "read": lambda: Item.read_at.is_not(None),
            "unread": lambda: Item.read_at.is_(None),
            "archived": lambda: Item.archived_at.is_not(None),
            # a member of a thread, or the root other held posts point at
            "thread": lambda: or_(_relation("thread_member"), exists().where(
                other.relation == "thread_member", other.to_source_id == Item.source_id)),
            "reply": lambda: _relation("replies_to"),
            "long": lambda: BODY_LEN > LONG_BODY_CHARS,
            "thin": lambda: and_(
                func.char_length(func.coalesce(Item.title, "") + func.coalesce(Item.body, "")) < THIN_TEXT_CHARS,
                ~exists().where(ItemMedia.item_id == Item.id, ItemMedia.extract_text.is_not(None))),
        }[v]()


def _mentions_archived(node) -> bool:
    if isinstance(node, Pred):
        return node.key == "is" and node.value == "archived"
    if isinstance(node, (And, Or)):
        return any(_mentions_archived(c) for c in node.children)
    return isinstance(node, Not) and _mentions_archived(node.child)


def compile_filter(session: Session, user_id: int, query: Query, lift_rank_atoms: bool = False,
                   run_id: int | None = None, set_prefix: str = "", moved: Ids[int] | None = None) -> list[ColumnElement[bool]]:
    """The query as SQL conditions on `Item`, scoped to the user. By default a
    query sees saved, non-archived items. With `lift_rank_atoms` the top-level
    bare words are left out, for the ranked modes where they rank, not filter."""
    where: list[ColumnElement[bool]] = [Item.user_id == user_id]
    if "context" not in query.include:
        where.append(Item.is_saved)
    if "archived" not in query.include and not _mentions_archived(query.filter):
        where.append(Item.archived_at.is_(None))
    if query.filter is not None:
        # A term scoped to a field (`title:x`, `in:note x`) stays a filter: the semantic ranker cannot honour the field.
        lifted = tuple(a for a in query.rank_atoms if not a.fields) if lift_rank_atoms else ()
        compiler = _Compiler(session, user_id, lifted, run_id, set_prefix, moved)
        root = query.filter if isinstance(query.filter, And) else And((query.filter,))
        where.append(compiler.node(root))
    return where


def list_order(query: Query, user_id: int) -> list | None:
    """ORDER BY for a query that is one `list:` qualifier and nothing else: the
    list's own order (as `GET /api/lists/{id}` gives it). None for any other query."""
    p = query.filter
    if not isinstance(p, Pred) or p.key != "list" or query.sort or query.similar:
        return None
    member = lambda column: (select(column).join(List, List.id == ListItem.list_id).where(  # noqa: E731
        ListItem.item_id == Item.id, List.user_id == user_id, func.lower(List.name) == p.value.lower())
        .correlate(Item).limit(1).scalar_subquery())
    return [member(ListItem.position).asc().nulls_last(), member(ListItem.added_at), Item.id]


def order_by(sort: tuple[str, bool], run_id: int | None = None) -> list:
    """ORDER BY for a plain (unranked) sort. `saved` is the list's own stable
    order; `conf` reads the filing of `run_id` (None: the active run)."""
    key, descending = sort
    if key == "saved":
        return list(STABLE_ORDER if descending else STABLE_ORDER_ASC)
    run = run_id if run_id is not None else (
        select(UserActiveRun.active_run_id).where(UserActiveRun.user_id == Item.user_id).correlate(Item).scalar_subquery())
    conf = (select(func.max(ItemCategory.confidence)).where(ItemCategory.item_id == Item.id, ItemCategory.run_id == run)
            .correlate(Item).scalar_subquery())
    column = {"posted": Item.posted_at, "captured": Item.captured_at, "likes": Item.likes, "views": Item.views,
              "reposts": Item.reposts, "replies": Item.replies, "duration": Item.duration_s, "len": BODY_LEN,
              "conf": conf}[key]
    return [(column.desc() if descending else column.asc()).nulls_last(), Item.seq.desc()]
