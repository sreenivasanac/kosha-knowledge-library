"""Pipeline writes to item state, lists, notes and evidence (SEARCH_DESIGN.md
E.4). What an item is filed under is written by `kosha.taxonomy_service`.

Every write stores the prior state as one undo batch (`POST /api/undo/{id}`).
The executor asks for a confirm token first when a write covers more than
`config.WRITE_DIRECT_MAX` items.
"""
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from kosha.models import Item, List, ListItem
from kosha.taxonomy_service import save_batch

# --- Item state and lists ---------------------------------------------------
STATE_WRITES = {  # stage -> (column, value given `now`)
    "star": ("starred", lambda now: True), "unstar": ("starred", lambda now: False),
    "read": ("read_at", lambda now: now), "unread": ("read_at", lambda now: None),
    "archive": ("archived_at", lambda now: now), "unarchive": ("archived_at", lambda now: None),
}


def set_state(session: Session, user_id: int, ids: list[int], stage: str) -> tuple[dict, int]:
    """Star, read or archive the set. Read and archive keep the time first set."""
    column, value = STATE_WRITES[stage]
    now = datetime.now(UTC)
    items = session.scalars(select(Item).where(Item.user_id == user_id, Item.id == func.any(ids))).all()
    before = {"items": [{"id": i.id, "starred": i.starred, "note": i.note,
                         "read_at": i.read_at.isoformat() if i.read_at else None,
                         "archived_at": i.archived_at.isoformat() if i.archived_at else None} for i in items]}
    changed = 0
    for item in items:
        new = value(now)
        if column != "starred" and new is not None and getattr(item, column) is not None:
            continue
        if getattr(item, column) != new:
            setattr(item, column, new)
            changed += 1
    return {"changed": changed}, save_batch(session, user_id, before)


def annotate(session: Session, user_id: int, ids: list[int], note: str | None) -> tuple[dict, int]:
    """Set the agent's one-line note on every item, or take it off (None). The owner's own `note` is another field."""
    items = session.scalars(select(Item).where(Item.user_id == user_id, Item.id == func.any(ids))).all()
    before = {"items": [{"id": i.id, "agent_note": i.agent_note} for i in items]}
    changed = [i for i in items if i.agent_note != note]
    for item in changed:
        item.agent_note = note
    return {"changed": len(changed)}, save_batch(session, user_id, before)


def add_to_list(session: Session, user_id: int, ids: list[int], name: str) -> tuple[dict, int]:
    """Append the set to a hand-made list, in set order; the list is created if missing."""
    row = session.scalar(select(List).where(List.user_id == user_id, func.lower(List.name) == name.lower()))
    if row is None:
        row = List(user_id=user_id, name=name)
        session.add(row)
        session.flush()
    present = set(session.scalars(select(ListItem.item_id).where(ListItem.list_id == row.id)))
    position = session.scalar(select(func.coalesce(func.max(ListItem.position), 0)).where(ListItem.list_id == row.id))
    added = [i for i in dict.fromkeys(ids) if i not in present]
    session.add_all(ListItem(list_id=row.id, item_id=item_id, position=position + n) for n, item_id in enumerate(added, start=1))
    session.flush()
    return {"added": len(added), "already": len(ids) - len(added)}, save_batch(session, user_id, {"list": {"id": row.id, "added": added}})
