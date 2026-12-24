"""Link previews: the title, description and image of a linked page, read
from the page's own head (Open Graph tags, <title>, meta description) and
kept on `item_links`. No model is involved. A link that the post's card
already described is left alone; each link is tried once (`fetched_at`).
"""
import logging
import time
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from kosha.add_item import PAGE_TIMEOUT_S, fetch_page_meta
from kosha.config import APP_NAME
from kosha.models import Item, ItemLink
from kosha.summaries import refresh_items

log = logging.getLogger(__name__)

# --- Tunables ---------------------------------------------------------------
# Pages that only show a sign-in wall or need JavaScript: nothing to read in their head.
SKIP_DOMAINS = ("x.com", "twitter.com", "t.co", "linkedin.com", "lnkd.in")
YOUTUBE_DOMAINS = ("youtube.com", "youtu.be")
# From a server in the EU a YouTube watch page redirects to a consent page; oEmbed answers without one.
YOUTUBE_OEMBED = "https://www.youtube.com/oembed?format=json&url="
TITLE_MAX_CHARS = 300
DESCRIPTION_MAX_CHARS = 500
DOMAIN_GAP_S = 1.0  # at least this long between two requests to the same site
COMMIT_EVERY = 20  # links; a stopped run keeps what it has done


def on_site(domain: str | None, sites: tuple[str, ...]) -> bool:
    return bool(domain) and any(domain == site or domain.endswith("." + site) for site in sites)


def preview(url: str, domain: str | None, client: httpx.Client) -> dict:
    """`{title, description, image}` of one page; empty when it cannot be read. Never raises."""
    if url.startswith("http://"):  # old links are often written without the s; plain http is never fetched
        url = "https://" + url[len("http://"):]
    if on_site(domain, YOUTUBE_DOMAINS):
        try:
            response = client.get(YOUTUBE_OEMBED + quote(url, safe=""))
            data = response.json() if response.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return {}
        author = data.get("author_name")
        return {"title": data.get("title"), "description": f"YouTube video by {author}" if author else None,
                "image": data.get("thumbnail_url")}
    if on_site(domain, ("arxiv.org",)):  # the PDF has no head; the abstract page does
        url = url.replace("/pdf/", "/abs/").removesuffix(".pdf")
    return fetch_page_meta(url, client)


def fill(session: Session, user_id: int, item_ids: list[int] | None = None, limit: int | None = None) -> dict:
    """Read the page of every link of this user (or of `item_ids`) that has
    no title or no description and was not tried before, and fill what is
    missing. Commits as it goes. Returns {tried, filled, failed}."""
    query = select(ItemLink).join(Item, Item.id == ItemLink.item_id).where(
        Item.user_id == user_id, ItemLink.fetched_at.is_(None),
        or_(ItemLink.title.is_(None), ItemLink.description.is_(None))).order_by(ItemLink.id)
    if item_ids is not None:
        query = query.where(ItemLink.item_id.in_(item_ids))
    links = [link for link in session.scalars(query) if not on_site(link.domain, SKIP_DOMAINS)][:limit]
    counts = {"tried": 0, "filled": 0, "failed": 0}
    last_request: dict[str | None, float] = {}
    changed: list[int] = []

    def save():
        refresh_items(session, user_id, changed)
        session.commit()  # also the `fetched_at` of links that gave nothing
        changed.clear()

    with httpx.Client(timeout=PAGE_TIMEOUT_S, headers={"User-Agent": f"{APP_NAME}/1.0"}) as client:
        for link in links:
            time.sleep(max(0.0, last_request.get(link.domain, 0) + DOMAIN_GAP_S - time.monotonic()))
            meta = preview(link.url, link.domain, client)
            last_request[link.domain] = time.monotonic()
            filled = False
            for column, value, most in (("title", meta.get("title"), TITLE_MAX_CHARS),
                                        ("description", meta.get("description"), DESCRIPTION_MAX_CHARS),
                                        ("image_url", meta.get("image"), None)):
                if value and not getattr(link, column):
                    setattr(link, column, value[:most])
                    filled = True
            link.fetched_at = datetime.now(UTC)
            counts["tried"] += 1
            counts["filled" if filled else "failed"] += 1
            if filled:
                changed.append(link.item_id)
            if counts["tried"] % COMMIT_EVERY == 0:
                save()
    save()
    return counts
