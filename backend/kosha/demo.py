"""Demo mode (KOSHA_DEMO=true): a separate public instance with one published
account, where visitors can do everything that is free and reversible.

Two halves:
- What a demo refuses, enforced in one place: `DemoGuard` (an allow-list of
  the requests that change something, a short list of refused reads, a write
  limit per client address) and `check_stages` (the paid pipeline stages).
- The seed bundle the demo's database is built from and reset to every night:
  `export_bundle`, `load_bundle`, `reset` (the `kosha demo-*` commands; docs/DEMO.md).
"""
import json
import re
import shutil
import time
from collections import Counter, defaultdict, deque
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import HTTPException, status
from sqlalchemy import func, insert, select, text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from kosha import demo_samples, storage
from kosha import taxonomy_service as taxonomy
from kosha.config import API_PREFIX, DEMO_MEDIA_SUBDIR, DEMO_WRITES_PER_MINUTE, MCP_PATH, get_settings
from kosha.items_query import STABLE_ORDER
from kosha.models import (
    Base,
    Category,
    DemoQueryVector,
    Facet,
    FacetValue,
    IntentQuestion,
    Item,
    ItemCategory,
    ItemEmbedding,
    ItemEvalState,
    ItemFacet,
    ItemLink,
    ItemMedia,
    ItemRelation,
    OrganizationRun,
    User,
    UserActiveRun,
    categories_id_seq,
)
from kosha.pipeline.parser import Stage
from kosha.serialize import ROLE_ORDER

REFUSAL = {"message": "Not available in the demo", "code": "demo"}

# --- What a demo allows ------------------------------------------------------
# Every request that is not GET/HEAD/OPTIONS is refused unless it is listed
# here, so a route added later is closed in the demo until someone opens it.
# Not listed, and so refused: setup, sign-up, password change and reset, API
# tokens, captures, imports, adding items, media-text start, Ask, the Jev
# check, permanent delete, removals, sync, and everything under /admin.
_A = re.escape(API_PREFIX)
ALLOWED_WRITES = [(methods.split("|"), re.compile(_A + pattern)) for methods, pattern in (
    ("POST", r"/auth/(login|logout)"),
    ("PATCH", r"/items/\d+"),  # star, read, archive, note
    ("POST", r"/items/bulk"),
    ("POST", r"/undo/\d+"),
    ("POST", r"/items/filing"),
    ("POST", r"/items/\d+/decisions"),
    ("DELETE", r"/items/\d+/decisions/\d+"),
    ("POST|PATCH|DELETE", r"/taxonomy/(categories|facets)(/\d+(/(move|merge|values(/\d+)?))?)?"),
    ("POST", r"/intent/questions/\d+/(answer|skip|reopen)"),
    ("POST", r"/runs/(\d+/(promote|review)|rollback)"),  # both runs come back with the nightly reset
    ("POST|PATCH|PUT|DELETE", r"/lists(/\d+(/(items|order))?)?"),
    ("POST|PATCH|DELETE", r"/saved-views(/\d+)?"),
    ("POST", r"/search/parse"),
    ("PATCH", r"/settings"),
    ("PUT", r"/keybindings"),
    ("POST", r"/query"),  # minus the stages in BLOCKED_STAGES
    ("PATCH", r"/onboarding"),
    ("POST", r"/onboarding/complete"),
    ("POST", r"/media-text/estimate"),  # reads only
)]
# Refused whatever the method.
REFUSED_PATHS = re.compile(rf"({_A}/admin|{_A}/removals|{re.escape(MCP_PATH)})(/.*)?")
# Pipeline stages that call a paid service (Jev, the Voyage reranker, a chat model), reach out to
# other sites (`enrich fetch`) or keep a processor busy (the map of `groups ... viz`).
BLOCKED_STAGES = ("jev", "score_labels", "rerank", "enrich")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def refused(method: str, path: str, bearer: bool = False, query: str = "") -> bool:
    """Whether the demo refuses this request."""
    if bearer or REFUSED_PATHS.fullmatch(path):  # no API tokens in a demo, so no bearer auth and no MCP
        return True
    if method in SAFE_METHODS:
        # `rerank=voyage|jev` on a search is a paid second stage.
        return path == f"{API_PREFIX}/items" and parse_qs(query).get("rerank", ["none"])[-1] != "none"
    return not any(method in methods and pattern.fullmatch(path) for methods, pattern in ALLOWED_WRITES)


def _blocked(stage: Stage) -> bool:
    return stage.name in BLOCKED_STAGES or (stage.name == "groups" and stage.arg.lower().split()[-1:] == ["viz"])


def check_stages(stages: list[Stage]) -> None:
    """Called by `run_query` for every pipeline, whoever sent it."""
    if get_settings().kosha_demo and any(map(_blocked, stages)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, REFUSAL)


_writes: dict[str, deque] = defaultdict(deque)  # client address -> times of its recent changing requests


class DemoGuard:
    """ASGI middleware, a no-op unless KOSHA_DEMO is on. Refusals are
    403 `{detail: {message, code: "demo"}}`."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not get_settings().kosha_demo:
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        bearer = headers.get(b"authorization", b"").lower().startswith(b"bearer ")
        if refused(scope["method"], scope["path"], bearer, scope.get("query_string", b"").decode("latin-1")):
            return await JSONResponse({"detail": REFUSAL}, status.HTTP_403_FORBIDDEN)(scope, receive, send)
        if scope["method"] not in SAFE_METHODS:
            # ponytail: in memory and per process, like the login limiter; add `limit_req` in nginx too (docs/DEMO.md).
            recent, now = _writes[(scope.get("client") or ("unknown",))[0]], time.monotonic()
            while recent and now - recent[0] > 60:
                recent.popleft()
            if len(recent) >= DEMO_WRITES_PER_MINUTE:
                return await JSONResponse({"detail": "Too many changes from this address; wait a minute"},
                                          status.HTTP_429_TOO_MANY_REQUESTS)(scope, receive, send)
            recent.append(now)
        await self.app(scope, receive, send)


# --- The seed bundle ---------------------------------------------------------
BUNDLE_FILE = "bundle.json"
SUMMARY_FILE = "SUMMARY.txt"
BUNDLE_MEDIA_DIR = "media"
BUNDLE_VERSION = 2
SUMMARY_TOP_AUTHORS = 60
# What leaves the source library. Deliberately absent from items: note,
# starred, read_at, archived_at and raw (the captured payload); the search
# columns are rebuilt on load. Nothing else of the user is exported: no
# captures, Jev answers, lists, views, settings, spend, facets, rulings, or
# categories outside --categories.
ITEM_COLUMNS = ("id", "seq", "source", "source_id", "is_saved", "saved_order", "saved_at", "saved_at_est", "captured_at",
                "content_types", "url", "title", "body", "author_name", "author_handle", "author_avatar", "posted_at", "lang",
                "likes", "reposts", "replies", "views", "duration_s", "summary", "summary_method", "summary_status",
                "content_hash", "unavailable_reason")
MEDIA_COLUMNS = ("id", "item_id", "source_key", "type", "mime_type", "position", "original_url", "preview_url", "variants",
                 "local_path", "local_preview_path", "bytes", "duration_ms", "width", "height", "alt_text", "extract_text",
                 "extract_kind", "extract_format", "extract_status", "extract_model", "extract_lang")
LINK_COLUMNS = ("item_id", "url", "domain", "title", "description", "image_url", "position")
RELATION_COLUMNS = ("from_item_id", "relation", "to_item_id", "to_source_id", "position", "target_state")
DATETIME_COLUMNS = ("saved_at", "saved_at_est", "captured_at", "posted_at")
CONTEXT_RELATIONS = ("quotes", "replies_to")  # the posts an exported item quotes or answers come along
# Sequences to move past the loaded ids, so rows the demo's visitors add do not collide.
SEQUENCES = (("items_seq", "items", "seq"), ("categories_id_seq", "categories", "id"))
SERIAL_TABLES = ("items", "item_media")
RESET_LOCK_TIMEOUT_S = 30


class BundleError(RuntimeError):
    pass


def floats(vector) -> list[float]:
    """A stored vector as a plain list (pgvector hands back its own type)."""
    return vector.to_list() if hasattr(vector, "to_list") else list(vector)


def _rows(objects, columns) -> list[dict]:
    def plain(value):
        return value.isoformat() if isinstance(value, datetime) else (str(value) if value is not None and not isinstance(
            value, (str, int, float, bool, list, dict)) else value)

    return [{c: plain(getattr(o, c)) for c in columns} for o in objects]


def export_bundle(session: Session, email: str, category_paths: list[str], limit: int, out: Path,
                  queries_file: Path | None = None, sources: list[str] | None = None,
                  exclude_paths: list[str] | None = None, spread: bool = False) -> str:
    """Write a seed bundle from one user's library: the newest `limit` saved
    items filed in or beneath one of `category_paths`, with the posts they
    quote or answer, their media rows and stored files, links, embeddings, and
    only the categories inside those branches (plus the parents that lead to
    them). `sources` keeps only items of those sources; `exclude_paths` leaves
    out every item filed in or beneath one of them, in any role and whoever
    filed it; `spread` takes the items from the named categories in turn
    (newest first within each) instead of the newest overall. Archived items
    and items with no text never leave. The facets, unsorted posts, trial run
    and questions a visitor sees are samples made from the bundle
    (`demo_samples`), not the user's own. Returns the summary, which is also
    written to SUMMARY.txt: read it before publishing."""
    user = session.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))
    if user is None:
        raise BundleError(f"No user {email}")
    run = taxonomy.get_run(session, user.id)
    loaded = taxonomy.load(session, run)

    def named(paths: list[str]) -> list[Category]:
        found = []
        for path in paths:
            category = loaded.find(path)
            if category is None:
                raise BundleError(f'No category at "{path}"')
            found.append(category)
        return found

    # The allowed categories: each named one with everything beneath it, except rejected ones (and what is under
    # them). Proposed ones go too: a library whose categories were never approved one by one would export none.
    roots, barred_roots = named(category_paths), named(exclude_paths or [])
    rows = list(loaded.categories.values())  # parents first
    within = lambda c, tops: any(str(c.path) == str(r.path) or str(c.path).startswith(f"{r.path}.") for r in tops)  # noqa: E731
    # The excluded branches whole, whatever a category's status: a proposed one marks the item too.
    barred = [c.id for c in rows if within(c, barred_roots)]
    allowed = {r.id for r in roots}
    for c in rows:  # a category needs its parent exported
        if c.status != "rejected" and within(c, roots) and c.parent_id in allowed:
            allowed.add(c.id)
    # Parents above the named categories are exported as bare tree nodes, without their own items.
    structure = allowed | {int(i) for r in roots for i in str(r.path).split(".")}

    # What may leave at all, saved item or context: this user's, not archived, with some text, of the wanted
    # sources, and in no excluded category.
    leaves = [Item.user_id == user.id, Item.archived_at.is_(None),
              func.btrim(func.coalesce(Item.title, "") + func.coalesce(Item.body, "")) != "",
              Item.id.not_in(select(ItemCategory.item_id).where(ItemCategory.category_id.in_(barred)))]
    if sources:
        leaves.append(Item.source.in_(sources))

    def newest(category_ids) -> list[Item]:
        filed = select(ItemCategory.item_id).where(ItemCategory.category_id.in_(category_ids))
        return list(session.scalars(select(Item).where(*leaves, Item.is_saved, Item.id.in_(filed)).order_by(*STABLE_ORDER).limit(limit)))

    if spread:
        # One item from each named category in turn, so a busy one does not fill the bundle alone.
        queues = [newest([i for i in allowed if within(loaded.category_by_id[i], [root])]) for root in roots]
        picked: dict[int, Item] = {}
        while len(picked) < limit and any(queues):
            for queue in queues:
                while queue and queue[0].id in picked:
                    queue.pop(0)
                if queue and len(picked) < limit:
                    item = queue.pop(0)
                    picked[item.id] = item
        items = list(picked.values())
    else:
        items = newest(allowed)
    ids = [i.id for i in items]
    # Only the posts an exported item quotes or answers come along.
    context = list(session.scalars(select(Item).where(
        *leaves, ~Item.is_saved, Item.id.in_(select(ItemRelation.to_item_id).where(
            ItemRelation.from_item_id.in_(ids), ItemRelation.relation.in_(CONTEXT_RELATIONS))))))
    every = ids + [i.id for i in context]
    held = set(every)

    relations = _rows(session.scalars(select(ItemRelation).where(ItemRelation.from_item_id.in_(every))), RELATION_COLUMNS)
    for row in relations:  # a target that stays behind is "missing" in the demo
        if row["to_item_id"] not in held:
            row["to_item_id"], row["target_state"] = None, ("unavailable" if row["target_state"] == "unavailable" else "missing")
    media = list(session.scalars(select(ItemMedia).where(ItemMedia.item_id.in_(every)).order_by(ItemMedia.id)))
    filed = sorted(session.scalars(select(ItemCategory).where(ItemCategory.item_id.in_(ids), ItemCategory.category_id.in_(allowed))),
                   key=lambda f: (f.item_id, ROLE_ORDER[f.role], f.category_id))
    # Whoever filed it, in the demo it was not the visitor: a hand-filed item travels as an imported one.
    # The first of an item's exported categories is its main one, whatever stayed behind.
    main: set[int] = set()
    organization = {"runs": [{
        "active": True, "name": run.name, "strategy": run.strategy, "max_categories": run.max_categories,
        "categories": [{"stable_id": str(c.stable_id), "parent": str(loaded.category_by_id[c.parent_id].stable_id) if c.parent_id else None,
                        **{k: getattr(c, k) for k in ("name", "description", "scorable", "color", "sort", "status", "origin")}}
                       for c in rows if c.id in structure],
        "filed": [{"item_id": f.item_id, "category": str(loaded.category_by_id[f.category_id].stable_id), "confidence": f.confidence,
                   "role": f.role if f.item_id in main else (main.add(f.item_id) or "primary"),
                   "source": "import" if f.source == "human" else f.source} for f in filed]}]}
    embeddings = [{"item_id": e.item_id, "model": e.model, "content_hash": e.content_hash, "vector": floats(e.vector)}
                  for e in session.scalars(select(ItemEmbedding).where(ItemEmbedding.item_id.in_(every)))]

    # Stored media files, copied out of the media storage under their own keys.
    out.mkdir(parents=True, exist_ok=True)
    store, copied, copied_bytes = storage.get_storage(session), 0, 0
    for m in media:
        for key in filter(None, (m.local_path, m.local_preview_path)):
            target = out / BUNDLE_MEDIA_DIR / key
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                store.download(key, target)
            except storage.ERRORS:  # the row names a file the storage no longer has
                continue
            copied, copied_bytes = copied + 1, copied_bytes + target.stat().st_size

    # Vectors of the suggested searches (one line each), so the demo can rank by meaning without calling Voyage.
    vectors = []
    queries = [line.strip() for line in queries_file.read_text().splitlines() if line.strip()] if queries_file else []
    if queries:
        from kosha.search.embeddings import QUERY_MODEL, embed_texts, record_spend

        embedded, tokens = embed_texts(queries, QUERY_MODEL, "query")
        record_spend(session, user.id, QUERY_MODEL, "embed_demo_queries", tokens, queries=len(queries))
        session.commit()
        vectors = [{"query": q.lower(), "model": QUERY_MODEL, "vector": v} for q, v in {q.lower(): v for q, v in zip(queries, embedded)}.items()]

    bundle = {
        "version": BUNDLE_VERSION, "items": _rows(items + context, ITEM_COLUMNS), "media": _rows(media, MEDIA_COLUMNS),
        "links": _rows(session.scalars(select(ItemLink).where(ItemLink.item_id.in_(every))), LINK_COLUMNS),
        "relations": relations, "embeddings": embeddings,
        "organization": organization, "query_vectors": vectors, "queries": queries,
    }
    (out / BUNDLE_FILE).write_text(json.dumps(demo_samples.with_samples(bundle), ensure_ascii=False))

    per_category = Counter(loaded.path(str(loaded.category_by_id[f.category_id].stable_id)) for f in filed)
    per_author = Counter(f"@{i.author_handle}" if i.author_handle else (i.author_name or "(none)") for i in items)
    per_type = Counter(t for i in items for t in (i.content_types or ["(none)"]))
    # No account name here: the summary travels with the bundle.
    lines = [f"Demo bundle, categories: {', '.join(category_paths)}",
             *([f"Sources: {', '.join(sources)}"] if sources else []),
             *([f"Excluded categories (any role): {', '.join(exclude_paths)}"] if exclude_paths else []),
             f"items={len(items)} (limit {limit}{', spread across the categories' if spread else ''}) context_items={len(context)} "
             f"media_rows={len(media)} links={len(bundle['links'])} embeddings={len(embeddings)} categories={len(organization['runs'][0]['categories'])} "
             f"query_vectors={len(vectors)}",
             f"Media files: {copied} ({copied_bytes} bytes, {copied_bytes / 1e6:.1f} MB)",
             "Left out: notes, stars, read and archive state, Jev answers, captures, raw payloads, lists, views, settings, facets, other categories.",
             "Made up for the demo: facets, posts left unsorted, the trial run and the questions.",
             "", "Items per category (an item with two counts under both):",
             *(f"  {n:5d}  {path}" for path, n in sorted(per_category.items(), key=lambda kv: (-kv[1], kv[0]))),
             "", "Items per content type (an item may have several):", *(f"  {n:5d}  {name}" for name, n in per_type.most_common()),
             "", f"Items per author (top {SUMMARY_TOP_AUTHORS} of {len(per_author)}):",
             *(f"  {n:5d}  {author}" for author, n in per_author.most_common(SUMMARY_TOP_AUTHORS))]
    summary = "\n".join(lines)
    (out / SUMMARY_FILE).write_text(summary + "\n")
    return summary


def load_bundle(session: Session, path: Path, password_hash: str | None = None) -> dict:
    """Create the demo user (KOSHA_DEMO_EMAIL / _PASSWORD) and load the bundle
    into an empty database. Does not commit: the caller does, so `reset`
    replaces everything in one transaction."""
    from kosha.auth import hash_password
    from kosha.search.index import reindex

    env = get_settings()
    if not env.kosha_demo or not env.kosha_demo_email or not env.kosha_demo_password:
        raise BundleError("Set KOSHA_DEMO=true, KOSHA_DEMO_EMAIL and KOSHA_DEMO_PASSWORD first: this command is for a demo instance only")
    if session.scalar(select(func.count()).select_from(User)):
        raise BundleError("This database already has users. demo-load needs an empty database; demo-reset replaces a demo's data")
    bundle = json.loads((path / BUNDLE_FILE).read_text())
    if bundle.get("version") != BUNDLE_VERSION:
        raise BundleError(f"Bundle version {bundle.get('version')} is not {BUNDLE_VERSION}; export it again"
                          + (", or turn its tags into categories with: kosha demo-convert <bundle> <new folder>" if bundle.get("version") == 1 else ""))
    user = User(email=env.kosha_demo_email.strip().lower(), password_hash=password_hash or hash_password(env.kosha_demo_password),
                name="Demo", role="user", onboarding_completed=True)
    session.add(user)
    session.flush()
    for row in bundle["items"]:
        row.update(user_id=user.id, **{c: datetime.fromisoformat(row[c]) for c in DATETIME_COLUMNS if row[c]})
    for row in bundle["media"]:  # the files go into their own folder of the media store
        for column in ("local_path", "local_preview_path"):
            row[column] = f"{DEMO_MEDIA_SUBDIR}/{row[column]}" if row[column] else None
    for model, rows in ((Item, bundle["items"]), (ItemMedia, bundle["media"]), (ItemLink, bundle["links"]),
                        (ItemRelation, bundle["relations"]), (ItemEmbedding, bundle["embeddings"]),
                        (DemoQueryVector, bundle["query_vectors"])):
        if rows:
            session.execute(insert(model), rows)
    _load_organization(session, user.id, bundle["organization"])
    for table in SERIAL_TABLES:
        session.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT coalesce(max(id), 1) FROM {table}))"))
    for sequence, table, column in SEQUENCES:
        session.execute(text(f"SELECT setval('{sequence}', (SELECT coalesce(max({column}), 1) FROM {table}))"))
    reindex(session)
    store, files = storage.get_storage(session), path / BUNDLE_MEDIA_DIR
    for file in (f for f in files.rglob("*") if f.is_file()):
        store.put_file(f"{DEMO_MEDIA_SUBDIR}/{file.relative_to(files).as_posix()}", file)
    return {**{name: len(bundle[name]) for name in ("items", "media", "embeddings", "query_vectors")},
            "categories": len(bundle["organization"]["runs"][0]["categories"]), "questions": len(bundle["organization"]["questions"])}


def _load_organization(session: Session, user_id: int, organization: dict) -> None:
    """The runs of the bundle, the active one first, with what is filed in each, and the questions."""
    active = trial = None
    for data in organization["runs"]:
        run = OrganizationRun(user_id=user_id, name=data["name"], strategy=data["strategy"], max_categories=data["max_categories"],
                              status="promoted" if data["active"] else "review", promoted_at=func.now() if data["active"] else None,
                              finished_at=None if data["active"] else func.now(), params={} if data["active"] else {"forked_from": active.id})
        session.add(run)
        session.flush()
        if data["active"]:
            active = run
            session.add(UserActiveRun(user_id=user_id, active_run_id=run.id))
        else:
            trial = run
        mine = {"user_id": user_id, "run_id": run.id}
        category_ids: dict[str, int] = {}
        paths: dict[str | None, str] = {}
        rows, slugs = [], defaultdict(set)
        for c in data["categories"]:  # parents first
            stable, parent = c["stable_id"], c["parent"]
            category_ids[stable] = session.scalar(categories_id_seq)
            paths[stable] = f"{paths[parent]}.{category_ids[stable]}" if parent else str(category_ids[stable])
            slug = taxonomy.free_slug(c["name"], slugs[parent])
            slugs[parent].add(slug)
            rows.append({**mine, "id": category_ids[stable], "stable_id": stable, "parent_id": category_ids.get(parent), "path": paths[stable],
                         "depth": paths[stable].count(".") + 1, "slug": slug,
                         **{k: c[k] for k in ("name", "description", "scorable", "color", "sort", "status", "origin")}})
        values: dict[str, dict] = {}
        for f in data["facets"]:
            facet = Facet(**mine, **{k: f[k] for k in ("stable_id", "slug", "name", "description", "selection", "color", "sort")})
            session.add(facet)
            session.flush()
            for v in f["values"]:
                value = FacetValue(**mine, facet_id=facet.id, **{k: v[k] for k in ("stable_id", "slug", "name", "description", "scorable", "sort")})
                session.add(value)
                session.flush()
                values[v["stable_id"]] = {"facet_id": facet.id, "facet_value_id": value.id}
        for model, found in (
                (Category, rows),
                (ItemCategory, [{**mine, "item_id": f["item_id"], "category_id": category_ids[f["category"]], "role": f["role"],
                                 "confidence": f["confidence"], "source": f["source"]} for f in data["filed"]]),
                (ItemFacet, [{**mine, "item_id": f["item_id"], **values[f["value"]], "confidence": f["confidence"], "source": f["source"]}
                             for f in data["faceted"]]),
                (ItemEvalState, [{**mine, "item_id": e["item_id"], "evaluated_hash": "demo", "near_misses": e["near_misses"]} for e in data["evaluated"]])):
            if found:
                session.execute(insert(model), found)
    for q in organization["questions"]:
        session.add(IntentQuestion(user_id=user_id, run_id=trial.id if trial else None, **q))
    session.flush()


def convert_bundle(source: Path, out: Path) -> str:
    """Rewrite a version 1 bundle (tags) as version 2 (categories) in another
    folder: the same items and media files, and no model is called."""
    bundle = json.loads((source / BUNDLE_FILE).read_text())
    if bundle.get("version") != 1:
        raise BundleError(f"{source} is a version {bundle.get('version')} bundle; only version 1 needs converting")
    if out.exists() and any(out.iterdir()):
        raise BundleError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    if (source / BUNDLE_MEDIA_DIR).is_dir():
        shutil.copytree(source / BUNDLE_MEDIA_DIR, out / BUNDLE_MEDIA_DIR)
    new = demo_samples.from_v1(bundle)
    (out / BUNDLE_FILE).write_text(json.dumps(new, ensure_ascii=False))
    active, trial = new["organization"]["runs"]
    summary = (f"Demo bundle version {BUNDLE_VERSION}, converted from version 1: items={len(new['items'])} categories={len(active['categories'])} "
               f"filed={len({f['item_id'] for f in active['filed']})} filed_in_trial={len({f['item_id'] for f in trial['filed']})} "
               f"questions={len(new['organization']['questions'])}")
    (out / SUMMARY_FILE).write_text(summary + "\n")
    return summary


def reset(session: Session, path: Path) -> dict:
    """Put the demo back to the bundle: empty every table and load again, in
    one transaction, so a visitor sees the old state or the new one. The demo
    user's password hash is kept, so open sessions go on."""
    if not get_settings().kosha_demo:
        raise BundleError("KOSHA_DEMO is not true: demo-reset empties the whole database and is for a demo instance only")
    from kosha.auth import verify_password

    env = get_settings()
    demo_email = env.kosha_demo_email.strip().lower()
    # A demo has one account. Any other means a real library: KOSHA_DEMO set in the wrong .env, or the wrong database.
    if session.scalar(select(func.count()).select_from(User).where(User.email != demo_email)):
        raise BundleError("This database has another account than KOSHA_DEMO_EMAIL, so it may be a real library: nothing was changed. "
                          "To make it a demo, start from an empty database and run demo-load")
    kept = session.scalar(select(User.password_hash).where(User.email == demo_email))
    if kept and not verify_password(kept, env.kosha_demo_password):
        kept = None  # the published password was changed: hash the new one
    session.execute(text(f"SET LOCAL lock_timeout = '{RESET_LOCK_TIMEOUT_S}s'"))  # fail, rather than hang behind a stuck transaction
    session.execute(text(f"TRUNCATE {', '.join(t.name for t in Base.metadata.sorted_tables)} RESTART IDENTITY CASCADE"))
    return load_bundle(session, path, password_hash=kept)
