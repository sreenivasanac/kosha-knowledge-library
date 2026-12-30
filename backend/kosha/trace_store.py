"""One step-by-step trace per organization run (constella.trace): a JSONL file and
an HTML page under KOSHA_TRACE_DIR.

A run spans many requests, so its open trace is kept here for the whole
process, opened at the first step and closed when the run is closed or the
server stops. Constella writes the page every few seconds at most, so of a run
that goes quiet the last steps are only in the log: `page` writes them out for
whoever asks for it. A trace is a record, never a dependency: a full disk or a missing
folder is logged and the step it describes goes on.
"""
import logging
import threading
from pathlib import Path

from constella.trace import RunTrace, write_retrospective_bundle

from kosha.config import get_settings

log = logging.getLogger(__name__)
_open: dict[int, RunTrace] = {}
_lock = threading.Lock()  # the registry, and one writer at a time


def _name(run_id: int) -> str:
    return f"run-{run_id}"


def artifact_dir(run_id: int) -> Path:
    folder = Path(get_settings().kosha_trace_dir) / _name(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _ensure_open(run_id: int) -> RunTrace:
    if run_id not in _open:
        _open[run_id] = RunTrace(get_settings().kosha_trace_dir, _name(run_id))
    return _open[run_id]


def step(run_id: int, tool: str, reason: str, **details) -> None:
    """Record one step (see RunTrace.step for `counts`, `params`, `item_ids`, `spend`, `snippets`)."""
    try:
        with _lock:
            _ensure_open(run_id).step(tool, reason, **details)
    except Exception:  # whatever went wrong, the paid work this describes is already saved
        log.exception("trace of run %s", run_id)


def milestone(run_id: int, phase: str, summary: str, *, metrics: dict | None = None) -> None:
    """Record a Tier-1 Executive Narrative milestone on the run's trace."""
    try:
        with _lock:
            _ensure_open(run_id).milestone(phase, summary, metrics=metrics)
    except Exception:
        log.exception("milestone trace of run %s", run_id)


def retrospective_bundle(run_id: int, extra_sections: dict[str, str] | None = None) -> Path:
    """Write a compact retrospective_bundle.md (~8-15k tokens) for Opus 5.6 whole-run meta-review."""
    folder = artifact_dir(run_id)
    out = folder / "retrospective_bundle.md"
    write_retrospective_bundle(folder / "trace.jsonl", out, extra_sections=extra_sections)
    return out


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


def _page_path(run_id: int) -> Path:
    return Path(get_settings().kosha_trace_dir) / _name(run_id) / "trace.html"


def exists(run_id: int) -> bool:
    return _page_path(run_id).is_file()


def page(run_id: int) -> Path | None:
    """The HTML page of a run's trace with every step so far, when there is one."""
    with _lock:
        if (trace := _open.get(run_id)) is not None:
            try:
                trace._write_page()  # RunTrace has no public call for this
            except Exception:  # the page of some seconds ago is still there
                log.exception("writing the trace page of run %s", run_id)
    return _page_path(run_id) if exists(run_id) else None
