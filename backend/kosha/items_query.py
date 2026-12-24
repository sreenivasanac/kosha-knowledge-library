"""Item list queries.

Two halves on purpose: `conditions()` turns the basic REST filters into SQL
conditions, and `fetch_page()` pages over any list of conditions. The qualifier
language (SEARCH_DESIGN.md B.4) will compile its filter AST into the same kind
of condition list and call `fetch_page()` unchanged.
"""
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, case, exists, extract, func, or_, select
from sqlalchemy.orm import Session

from kosha.models import Category, HumanDecision, Item, ItemCategory, ItemCollection, ItemEvalState, ItemFacet

# Newest saved first, by the save time as well as it is known. Items the source
# gave no order for (official-API and LinkedIn captures) take the time Kosha
# first stored them, so they sit among the rest rather than all on top. For X
# the estimate is decoded from `saved_order`, so both agree. None of these
# columns changes with user actions, so page N stays page N.
SAVED_KEY = func.coalesce(Item.saved_at, Item.saved_at_est, Item.captured_at)
STABLE_ORDER = (SAVED_KEY.desc(), Item.saved_order.desc().nulls_last(), Item.seq.desc())
STABLE_ORDER_ASC = (SAVED_KEY.asc(), Item.saved_order.asc().nulls_first(), Item.seq.asc())

# The year an item belongs to in the sidebar: when it was saved, as well as known.
ITEM_YEAR = extract("year", func.coalesce(Item.saved_at, Item.saved_at_est, Item.posted_at))


class ItemFilters(BaseModel):
    source: str | None = None
    is_saved: bool | None = True
    archived: bool | None = False
    starred: bool | None = None
    read: bool | None = None
    category_id: int | None = None  # includes everything inside it
    collection_id: int | None = None
    content_type: str | None = None
    author: str | None = None  # handle, with or without @
    year: int | None = None


# --- Where an item stands in a run ---------------------------------------------
# Derived here and nowhere stored: skipped, else placed, else facet_only, else
# unplaced (scored, and nothing fitted), else unscored. "Uncategorized" is the
# last two together.
DISPOSITIONS = ("placed", "facet_only", "unplaced", "unscored", "skipped")
UNCATEGORIZED = "uncategorized"


def state_condition(state: str, run_id: int) -> ColumnElement[bool]:
    """The items in one disposition (or "uncategorized") of this run."""
    def held(model, *where):
        return exists().where(model.item_id == Item.id, model.run_id == run_id, *where)

    ruled = select(HumanDecision.pinned_state).where(HumanDecision.item_id == Item.id, HumanDecision.target_kind == "state").scalar_subquery()
    set_aside = held(ItemEvalState, ItemEvalState.skipped)
    by_hand = or_(held(ItemCategory, ItemCategory.source == "human"), held(ItemFacet, ItemFacet.source == "human"))
    # The owner's word first; an agent's "skip" gives way to anything the owner filed.
    skipped = case((ruled.is_not(None), ruled == "skipped"), (by_hand, False), else_=set_aside)
    placed, faceted = held(ItemCategory), held(ItemFacet)
    scored = or_(held(ItemEvalState, ItemEvalState.evaluated_hash.is_not(None)), ruled.is_not_distinct_from("unplaced"))
    return {"skipped": skipped, "placed": and_(~skipped, placed), "facet_only": and_(~skipped, ~placed, faceted),
            "unplaced": and_(~skipped, ~placed, ~faceted, scored), "unscored": and_(~skipped, ~placed, ~faceted, ~scored),
            UNCATEGORIZED: and_(~skipped, ~placed, ~faceted)}[state]


def disposition(run_id: int) -> ColumnElement[str]:
    return case(*((state_condition(state, run_id), state) for state in DISPOSITIONS))


def filed_under(category_id: int) -> ColumnElement[bool]:
    """Item is in the category or in anything inside it."""
    root_path = select(Category.path).where(Category.id == category_id).scalar_subquery()
    return exists().where(ItemCategory.item_id == Item.id, ItemCategory.category_id == Category.id, Category.path.op("<@")(root_path))


def conditions(f: ItemFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if f.source:
        where.append(Item.source == f.source)
    if f.is_saved is not None:
        where.append(Item.is_saved == f.is_saved)
    if f.archived is not None:
        where.append(Item.archived_at.is_not(None) if f.archived else Item.archived_at.is_(None))
    if f.starred is not None:
        where.append(Item.starred == f.starred)
    if f.read is not None:
        where.append(Item.read_at.is_not(None) if f.read else Item.read_at.is_(None))
    if f.category_id is not None:
        where.append(filed_under(f.category_id))
    if f.collection_id is not None:
        where.append(exists().where(ItemCollection.item_id == Item.id, ItemCollection.collection_id == f.collection_id))
    if f.content_type:
        where.append(Item.content_types.contains([f.content_type]))
    if f.author:
        where.append(func.lower(Item.author_handle) == f.author.lstrip("@").lower())
    if f.year is not None:
        where.append(ITEM_YEAR == f.year)
    return where


def fetch_page(session: Session, user_id: int, where: list[ColumnElement[bool]], page: int, page_size: int,
               order=STABLE_ORDER) -> tuple[list[Item], int]:
    """One numbered page in the stable order (or the given one), plus the total count."""
    scope = [Item.user_id == user_id, *where]
    total = session.scalar(select(func.count()).select_from(Item).where(*scope)) or 0
    items = session.scalars(
        select(Item).where(*scope).order_by(*order).limit(page_size).offset((page - 1) * page_size)
    ).all()
    return list(items), total
