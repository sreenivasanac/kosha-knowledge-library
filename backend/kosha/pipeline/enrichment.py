"""What the pipeline's `enrich` stage learns about thin items: the title and
description of their links (free), and one line a chat model writes (paid).
Both are kept where the scorer reads them (`kosha.jev.TEXT_SQL`).
"""
from datetime import UTC, datetime

from constella import enrich
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from kosha import jev, llm
from kosha.link_previews import DESCRIPTION_MAX_CHARS, SKIP_DOMAINS, TITLE_MAX_CHARS, on_site
from kosha.models import Item, ItemLink
from kosha.summaries import refresh_items
from kosha.taxonomy_service import save_batch

FETCH_MAX_LINKS = 100  # in one call: it runs while the agent waits, a second apart per site


def fetch_links(session: Session, user_id: int, ids: list[int]) -> dict:
    """Read the page of each link that has no title or description and was not
    tried before (`fetched_at`), and fill in what is missing."""
    links = [link for link in session.scalars(select(ItemLink).join(Item, Item.id == ItemLink.item_id).where(
        Item.user_id == user_id, ItemLink.item_id == func.any(ids), ItemLink.fetched_at.is_(None),
        or_(ItemLink.title.is_(None), ItemLink.description.is_(None))).order_by(ItemLink.id)) if not on_site(link.domain, SKIP_DOMAINS)]
    batch, changed = links[:FETCH_MAX_LINKS], set()
    for link, meta in zip(batch, _fetch([link.url for link in batch])):
        for column, value, most in (("title", meta.title, TITLE_MAX_CHARS), ("description", meta.description, DESCRIPTION_MAX_CHARS)):
            if value and not getattr(link, column):
                setattr(link, column, value[:most])
                changed.add(link.id)
        link.fetched_at = datetime.now(UTC)
    session.flush()
    refresh_items(session, user_id, sorted({link.item_id for link in batch if link.id in changed}))
    return {"tried": len(batch), "filled": len(changed), "failed": len(batch) - len(changed), "left": len(links) - len(batch)}


def _fetch(urls: list[str]) -> list[enrich.LinkMeta]:
    """Constella's fetcher: https only, public addresses only, one request a second per site. Tests replace this."""
    import asyncio

    return asyncio.run(enrich.fetch_many(urls)) if urls else []


def describe(session: Session, user_id: int, ids: list[int], *, max_usd: float, batch_size: int, dry_run: bool, run=None):
    """One factual line for each item, kept in `items.evidence["describe"]`.
    Returns (constella's DescribeRun, undo batch id or None). A line already
    paid for comes from `enrich_cache`; the text sent never includes the earlier line."""
    items = jev.scored_items(session, user_id, ids)
    if not dry_run:
        jev.check_run_budget(session, user_id, max_usd, run)
    result = llm.describe(session, user_id, items, max_usd=max_usd, dry_run=dry_run, batch_size=batch_size,
                          cache=jev.PostgresEnrichCache(user_id), run_id=run.id if run else None)
    if dry_run or not result.lines:
        return result, None
    rows = session.scalars(select(Item).where(Item.user_id == user_id, Item.id == func.any([int(i) for i in result.lines]))).all()
    before = {"items": [{"id": i.id, "evidence": i.evidence} for i in rows]}
    for row in rows:
        row.evidence = {**(row.evidence or {}), jev.DESCRIBE: result.lines[str(row.id)]}
    return result, save_batch(session, user_id, before)
