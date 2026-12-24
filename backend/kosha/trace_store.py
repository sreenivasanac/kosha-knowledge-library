"""One step-by-step trace per organization run (constella.trace): a JSONL file and
an HTML page under KOSHA_TRACE_DIR.

A run spans many requests, so its open trace is kept here for the whole
process, opened at the first step and closed when the run is closed or the
server stops. A trace is a record, never a dependency: a full disk or a missing
folder is logged and the step it describes goes on.
"""
import logging
import threading
from pathlib import Path

from constella.trace import RunTrace, writer

from kosha.config import get_settings

# Constella rewrites the page every few seconds at most, and so leaves out the last steps of a run that
# goes quiet. Steps come as fast as an agent sends pipelines, so here each one writes the page.
writer.PAGE_EVERY_S = 0

log = logging.getLogger(__name__)
_open: dict[int, RunTrace] = {}
_lock = threading.Lock()  # the registry, and one writer at a time


def _name(run_id: int) -> str:
    return f"run-{run_id}"


def step(run_id: int, tool: str, reason: str, **details) -> None:
    """Record one step (see RunTrace.step for `counts`, `params`, `item_ids`, `spend`, `snippets`)."""
    try:
        with _lock:
            if run_id not in _open:
                _open[run_id] = RunTrace(get_settings().kosha_trace_dir, _name(run_id))
            _open[run_id].step(tool, reason, **details)
    except Exception:  # whatever went wrong, the paid work this describes is already saved
        log.exception("trace of run %s", run_id)


def close(run_id: int) -> None:
    with _lock:
        trace = _open.pop(run_id, None)
        if trace is None:
            return
        try:
            trace.end()
        except Exception:
            log.exception("closing the trace of run %s", run_id)


def close_all() -> None:
    for run_id in list(_open):
        close(run_id)


def page(run_id: int) -> Path | None:
    """The HTML page of a run's trace, when there is one."""
    found = Path(get_settings().kosha_trace_dir) / _name(run_id) / "trace.html"
    return found if found.is_file() else None
