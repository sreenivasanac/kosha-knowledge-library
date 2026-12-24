"""Items: list, detail, state changes (single and bulk, with undo), hard delete."""
import logging
import math
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, object_session

from kosha import runs, storage, taxonomy_service
from kosha.auth import current_user
from kosha.config import DEFAULT_PAGE_SIZE, PAGE_SIZES
from kosha.db import get_session
from kosha.items_query import ItemFilters, conditions, fetch_page
from kosha.search.embeddings import EmbeddingError
from kosha.search.engine import MODES, search
from kosha.search.index import reindex
from kosha.search.query import QueryError
from kosha.models import DeletedItem, Item, ItemMedia, ItemRelation, ListItem, UndoBatch, User
from kosha.schemas import BulkIn, BulkOut, ItemDetailOut, ItemOut, ItemPage, ItemPatch
from kosha.serialize import serialize_items, thread_items

router = APIRouter(tags=["items"])
log = logging.getLogger(__name__)

# ItemPatch field -> the Item column it changes
PATCH_COLUMNS = {"starred": "starred", "note": "note", "read": "read_at", "archived": "archived_at"}
# Item columns an undo batch may hold (the MCP `edit_item` tool also replaces the summary)
UNDO_ITEM_COLUMNS = ("starred", "note", "read_at", "archived_at", "summary", "summary_method", "summary_status", "agent_note", "evidence")
UNDO_DATETIME_COLUMNS = ("read_at", "archived_at")


def get_item(session: Session, user: User, item_id: int) -> Item:
    item = session.get(Item, item_id)
    if item is None or item.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")
    return item


def apply_patch(item: Item, patch: ItemPatch, now: datetime) -> None:
    """Star, note, read and archive are stored as given; read and archive keep
    the time they were first set."""
    fields = patch.model_fields_set
    if "starred" in fields and patch.starred is not None:
        item.starred = patch.starred
    if "note" in fields:
        item.note = patch.note or None
        reindex(object_session(item), [item.id])  # the note is searchable
    if "read" in fields and patch.read is not None:
        item.read_at = (item.read_at or now) if patch.read else None
    if "archived" in fields and patch.archived is not None:
        item.archived_at = (item.archived_at or now) if patch.archived else None


@router.get("/items", response_model=ItemPage)
def list_items(
    filters: Annotated[ItemFilters, Query()],
    q: str | None = Query(None, description="Search in the qualifier language (SEARCH_DESIGN.md B)"),
    mode: str | None = Query(None, description=f"One of {MODES}. Default: hybrid when q has words, else filter"),
    sort: str | None = Query(None, description="A sort key, optionally with -asc or -desc; same as sort: in q"),
    snapshot_id: int | None = Query(None, description="From the first page of a ranked search, to page through it"),
    rerank: Literal["none", "voyage", "jev"] = Query("none", description="Paid second stage on the top 50 of a ranked search"),
    weak: bool = Query(False, description="Also show the weaker matches a ranked search leaves out (see weak_hidden)"),
    run_id: int | None = Query(None, description="Read `category:`, `state:` and each item's filing as in this organization run"),
    diff_against: int | None = Query(None, description="Also say how each item's filing differs from this run (`diff`)"),
    arrived_in: int | None = Query(None, description="Only what `run_id` put in this category or inside it, compared with `diff_against`"),
    no_arrival: bool = Query(False, description="Only items that differ from `diff_against`, are filed, and are in no category they were not in before"),
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, description=f"One of {PAGE_SIZES}"),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Numbered pages in a stable order (newest saved first). Saved, unarchived
    items by default; `archived=true` lists the Archive. With `q` the page is a
    search result: rows carry `snippet` and `score`, and a ranked search
    returns a `snapshot_id` that keeps its pages stable. A query that does not
    parse is a 422 with `{detail: {message, position}}`."""
    if page_size not in PAGE_SIZES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"page_size must be one of {PAGE_SIZES}")
    if mode is not None and mode not in MODES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"mode must be one of {MODES}")
    run = taxonomy_service.get_run(session, user.id, run_id)
    changes = runs.diff(session, user.id, run.id, diff_against) if diff_against is not None else None
    where = []
    if arrived_in is not None:
        if diff_against is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "arrived_in needs diff_against")
        where.append(Item.id.in_(runs.arrived_in(session, user.id, run.id, diff_against, arrived_in)))
    if no_arrival:
        if diff_against is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "no_arrival needs diff_against")
        where.append(Item.id.in_(runs.no_arrival(session, user.id, run.id, diff_against)))
    if q is None and sort is None:
        items, total = fetch_page(session, user.id, [*conditions(filters), *where], page, page_size)
        return {
            "items": serialize_items(session, user.id, items, run_id=run.id, changes=changes), "page": page, "page_size": page_size,
            "total": total, "pages": math.ceil(total / page_size),
        }
    # With a query, saved/archived scope comes from the query (`is:archived`,
    # `include:`); the other list filters still apply when they were sent.
    sent = filters.model_copy(update={k: None for k in ("is_saved", "archived") if k not in filters.model_fields_set})
    try:
        found = search(session, user.id, q or "", mode=mode, sort=sort, page=page, page_size=page_size,
                       snapshot_id=snapshot_id, rerank=rerank, weak=weak, extra_where=[*conditions(sent), *where],
                       extra_key=f"{sent.model_dump_json(exclude_none=True)}|{run.id}|{diff_against}|{arrived_in}|{no_arrival}", run_id=run.id, moved=changes)
    except QueryError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.as_dict()) from None
    except EmbeddingError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"Semantic search is unavailable: {exc}") from None
    session.commit()  # the snapshot, the recent search and any ledger row
    rows = serialize_items(session, user.id, found["items"], run_id=run.id, changes=changes)
    for row in rows:
        row["snippet"], row["score"] = found["snippets"].get(row["id"]), found["scores"].get(row["id"])
    return {
        "items": rows, "page": page, "page_size": page_size, "total": found["total"],
        "pages": math.ceil(found["total"] / page_size),
        **{k: found[k] for k in ("mode", "query", "snapshot_id", "refreshed", "notice", "took_ms", "weak_hidden")},
    }


@router.get("/items/{item_id}", response_model=ItemDetailOut)
def get_one(item_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    item = get_item(session, user, item_id)
    out = serialize_items(session, user.id, [item], detail=True)[0]
    out["thread_items"] = serialize_items(session, user.id, thread_items(session, user.id, item))
    return out


@router.patch("/items/{item_id}", response_model=ItemOut)
def patch_one(item_id: int, body: ItemPatch, user: User = Depends(current_user), session: Session = Depends(get_session)):
    item = get_item(session, user, item_id)
    apply_patch(item, body, datetime.now(UTC))
    session.commit()
    return serialize_items(session, user.id, [item])[0]


@router.post("/items/bulk", response_model=BulkOut)
def bulk(body: BulkIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Apply the same change to many items. The state before the change is
    saved as an undo batch."""
    items = session.scalars(select(Item).where(Item.user_id == user.id, Item.id.in_(body.ids))).all()
    # Only what this action changes is kept for undo, so that undoing it does
    # not also revert a later edit to a field it never touched.
    columns = [column for name, column in PATCH_COLUMNS.items()
               if name in body.model_fields_set and (name == "note" or getattr(body, name) is not None)]
    plain = lambda value: value.isoformat() if isinstance(value, datetime) else value  # noqa: E731
    before = {"items": [{"id": i.id, **{c: plain(getattr(i, c)) for c in columns}} for i in items]}
    now = datetime.now(UTC)
    for item in items:
        apply_patch(item, body, now)
    batch = UndoBatch(user_id=user.id, before=before)
    session.add(batch)
    session.commit()
    return {"updated": len(items), "undo_batch_id": batch.id}


def undo_batch(session: Session, user_id: int, batch_id: int) -> None:
    """Put back the state a bulk action or a pipeline write replaced. A batch
    can be undone once. Commits."""
    batch = session.get(UndoBatch, batch_id)
    if batch is None or batch.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Undo batch not found")
    if batch.undone_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Already undone")
    before = batch.before
    ids = [row["id"] for row in before["items"]]
    for row in before["items"]:
        # Only the columns the batch recorded go back (none for a change of filing).
        values = {c: datetime.fromisoformat(row[c]) if c in UNDO_DATETIME_COLUMNS and row[c] else row[c]
                  for c in UNDO_ITEM_COLUMNS if c in row}
        if values:
            session.execute(update(Item).where(Item.id == row["id"], Item.user_id == user_id).values(**values))
    reindex(session, ids)  # notes are searchable
    if "filing" in before:  # categories, facets and rulings
        taxonomy_service.restore(session, batch)
    if before.get("list"):  # the pipeline `list` stage: take out what it appended
        session.execute(delete(ListItem).where(ListItem.list_id == before["list"]["id"],
                                               ListItem.item_id.in_(before["list"]["added"])))
    batch.undone_at = datetime.now(UTC)
    session.commit()


@router.post("/undo/{batch_id}", status_code=status.HTTP_204_NO_CONTENT)
def undo(batch_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Put back the state a bulk action replaced. A batch can be undone once."""
    undo_batch(session, user.id, batch_id)


def remove_media_files(paths: list[str]) -> None:
    """Delete stored media files (their keys in the media storage). Call after
    the commit that removed their rows, so a failed delete never orphans rows."""
    if not paths:
        return
    store = storage.get_storage()
    for key in paths:
        try:
            store.delete(key)
        except storage.ERRORS:  # unreachable storage or a bad key: the row is gone either way
            log.warning("Could not delete stored media file %s", key)


def delete_item(session: Session, user: User, item: Item) -> None:
    """Delete for good: the row, its stored files, and a `deleted_items` record
    so a later sync does not bring the item back. Commits."""
    files = [p for m in session.scalars(select(ItemMedia).where(ItemMedia.item_id == item.id))
             for p in (m.local_path, m.local_preview_path) if p]
    if session.scalar(select(DeletedItem.id).where(
            DeletedItem.user_id == user.id, DeletedItem.source == item.source,
            DeletedItem.source_id == item.source_id)) is None:
        session.add(DeletedItem(user_id=user.id, source=item.source, source_id=item.source_id))
    # Posts that quoted or replied to this one point at a missing target again.
    session.execute(update(ItemRelation).where(ItemRelation.to_item_id == item.id).values(to_item_id=None, target_state="missing"))
    session.delete(item)
    session.commit()
    remove_media_files(files)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def hard_delete(item_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    delete_item(session, user, get_item(session, user, item_id))
