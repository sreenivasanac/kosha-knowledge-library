"""Turn Item rows into API dictionaries, loading everything a card shows
(media, links, categories, folders, quoted post, reply and thread info) in a fixed
number of queries per page rather than per item."""
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from kosha.items_query import disposition
from kosha.models import (
    Category,
    Collection,
    Facet,
    FacetValue,
    HumanDecision,
    Item,
    ItemCategory,
    ItemCollection,
    ItemEvalState,
    ItemFacet,
    ItemLink,
    ItemMedia,
    ItemRelation,
    UserActiveRun,
)
from kosha.runs import shared_keys
from kosha.taxonomy_service import described, get_run, load

ROLE_ORDER = {"primary": 0, "secondary": 1, "other": 2}


def media_dict(m: ItemMedia, with_extract: bool = False) -> dict:
    return {
        "id": m.id, "type": m.type, "position": m.position,
        "url": f"/media/{m.id}",
        "preview_url": f"/media/{m.id}?preview=1" if (m.preview_url or m.local_preview_path) else None,
        "remote_url": m.original_url, "stored": bool(m.local_path),
        "mime_type": m.mime_type, "width": m.width, "height": m.height,
        "duration_ms": m.duration_ms, "alt_text": m.alt_text, "variants": m.variants,
        "extract_status": m.extract_status, "extract_kind": m.extract_kind,
        "extract_summary": m.extract_summary,
        "extract_text": m.extract_text if with_extract else None,
    }


class Filing:
    """How a page of items is filed in one run, ready to be put into each row.
    `changes` is `runs.diff`: what differs from the run it is compared with."""

    def __init__(self, session: Session, user_id: int, ids: list[int], run_id: int, changes: dict[int, tuple[str, int | None]] | None = None):
        # Every category and facet value of the run (hundreds at most), for breadcrumbs.
        self.categories = {c.id: c for c in session.scalars(select(Category).where(Category.user_id == user_id, Category.run_id == run_id))}
        values = {v.id: (v, f) for v, f in session.execute(select(FacetValue, Facet).join(Facet, Facet.id == FacetValue.facet_id)
                                                           .where(FacetValue.user_id == user_id, FacetValue.run_id == run_id))}
        by_stable = {str(c.stable_id): c for c in self.categories.values()}
        value_by_stable = {str(v.stable_id): (v, f) for v, f in values.values()}
        self.rows = {i: {"categories": [], "facets": [], "eval_state": {"disposition": state}, "human_decisions": []}
                     for i, state in session.execute(select(Item.id, disposition(run_id)).where(Item.id.in_(ids)))}
        for row in session.scalars(select(ItemCategory).where(ItemCategory.run_id == run_id, ItemCategory.item_id.in_(ids))):
            c = self.categories[row.category_id]
            self.rows[row.item_id]["categories"].append({
                "category_id": c.id, "stable_id": str(c.stable_id), "path": self.path(c), "role": row.role, "source": row.source,
                "confidence": row.confidence, "color": self.color(c)})
        for row in session.scalars(select(ItemFacet).where(ItemFacet.run_id == run_id, ItemFacet.item_id.in_(ids))):
            value, facet = values[row.facet_value_id]
            self.rows[row.item_id]["facets"].append(((facet.sort, value.sort), {
                "value_id": value.id, "facet": facet.slug, "value": value.slug, "facet_name": facet.name, "name": value.name, "source": row.source}))
        for row in self.rows.values():
            row["categories"].sort(key=lambda c: (ROLE_ORDER[c["role"]], c["path"]))
            row["facets"] = [f for _, f in sorted(row["facets"], key=lambda f: f[0])]
        gone: dict[str, list[HumanDecision]] = defaultdict(list)
        rejected: dict[int, set[str]] = defaultdict(set)
        for d in session.scalars(select(HumanDecision).where(HumanDecision.user_id == user_id, HumanDecision.item_id.in_(ids)).order_by(HumanDecision.id)):
            target = str(d.target_stable_id)
            if d.decision != "pinned":
                rejected[d.item_id].add(target)
            if d.target_kind == "state":
                path = [d.pinned_state]
            elif d.target_kind == "category":
                path = self.path(by_stable[target]) if target in by_stable else None
            else:
                path = [value_by_stable[target][1].name, value_by_stable[target][0].name] if target in value_by_stable else None
            if path is None:
                gone[target].append(d)
            else:
                self._decision(d, path)
        if gone:  # about a category this run does not have
            for target, name in zip(gone, described(session, user_id, gone)):
                for d in gone[target]:
                    self._decision(d, name.split(" › "))
        for state in session.scalars(select(ItemEvalState).where(ItemEvalState.run_id == run_id, ItemEvalState.item_id.in_(ids))):
            row = self.rows[state.item_id]
            out_of = {c["stable_id"] for c in row["categories"]} | rejected[state.item_id]
            row["eval_state"] |= {
                "evaluated_hash": state.evaluated_hash, "skipped": state.skipped, "doubtful_keys": state.doubtful or [],
                "near_misses": [{"category_id": by_stable[sid].id, "path": self.path(by_stable[sid]), "score": score}
                                for sid, score in state.near_misses or [] if sid in by_stable and not out_of & {str(self.categories[int(i)].stable_id) for i in str(by_stable[sid].path).split(".")}]}
        if changes is not None:
            self._compare(session, user_id, run_id, changes)

    def _decision(self, d: HumanDecision, path: list[str]) -> None:
        self.rows[d.item_id]["human_decisions"].append({"id": d.id, "kind": d.target_kind, "decision": d.decision, "path": path, "role": d.role})

    def _compare(self, session: Session, user_id: int, run_id: int, changes: dict) -> None:
        """Where each item was: the path is that of the other run, the stable id that of
        the same category in the run shown (which may have renamed it, or made it again)."""
        before = {changes[i][1] for i in self.rows if i in changes and changes[i][1]}
        old_run = session.scalar(select(Category.run_id).where(Category.id.in_(before)).limit(1)) if before else None
        held: dict[int, list[int]] = defaultdict(list)
        if old_run is not None:
            old, new = (load(session, get_run(session, user_id, i)) for i in (old_run, run_id))
            keys = shared_keys(new, old)
            here = {keys[c.id]: stable_id for stable_id, c in new.categories.items()}
            for item_id, category_id in session.execute(select(ItemCategory.item_id, ItemCategory.category_id).where(
                    ItemCategory.run_id == old_run, ItemCategory.item_id.in_(self.rows)).order_by(ItemCategory.category_id)):
                held[item_id].append(category_id)
            names = lambda i: old.names(str(old.category_by_id[i].stable_id))  # noqa: E731
        for item_id, row in self.rows.items():
            status, previous = changes.get(item_id, ("same", None))
            has = {keys[c["category_id"]] for c in row["categories"]} if previous else set()
            row["diff"] = {"status": status, "previous": names(previous) if previous else None, "previous_stable_id": here.get(keys[previous]) if previous else None,
                           "lost": [{"path": names(i), "stable_id": here.get(keys[i])} for i in held[item_id] if keys[i] not in has] if previous else []}

    def path(self, category: Category) -> list[str]:
        return [self.categories[int(i)].name for i in str(category.path).split(".")]

    def color(self, category: Category) -> str | None:
        """Its own colour, else the nearest one above it."""
        return next((c.color for i in reversed(str(category.path).split(".")) if (c := self.categories[int(i)]).color), None)


def serialize_items(session: Session, user_id: int, items: list[Item], nest_quoted: bool = True, detail: bool = False,
                    run_id: int | None = None, changes: dict | None = None) -> list[dict]:
    """The items as the API sends them, filed as in `run_id` (None: the active run)."""
    if not items:
        return []
    if run_id is None:
        run_id = session.scalar(select(UserActiveRun.active_run_id).where(UserActiveRun.user_id == user_id)) or 0
    ids = [i.id for i in items]

    def grouped(model, key="item_id", order=None):
        rows = defaultdict(list)
        stmt = select(model).where(getattr(model, key).in_(ids))
        for row in session.scalars(stmt.order_by(order) if order is not None else stmt):
            rows[getattr(row, key)].append(row)
        return rows

    media = grouped(ItemMedia, order=ItemMedia.position)
    links = grouped(ItemLink, order=ItemLink.position)
    relations = grouped(ItemRelation, key="from_item_id")

    filing = Filing(session, user_id, ids, run_id, changes)

    collections = defaultdict(list)
    for item_id, c in session.execute(
        select(ItemCollection.item_id, Collection).join(Collection, Collection.id == ItemCollection.collection_id)
        .where(ItemCollection.item_id.in_(ids))
    ):
        collections[item_id].append({"id": c.id, "name": c.name, "kind": c.kind})

    # Targets of quotes and replies that are held.
    target_ids = {r.to_item_id for rows in relations.values() for r in rows if r.to_item_id}
    targets = {t.id: t for t in session.scalars(select(Item).where(Item.user_id == user_id, Item.id.in_(target_ids)))} if target_ids else {}
    quoted_out = {}
    if nest_quoted:
        quoted_rows = [targets[r.to_item_id] for rows in relations.values() for r in rows
                       if r.relation == "quotes" and r.to_item_id in targets]
        quoted_out = {q["id"]: q for q in serialize_items(session, user_id, list({q.id: q for q in quoted_rows}.values()), nest_quoted=False, run_id=run_id)}

    # Thread sizes: members point at the root's source id.
    roots = {r.to_source_id for rows in relations.values() for r in rows if r.relation == "thread_member"}
    roots |= {i.source_id for i in items}
    thread_sizes = dict(session.execute(
        select(ItemRelation.to_source_id, func.count())
        .join(Item, Item.id == ItemRelation.from_item_id)
        .where(Item.user_id == user_id, ItemRelation.relation == "thread_member", ItemRelation.to_source_id.in_(roots))
        .group_by(ItemRelation.to_source_id)
    ).all())

    def pointer(rel: ItemRelation | None) -> dict | None:
        if rel is None:
            return None
        target = targets.get(rel.to_item_id)
        return {"source_id": rel.to_source_id, "item_id": rel.to_item_id, "target_state": rel.target_state,
                "author_handle": target.author_handle if target else None}

    out = []
    # LinkedIn only: the author's headline, kept in the raw page capture (`raw` itself is not loaded).
    headlines = dict(session.execute(select(Item.id, Item.raw["page"]["author_headline"].as_string()).where(
        Item.id.in_([i.id for i in items if i.source == "linkedin"]))).all())
    for i in items:
        rels = {r.relation: r for r in relations.get(i.id, [])}
        quote = rels.get("quotes")
        root = rels["thread_member"].to_source_id if "thread_member" in rels else i.source_id
        out.append({
            "id": i.id, "seq": i.seq, "source": i.source, "source_id": i.source_id, "is_saved": i.is_saved,
            "url": i.url, "title": i.title, "body": i.body, "summary": i.summary,
            "author": {"name": i.author_name, "handle": i.author_handle, "avatar": i.author_avatar,
                       "headline": headlines.get(i.id)},
            "posted_at": i.posted_at,
            "saved_at": i.saved_at or i.saved_at_est,
            "saved_at_approximate": i.saved_at is None and i.saved_at_est is not None,
            "saved_order": i.saved_order, "captured_at": i.captured_at,
            "content_types": i.content_types or [], "lang": i.lang,
            "body_en": i.body_en, "translation_source": i.translation_source if i.body_en else None,
            "likes": i.likes, "reposts": i.reposts, "replies": i.replies, "views": i.views,
            "duration_s": i.duration_s, "starred": i.starred, "note": i.note,
            "read": i.read_at is not None, "read_at": i.read_at,
            "archived": i.archived_at is not None, "archived_at": i.archived_at,
            "unavailable_reason": i.unavailable_reason,
            "media": [media_dict(m, with_extract=detail) for m in media.get(i.id, [])],
            "links": [{"url": l.url, "domain": l.domain, "title": l.title, "description": l.description,
                       "image_url": l.image_url} for l in links.get(i.id, [])],
            **filing.rows[i.id], "agent_note": i.agent_note, "evidence": i.evidence,
            "collections": collections.get(i.id, []),
            "quote": pointer(quote),
            "quoted": quoted_out.get(quote.to_item_id) if quote else None,
            "reply_to": pointer(rels.get("replies_to")),
            "thread": {"root_source_id": root, "member_count": thread_sizes[root]} if root in thread_sizes else None,
        })
    return out


def thread_items(session: Session, user_id: int, item: Item) -> list[Item]:
    """Every held post of the thread `item` belongs to (root included), oldest
    first; empty when the item is not part of a thread."""
    root = session.scalar(select(ItemRelation.to_source_id).where(
        ItemRelation.from_item_id == item.id, ItemRelation.relation == "thread_member")) or item.source_id
    members = select(ItemRelation.from_item_id).where(
        ItemRelation.relation == "thread_member", ItemRelation.to_source_id == root)
    rows = session.scalars(
        select(Item).where(Item.user_id == user_id, Item.source == item.source,
                           (Item.id.in_(members)) | (Item.source_id == root))
        .order_by(Item.posted_at.asc().nulls_last(), Item.seq)
    ).all()
    return list(rows) if len(rows) > 1 else []
