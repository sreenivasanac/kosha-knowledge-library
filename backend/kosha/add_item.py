"""Add one item by hand or by an agent: a URL or a piece of text, source `web`.

A URL's title and description are read from the page itself under the same
rules as media downloads (kosha/media.py): https only, redirects followed by
hand so every hop is checked, a size cap and a timeout. Any public host is
allowed here, so each hop must also resolve to a public address.
"""
import hashlib
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from kosha.config import APP_NAME, MEDIA_MAX_REDIRECTS
from kosha.ingest import upsert_result
from kosha.models import Item
from kosha.parsers.common import ParsedItem, ParseResult, domain_of
from kosha.search.index import reindex
from kosha.summaries import summarize

PAGE_MAX_BYTES = 1024 * 1024  # the <head> is all that is read
PAGE_TIMEOUT_S = 15
TEXT_MAX_CHARS = 500  # of a title or description
IMAGE_URL_MAX_CHARS = 2000
# What a bot check or an error page calls itself (lower case, matched at the start): not the page's title.
BLOCKED_TITLES = ("client challenge", "just a moment", "attention required", "access denied", "403 forbidden",
                  "404", "page not found", "not found", "are you a robot", "security check", "before you continue",
                  "sign in", "log in", "login", "redirecting")
SOURCE = "web"


def public_https(url: str) -> bool:
    """https, and a host that resolves only to public addresses (no loopback,
    private, link-local or reserved ranges)."""
    try:  # ValueError: an address that cannot be parsed (a port out of range, unmatched brackets)
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, ValueError):
        return False
    # ponytail: checked at lookup time, and httpx resolves again when it connects; a
    # host that flips its DNS between the two gets through. Pin the address if this
    # ever serves untrusted callers.
    return all(ipaddress.ip_address(info[4][0]).is_global for info in infos)


def fetch_page_meta(url: str, client: httpx.Client | None = None) -> dict:
    """`{title, description, image}` from the page's head; empty when the page cannot
    be read safely. Never raises: the item is saved either way."""
    own = client is None
    client = client or httpx.Client(timeout=PAGE_TIMEOUT_S, headers={"User-Agent": f"{APP_NAME}/1.0"})
    try:
        for _ in range(MEDIA_MAX_REDIRECTS + 1):
            if not public_https(url):
                return {}
            with client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                if response.status_code != 200 or "html" not in response.headers.get("content-type", ""):
                    return {}
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) >= PAGE_MAX_BYTES:
                        break
            page = body[:PAGE_MAX_BYTES].decode(response.encoding or "utf-8", errors="replace")
            return page_meta(page, url)
        return {}
    except (httpx.HTTPError, OSError):
        return {}
    finally:
        if own:
            client.close()


class _Head(HTMLParser):
    """Collects <title> and the <meta property|name=… content=…> tags of a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title, self._in_title = "", False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = not self.title
        elif tag == "meta":
            found = dict(attrs)
            name, content = (found.get("property") or found.get("name") or "").lower(), found.get("content")
            if name and content:
                self.meta.setdefault(name, content)  # the first of a kind wins

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _clean(value: str | None, max_chars: int = TEXT_MAX_CHARS) -> str | None:
    return " ".join((value or "").split())[:max_chars] or None


def page_meta(page: str, url: str) -> dict:
    """`{title, description, image}` from a page's HTML. A title that is only
    a bot check's notice counts as none."""
    head = _Head()
    try:
        head.feed(page)
    except Exception:  # broken markup: keep what was read up to there
        pass
    title = _clean(head.meta.get("og:title")) or _clean(head.title)
    if title and title.lower().startswith(BLOCKED_TITLES):
        return {}
    try:  # the address is taken whole (a signed one is long); one that cannot be parsed is dropped
        image = urljoin(url, _clean(head.meta.get("og:image"), IMAGE_URL_MAX_CHARS) or "")
        image = image if image != url and urlparse(image).scheme == "https" else None
    except ValueError:
        image = None
    return {"title": title, "description": _clean(head.meta.get("og:description")) or _clean(head.meta.get("description")),
            "image": image}


def add_item(session: Session, user_id: int, url: str | None = None, text: str | None = None,
             title: str | None = None, note: str | None = None) -> tuple[Item, bool]:
    """Save a URL or a text as an item. The same URL (or the same text) is
    one item: adding it again returns the item already held. Returns (item,
    whether it is new). Commits."""
    url, text = (url or "").strip() or None, (text or "").strip() or None
    if not url and not text:
        raise ValueError("Give a url or some text")
    if url and urlparse(url).scheme not in ("http", "https"):
        raise ValueError("The url must start with http:// or https://")
    meta = fetch_page_meta(url) if url else {}
    title = title or meta.get("title")
    body = "\n\n".join(p for p in (text, meta.get("description") if not text else None) if p) or None
    source_id = hashlib.sha256((url or text).encode()).hexdigest()[:32]
    parsed = ParsedItem(
        source=SOURCE, source_id=source_id, fields={"url": url, "title": title, "body": body},
        content_types=["link"] if url else ["text"],
        links=[{"url": url, "domain": domain_of(url), "title": meta.get("title"), "description": meta.get("description"),
                "position": 0}] if url else [])
    counts = upsert_result(session, user_id, ParseResult(items=[parsed]))
    item = session.scalar(select(Item).where(Item.user_id == user_id, Item.source == SOURCE, Item.source_id == source_id))
    if item is None:
        raise ValueError("This item was deleted before; Kosha does not bring deleted items back")
    if note:
        item.note = note
        reindex(session, [item.id])  # the note is searchable
    session.commit()
    summarize(session, user_id)  # rule-built, free; the embedding comes with `jobs embed`
    return item, bool(counts.new)
