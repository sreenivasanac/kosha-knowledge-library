"""What happens to newly captured items without being asked, after the
capture is stored: link previews (kosha.link_previews) and translations
(kosha.translate). One worker thread takes the batches in turn, so two
captures never read the same site or call the model at the same time.
"""
import logging
import queue
import threading
import time

from kosha import llm
from kosha.config import get_settings
from kosha.prefs import load_settings

log = logging.getLogger(__name__)

# The capture's own transaction is still open when its items are queued here:
# the worker waits this long so that it sees them.
SETTLE_S = 5.0
_jobs: "queue.Queue[tuple[float, int, list[int]]]" = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def run(session, user_id: int, item_ids: list[int]) -> None:
    """Both steps for these items, each on its own setting; a failure of one is logged and does not stop the other."""
    from kosha import link_previews, translate

    settings = load_settings(session, user_id)
    for name, enabled, step in (
            ("link previews", settings["link_previews_auto"], lambda: link_previews.fill(session, user_id, item_ids)),
            ("translation", settings["translate_auto"] and llm.has_key(settings["llm_small_model"]),
             lambda: translate.translate(session, user_id, item_ids))):
        if not enabled:
            continue
        try:
            log.info("%s for %s new items of user %s: %s", name, len(item_ids), user_id, step())
        except Exception:  # never the capture's problem
            session.rollback()
            log.exception("%s failed for user %s", name, user_id)


def _work() -> None:
    from kosha.db import SessionLocal

    while True:
        queued_at, user_id, item_ids = _jobs.get()
        time.sleep(max(0.0, queued_at + SETTLE_S - time.monotonic()))
        try:
            with SessionLocal() as session:
                run(session, user_id, item_ids)
        except Exception:
            log.exception("enrich worker")


def auto(user_id: int, item_ids: list[int]) -> None:
    """Queue newly captured items for the worker (never in a demo)."""
    global _worker
    if get_settings().kosha_demo or not item_ids:
        return
    _jobs.put((time.monotonic(), user_id, list(item_ids)))
    # ponytail: a thread in this process; queued batches are lost on a restart (the
    # CLI's `link-previews` and `translate` pick them up). A job table if that matters.
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name="kosha-enrich", daemon=True)
            _worker.start()
