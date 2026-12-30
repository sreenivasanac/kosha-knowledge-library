"""Organization runs: a trial copies the active taxonomy (the same stable ids),
an agent reshapes and fills it without touching what the owner sees, and the
owner promotes it, or not. Promoting and rolling back move one pointer
(`user_active_runs`) and then apply the owner's rulings to the run that became
active, so nothing they filed by hand is lost either way.

A run owns its ledger rows (`meta.run_id`) and can be compared with another.
"""
import hashlib
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from kosha import trace_store
from kosha.config import DEFAULT_DOUBTFUL_BELOW
from kosha.confirm import confirm_ok, confirm_token, digest_of
from kosha.db import lock_tree
from kosha.items_query import state_condition
from kosha.jev import run_budget, run_spend
from kosha.models import Category, Facet, FacetValue, Item, ItemCategory, ItemFacet, MapCoord, OrganizationRun, OwnerFeedback, SpendLedger
from kosha.prefs import load_settings
from kosha.taxonomy_service import (
    TRIAL_STATUSES,
    Loaded,
    TaxonomyError,
    active_run_id,
    decide,
    decisions_version,
    delete_category,
    fork,
    get_run,
    label,
    load,
    pointer,
    project,
    reconcile,
    save_batch,
    snapshot,
    unlabel,
)

VISIBLE = (Item.is_saved, Item.archived_at.is_(None))  # the items every count is about


VALID_GATES = ("gate_1", "gate_2", "gate_3a", "gate_3b", "gate_4")
FEEDBACK_TARGETS = ("ade_steer", "smriti_memory", "playbook")
AGENT_IDLE_SECONDS = 300  # 5 minutes without agent activity -> "Agent Idle" badge


def start(session: Session, user_id: int, name: str, strategy: str, budget_usd: float | None = None, empty: bool = False,
          max_categories: int | None = None, gated: bool = False) -> OrganizationRun:
    """Open a trial run. It starts with the active run's categories and facets
    (nothing filed yet), or with none when `empty`. The budget kept is
    `jev.run_budget`: never None, never over `jev_run_max_budget_usd`."""
    budget_usd = run_budget(load_settings(session, user_id), budget_usd)  # the owner's maximum wins over the agent's wish
    lock_tree(session, user_id)
    active = get_run(session, user_id)
    if max_categories is not None and max_categories < 1:
        raise TaxonomyError("max_categories is at least 1")
    now = datetime.now(UTC)
    run = OrganizationRun(
        user_id=user_id,
        name=name,
        strategy=strategy,
        status="running",
        gated=gated,
        control_state="running",
        last_agent_seen_at=now,
        approved_digests={},
        phase_summary=[],
        max_categories=max_categories or active.max_categories,
        params={"budget_usd": budget_usd, "forked_from": active.id},
    )
    session.add(run)
    session.flush()
    if not empty:
        fork(session, active, run)
    session.commit()
    return run


def _count(session: Session, user_id: int, *where) -> int:
    return session.scalar(select(func.count()).select_from(Item).where(Item.user_id == user_id, *VISIBLE, *where)) or 0


UNSURE = and_(ItemCategory.source == "classifier", ItemCategory.confidence < DEFAULT_DOUBTFUL_BELOW)  # a filing the scorer was not sure of


def doubtful(run_id: int):
    """Items the scorer filed, but not surely."""
    return Item.id.in_(select(ItemCategory.item_id).where(ItemCategory.run_id == run_id, UNSURE))


def status(session: Session, user_id: int, run: OrganizationRun) -> dict:
    """Coverage (share of saved items that are filed), counts and spend.
    `uncached_usd` is what the run's paid calls would have cost with an empty
    cache, so a run that reused another run's answers is not flattered."""
    total = _count(session, user_id)
    placed = _count(session, user_id, state_condition("placed", run.id))
    uncached = session.scalar(select(func.coalesce(func.sum(SpendLedger.meta["uncached_usd"].as_float()), 0.0)).where(
        SpendLedger.user_id == user_id, SpendLedger.meta["run_id"].as_integer() == run.id))
    now = pointer(session, user_id)
    end = run.finished_at or run.promoted_at or datetime.now(UTC)
    return {"run": run.id, "name": run.name, "strategy": run.strategy,
            "status": "active" if run.id == now.active_run_id else "previous" if run.id == now.previous_run_id else run.status,
            "items": total, "placed": placed, "coverage": round(placed / total, 4) if total else 0.0,
            **{state: _count(session, user_id, state_condition(state, run.id)) for state in ("facet_only", "unplaced", "unscored", "skipped")},
            "doubtful": _count(session, user_id, doubtful(run.id)),
            "categories": session.scalar(select(func.count()).select_from(Category).where(Category.run_id == run.id)),
            "spend_usd": round(run_spend(session, user_id, run.id), 6), "uncached_usd": round(float(uncached), 6),
            "budget_usd": (run.params or {}).get("budget_usd"), "minutes": round((end - run.created_at).total_seconds() / 60, 1),
            "control_state": run.control_state, "active_gate": run.active_gate, "gated": bool(run.gated)}


def out(session: Session, user_id: int, run: OrganizationRun) -> dict:
    """One run for the web app: `trial` covers every run that was not promoted yet."""
    s = status(session, user_id, run)
    active = active_run_id(session, user_id)
    return {"id": run.id, "name": run.name, "status": "trial" if s["status"] in TRIAL_STATUSES else s["status"], "created_at": run.created_at,
            "total": s["items"], "placed": s["placed"], "uncategorized": s["unplaced"] + s["unscored"], "doubtful": s["doubtful"],
            "moved": 0 if run.id == active else len(diff(session, user_id, run.id, active)), "spend_usd": s["spend_usd"],
            "has_trace": trace_store.exists(run.id), "control_state": run.control_state, "active_gate": run.active_gate, "gated": bool(run.gated)}


def listed(session: Session, user_id: int) -> list[OrganizationRun]:
    """The active run, the one before it, and every open trial, newest first."""
    now = pointer(session, user_id)
    return list(session.scalars(select(OrganizationRun).where(OrganizationRun.user_id == user_id, or_(
        OrganizationRun.id.in_([i for i in (now.active_run_id, now.previous_run_id) if i]), OrganizationRun.status.in_(TRIAL_STATUSES)))
        .order_by(OrganizationRun.id.desc())))


def _hold_trial(session: Session, user_id: int, run: OrganizationRun) -> None:
    """Take the lock, then check that the run is still an open trial: another request may have promoted or closed it since it was read."""
    lock_tree(session, user_id)
    session.refresh(run)
    if run.status not in TRIAL_STATUSES:
        raise TaxonomyError(f"Run {run.id} is not an open trial", 409)


def close(session: Session, user_id: int, run: OrganizationRun, discard: bool = False) -> dict:
    """An agent has finished a trial: it waits for the owner's review (or is
    thrown away). Its spend is kept on the row and its trace is closed."""
    _hold_trial(session, user_id, run)
    run.status, run.finished_at = "discarded" if discard else "review", datetime.now(UTC)
    result = status(session, user_id, run)
    run.spend_usd = Decimal(str(result["spend_usd"]))
    session.commit()
    trace_store.close(run.id)
    return result


def compare(session: Session, user_id: int, run_ids: list[int]) -> str:
    """The same measures side by side, one column per run."""
    stats = [status(session, user_id, get_run(session, user_id, i)) for i in run_ids]
    rows = ["run", "name", "strategy", "status", "coverage", "placed", "facet_only", "unplaced", "unscored", "doubtful", "categories",
            "spend_usd", "uncached_usd", "minutes"]
    return "\n".join(f"{key}: " + " | ".join(str(s[key]) for s in stats) for key in rows)


# --- What differs between two runs --------------------------------------------
def shared_keys(new: Loaded, old: Loaded) -> dict[int, str]:
    """A key per category row of either run that says "the same category": the
    stable id, or the path when a run was built without forking."""
    keys = {c.id: sid for side in (new, old) for sid, c in side.categories.items()}
    only_old = {old.path(s).casefold(): s for s in old.categories if s not in new.categories}
    for sid, c in new.categories.items():
        if sid not in old.categories and (twin := only_old.get(new.path(sid).casefold())):
            keys[c.id] = twin
    return keys


def _both(session: Session, user_id: int, run_id: int, against_id: int) -> tuple[Loaded, Loaded]:
    return load(session, get_run(session, user_id, run_id)), load(session, get_run(session, user_id, against_id))


def _filed(session: Session, user_id: int, run_id: int) -> dict[int, dict[int, str]]:
    """{item id: {category id: role}}"""
    held: dict[int, dict[int, str]] = {}
    for item_id, category_id, role in session.execute(select(ItemCategory.item_id, ItemCategory.category_id, ItemCategory.role).join(
            Item, Item.id == ItemCategory.item_id).where(ItemCategory.user_id == user_id, ItemCategory.run_id == run_id, *VISIBLE)):
        held.setdefault(item_id, {})[category_id] = role
    return held


def _main_of(filed: dict[int, dict[int, str]]) -> dict[int, int]:
    return {item_id: category_id for item_id, held in filed.items() for category_id, role in held.items() if role == "primary"}


def _main_categories(session: Session, user_id: int, run_id: int) -> dict[int, int]:
    return _main_of(_filed(session, user_id, run_id))


def diff(session: Session, user_id: int, run_id: int, against_id: int) -> dict[int, tuple[str, int | None]]:
    """Every item filed differently: {item id: (what changed, the main category it had)}.
    The main category "moved", was "added" or "removed"; or it is the same and
    the item gained or lost another one ("second")."""
    keys = shared_keys(*_both(session, user_id, run_id, against_id))
    new, old = _filed(session, user_id, run_id), _filed(session, user_id, against_id)
    main, main_before = _main_of(new), _main_of(old)
    changed = {}
    for item_id in new.keys() | old.keys():
        now, before = main.get(item_id), main_before.get(item_id)
        if before is None:
            changed[item_id] = ("added", None)
        elif now is None:
            changed[item_id] = ("removed", before)
        elif keys[now] != keys[before]:
            changed[item_id] = ("moved", before)
        elif {keys[c] for c in new[item_id]} != {keys[c] for c in old[item_id]}:
            changed[item_id] = ("second", before)
    return changed


def arrivals(session: Session, user_id: int, new: Loaded, old: Loaded) -> dict[int, set[int]]:
    """{category id of the new run: the items it holds, itself or inside it, in a
    category they did not have before}. A post that only went deeper into a
    branch arrived in it too: it is what a verdict on the branch is about."""
    keys = shared_keys(new, old)
    had = {item_id: {keys[c] for c in held} for item_id, held in _filed(session, user_id, old.run.id).items()}
    found: dict[int, set[int]] = {c.id: set() for c in new.categories.values()}
    for item_id, held in _filed(session, user_id, new.run.id).items():
        for category_id in held:
            if keys[category_id] not in had.get(item_id, ()):
                for ancestor in str(new.category_by_id[category_id].path).split("."):
                    found[int(ancestor)].add(item_id)
    return found


def arrived_in(session: Session, user_id: int, run_id: int, against_id: int, category_id: int) -> set[int]:
    new, old = _both(session, user_id, run_id, against_id)
    if category_id not in new.category_by_id:
        raise TaxonomyError("No such category in this run", 404)
    return arrivals(session, user_id, new, old)[category_id]


def no_arrival(session: Session, user_id: int, run_id: int, against_id: int) -> set[int]:
    """The items still filed that changed without arriving in any category: they
    lost a second one, or another of theirs became the main one."""
    new, old = _both(session, user_id, run_id, against_id)
    changed = {i for i, (what, _) in diff(session, user_id, run_id, against_id).items() if what != "removed"}
    return changed.difference(*arrivals(session, user_id, new, old).values())


def gains_and_losses(session: Session, user_id: int, run_id: int, against_id: int) -> tuple[dict[int, int], dict[int, int], set[int]]:
    """Per category of the run, its whole branch counted: how many items arrived
    (see `arrivals`), how many left something inside it, and the categories that
    are new. A post that changed places inside the branch is in both numbers."""
    new, old = _both(session, user_id, run_id, against_id)
    keys = shared_keys(new, old)
    gained = {c: len(items) for c, items in arrivals(session, user_id, new, old).items()}
    left = {keys[c]: len(items) for c, items in arrivals(session, user_id, old, new).items()}
    return gained, {c.id: left.get(keys[c.id], 0) for c in new.categories.values()}, {c.id for c in new.categories.values() if keys[c.id] not in left}


# --- Reviewing a trial ----------------------------------------------------------
def review(session: Session, user_id: int, run: OrganizationRun, category_id: int, verdict: str | None, *, to: str = "previous",
           exceptions: dict[int, str] | None = None) -> dict:
    """The owner's word on one category of a trial, with everything inside it.

    Approving accepts what is filed there except `exceptions` ({item id:
    "previous" | "uncategorized"}). Those are rulings: "uncategorized" rules the
    item out of this category; "previous" rules out only what the run added
    there, and pins the item where the library has it now.
    Rejecting takes out what this run put there, in this run only (nothing is
    ruled for later runs), and `to` says whether those items go back to where
    they were. What the library already has there stays, and so do pins."""
    _hold_trial(session, user_id, run)
    loaded, active = load(session, run), load(session, get_run(session, user_id))
    if category_id not in loaded.category_by_id:
        raise TaxonomyError("No such category in this run", 404)
    top = str(loaded.category_by_id[category_id].stable_id)
    branch = loaded.branch(top)
    inside = _in_branch(session, run.id, [loaded.categories[s].id for s in branch])
    exceptions = {} if verdict != "approved" else exceptions or {}
    if set(exceptions) - inside.keys():
        raise TaxonomyError("Some of these posts are no longer in this category. Reload and look again.", 409)
    keys = shared_keys(loaded, active)
    had = _in_branch(session, active.run.id, list(active.category_by_id))
    arrived = {i: new for i, held in inside.items() if (new := [s for s in held if keys[loaded.categories[s].id] not in had.get(i, ())])}
    moving = exceptions if verdict == "approved" else dict.fromkeys(arrived, to) if verdict == "rejected" else {}
    # Only an exception can take out what the library has there as well, and only when it is sent out of every category.
    out_of = {i: inside[i] if verdict == "approved" and where == "uncategorized" else arrived.get(i, []) for i, where in moving.items()}
    marks = (run.params or {}).get("review", {})
    ruled = verdict == "approved" and bool(moving)  # a ruling shows in the library too; anything else changes this run only
    before = {**snapshot(session, user_id, list(moving), [run.id, active.run.id] if ruled else [run.id], rulings=ruled), "review": marks}
    # Where each item goes back to: its main category in the library, when this run has it and that is not where it is now.
    main, here = _main_categories(session, user_id, active.run.id), {keys[c.id]: s for s, c in loaded.categories.items()}
    home = {i: here.get(keys[main[i]]) for i, where in moving.items() if where == "previous" and i in main}
    home = {i: s for i, s in home.items() if s and s not in out_of[i]}
    if ruled:
        for item_id in moving:
            for stable_id in out_of[item_id]:
                decide(session, user_id, [item_id], loaded, kind="category", decision="rejected", stable_id=stable_id)
        for stable_id in set(home.values()):
            decide(session, user_id, [i for i, s in home.items() if s == stable_id], loaded, kind="category", stable_id=stable_id, role="primary")
        for side in (loaded, active):
            reconcile(session, side, list(moving))
    elif moving:
        for stable_id in branch:
            unlabel(session, loaded, [i for i, held in out_of.items() if stable_id in held], stable_id)
        label(session, loaded, [(i, s, "primary", None) for i, s in home.items()])
    run.params = {**(run.params or {}), "review": {**{k: v for k, v in marks.items() if k not in branch}, **(dict.fromkeys(branch, verdict) if verdict else {})}}
    batch = save_batch(session, user_id, before)
    session.commit()
    return {"undo_batch_id": batch, "moved_back": len(home), "uncategorized": sum(1 for i, held in out_of.items() if held and i not in home)}


def _in_branch(session: Session, run_id: int, category_ids: list[int]) -> dict[int, list[str]]:
    """{item id: stable ids of the categories among these that hold it}"""
    held: dict[int, list[str]] = {}
    for item_id, stable_id in session.execute(select(ItemCategory.item_id, Category.stable_id).join(Category, Category.id == ItemCategory.category_id)
                                              .where(ItemCategory.run_id == run_id, ItemCategory.category_id == func.any(category_ids))):
        held.setdefault(item_id, []).append(str(stable_id))
    return held


def _drop_rejected(session: Session, loaded: Loaded, active: Loaded) -> Loaded:
    """Categories this trial invented and the owner rejected do not enter the library, unless something is still filed there."""
    marks = (loaded.run.params or {}).get("review", {})
    new = [s for s in loaded.categories if marks.get(s) == "rejected" and s not in active.categories]
    held = {str(s) for s in session.scalars(select(Category.stable_id).join(ItemCategory, ItemCategory.category_id == Category.id)
                                            .where(Category.run_id == loaded.run.id))}
    kept = {a for s in loaded.categories if s in held or s not in new for a in (s, *loaded.core.tree.ancestors_of(s))}
    for stable_id in reversed(new):  # the deepest first
        if stable_id not in kept:
            delete_category(session, loaded.run, loaded.categories[stable_id].id)
    return load(session, loaded.run)


# --- Promote and roll back ------------------------------------------------------
def _taxonomy_digest(loaded: Loaded) -> str:
    return hashlib.sha256(repr((loaded.core.tree.categories, loaded.core.facets, loaded.core.retired)).encode()).hexdigest()


def _assignment_digest(session: Session, run_id: int) -> str:
    """What is filed where in a whole run, as one value."""
    parts = []
    for model, columns in ((ItemCategory, (ItemCategory.item_id, ItemCategory.category_id, ItemCategory.role, ItemCategory.source)),
                           (ItemFacet, (ItemFacet.item_id, ItemFacet.facet_value_id, ItemFacet.source))):
        rows = session.execute(select(*columns).where(model.run_id == run_id).order_by(*columns)).all()
        parts.append(hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest())
    return "|".join(parts)


def _switch(session: Session, user_id: int, target: OrganizationRun, action: str, confirm: str | None) -> dict:
    """Make `target` the active run. Always a preview first: its token is bound
    to both runs and what is filed in each, to the target's taxonomy, and to
    the owner's rulings, so what is applied is what was shown."""
    lock_tree(session, user_id)
    now = pointer(session, user_id)
    active = now.active_run_id
    loaded = load(session, target)
    digest = digest_of(action, active, target.id, _taxonomy_digest(loaded), _assignment_digest(session, target.id), _assignment_digest(session, active),
                       decisions_version(session, user_id))
    confirmed = confirm_ok(user_id, digest, confirm)
    if confirm and not confirmed:
        raise TaxonomyError("The library or this run changed since the preview. Look at the new numbers and confirm again.", 409)
    before = _main_categories(session, user_id, target.id)
    savepoint = session.begin_nested()
    if action == "promote":
        loaded = _drop_rejected(session, loaded, load(session, get_run(session, user_id, active)))
    missing = project(session, loaded)
    changed = [kind for kind, _ in diff(session, user_id, target.id, active).values()]
    after = _main_categories(session, user_id, target.id)
    pinned = set(session.scalars(select(ItemCategory.item_id).where(ItemCategory.run_id == target.id, ItemCategory.source == "human")))
    result = {"run": target.id, "applied": confirmed, "moved": changed.count("moved"), "newly_placed": changed.count("added"),
              "no_longer_placed": changed.count("removed"), "second_changed": changed.count("second"), "decisions_kept": len(pinned),
              "decisions_changed": sum(before.get(i) != after.get(i) for i in before.keys() | after.keys()), "missing_targets": missing}
    if not confirmed:
        savepoint.rollback()
        session.rollback()  # and the tree lock goes
        return {**result, "confirm_token": confirm_token(user_id, digest)}
    savepoint.commit()
    if now.previous_run_id not in (None, target.id):
        get_run(session, user_id, now.previous_run_id).status = "archived"
    target.status, target.promoted_at = "promoted", datetime.now(UTC)
    now.previous_run_id, now.active_run_id = active, target.id
    if action == "promote":  # the owner took the run as a whole: what an agent had proposed in it is accepted
        for model in (Category, Facet, FacetValue):
            session.execute(update(model).where(model.run_id == target.id, model.status == "proposed").values(status="approved"))
    session.commit()
    return result


def promote(session: Session, user_id: int, run: OrganizationRun, confirm: str | None = None) -> dict:
    """Show a trial run as the library, with the owner's rulings applied to it."""
    _hold_trial(session, user_id, run)
    result = _switch(session, user_id, run, "promote", confirm)
    if result["applied"]:
        trace_store.close(run.id)
    return result


def rollback(session: Session, user_id: int, confirm: str | None = None) -> dict:
    """Back to the run before this one, with every ruling the owner made since. Doing it again returns."""
    previous = pointer(session, user_id).previous_run_id
    if previous is None:
        raise TaxonomyError("There is no earlier run to go back to", 409)
    return _switch(session, user_id, get_run(session, user_id, previous), "rollback", confirm)


# --- Live Control Plane, Server-Enforced Gates & Durable Feedback (v15.2) ---
def _current_digests(session: Session, run: OrganizationRun) -> dict[str, str]:
    loaded = load(session, run)
    return {
        "taxonomy_digest": _taxonomy_digest(loaded),
        "assignment_digest": _assignment_digest(session, run.id),
        "prompt_digest": str((run.params or {}).get("latest_prompt_hash") or ""),
    }


def open_gate(session: Session, user_id: int, run: OrganizationRun, gate: str, summary: str) -> dict:
    """Transition a trial run into ``awaiting_gate`` and snapshot current digests."""
    if gate not in VALID_GATES:
        raise TaxonomyError(f"Unknown gate {gate!r}; expected one of {', '.join(VALID_GATES)}", 422)
    _hold_trial(session, user_id, run)
    if run.control_state in ("pause_requested", "pausing", "paused", "stop_requested", "stopped"):
        raise TaxonomyError(f"Run {run.id} is halted ({run.control_state}); wait for owner resume before opening {gate}", 409)
    now = datetime.now(UTC)
    digests = _current_digests(session, run)
    run.control_state = "awaiting_gate"
    run.active_gate = gate
    run.last_agent_seen_at = now
    entry = {"at": now.isoformat(), "phase": gate, "kind": "gate_opened", "summary": summary.strip(), "digests": digests}
    run.phase_summary = [*(run.phase_summary or []), entry]
    session.commit()
    trace_store.milestone(run.id, f"Gate {gate}", summary.strip())
    return {"run": run.id, "control_state": run.control_state, "active_gate": gate, **digests}


def decide_gate(session: Session, user_id: int, run: OrganizationRun, gate: str, *, decision: str = "approve",
                body: str | None = None, targets: list[str] | None = None) -> dict:
    """Web-session-only gate approval or revision request, bound to current tree/prompt/assignment digests."""
    if gate not in VALID_GATES:
        raise TaxonomyError(f"Unknown gate {gate!r}", 422)
    _hold_trial(session, user_id, run)
    if run.control_state != "awaiting_gate" or run.active_gate != gate:
        raise TaxonomyError(f"Run {run.id} is not awaiting decision on {gate} (state={run.control_state}, active_gate={run.active_gate})", 409)
    now = datetime.now(UTC)
    digests = _current_digests(session, run)
    # Verify taxonomy did not drift after open_gate snapshotted what the owner reviewed
    opened = next((e for e in reversed(run.phase_summary or []) if e.get("kind") == "gate_opened" and e.get("phase") == gate), None)
    if decision == "approve" and opened and isinstance(opened.get("digests"), dict):
        if opened["digests"].get("taxonomy_digest") and opened["digests"]["taxonomy_digest"] != digests["taxonomy_digest"]:
            raise TaxonomyError("The taxonomy changed after this gate was opened; reopen the gate before approving", 409)
    approved = dict(run.approved_digests or {})
    if decision == "approve":
        approved[gate] = {**digests, "approved_at": now.isoformat()}
    else:
        approved.pop(gate, None)
    run.approved_digests = approved
    run.control_state = "running"
    run.active_gate = None
    entry = {"at": now.isoformat(), "phase": gate, "kind": f"gate_{decision}", "summary": (body or decision).strip()}
    run.phase_summary = [*(run.phase_summary or []), entry]
    feedback_id = None
    if body and body.strip():
        fb = OwnerFeedback(
            user_id=user_id,
            run_id=run.id,
            body=body.strip(),
            targets=list(dict.fromkeys(targets or ["ade_steer"])),
            context_ref={"kind": "gate", "id": gate, "decision": decision},
            status="queued",
        )
        session.add(fb)
        session.flush()
        feedback_id = fb.id
    session.commit()
    return {"run": run.id, "gate": gate, "decision": decision, "control_state": run.control_state,
            "approved_digests": run.approved_digests, "feedback_id": feedback_id}


def set_control_state(session: Session, user_id: int, run: OrganizationRun, action: str) -> dict:
    """Web-session-only Pause / Resume / Stop transition (preserves pending active_gate)."""
    _hold_trial(session, user_id, run)
    if action == "pause":
        if run.control_state == "awaiting_gate":
            raise TaxonomyError(f"Run {run.id} is already paused awaiting {run.active_gate}", 409)
        run.control_state = "pause_requested" if run.control_state == "running" else "paused"
    elif action == "resume":
        if run.control_state == "awaiting_gate" or run.active_gate is not None:
            run.control_state = "awaiting_gate"
            session.commit()
            raise TaxonomyError(f"Run {run.id} is awaiting approval on {run.active_gate}; approve the gate instead", 409)
        run.control_state = "running"
    elif action == "stop":
        run.control_state = "stop_requested" if run.control_state == "running" else "stopped"
    else:
        raise TaxonomyError(f"Unknown control action {action!r}", 422)
    session.commit()
    return {"run": run.id, "control_state": run.control_state, "active_gate": run.active_gate}


def record_milestone(session: Session, user_id: int, run: OrganizationRun, phase: str, summary: str,
                     metrics: dict | None = None) -> dict:
    """Append an Executive Narrative milestone and touch ``last_agent_seen_at``."""
    _hold_trial(session, user_id, run)
    now = datetime.now(UTC)
    run.last_agent_seen_at = now
    entry = {"at": now.isoformat(), "phase": phase.strip(), "kind": "milestone", "summary": summary.strip(), "metrics": metrics or {}}
    run.phase_summary = [*(run.phase_summary or []), entry]
    session.commit()
    trace_store.milestone(run.id, phase.strip(), summary.strip(), metrics=metrics)
    return entry


def add_feedback(session: Session, user_id: int, run: OrganizationRun, body: str,
                 targets: list[str] | None = None, context_ref: dict | None = None) -> dict:
    """Append one durable owner_feedback row (Steer composer rail or inline item/folder comment)."""
    clean_targets = [t for t in dict.fromkeys(targets or ["ade_steer"]) if t in FEEDBACK_TARGETS] or ["ade_steer"]
    row = OwnerFeedback(
        user_id=user_id,
        run_id=run.id,
        body=body.strip(),
        targets=clean_targets,
        context_ref=context_ref,
        status="queued",
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _feedback_out(row)


def _feedback_out(row: OwnerFeedback) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "revision": row.revision,
        "body": row.body,
        "targets": list(row.targets or ["ade_steer"]),
        "context_ref": row.context_ref,
        "status": row.status,
        "receipts": row.receipts or {},
        "created_at": row.created_at,
        "acknowledged_at": row.acknowledged_at,
    }


def pending_feedback(session: Session, user_id: int, run_id: int) -> list[dict]:
    """Return queued owner_feedback rows WITHOUT mutating status (agent must ack explicitly by ID)."""
    rows = session.scalars(
        select(OwnerFeedback)
        .where(OwnerFeedback.user_id == user_id, OwnerFeedback.run_id == run_id, OwnerFeedback.status == "queued")
        .order_by(OwnerFeedback.id)
    ).all()
    return [_feedback_out(r) for r in rows]


def ack_feedback(session: Session, user_id: int, run: OrganizationRun, ids: list[int],
                 receipts: dict | None = None) -> list[dict]:
    """Mark specific owner_feedback IDs acknowledged with per-destination receipts."""
    if not ids:
        return []
    now = datetime.now(UTC)
    rows = session.scalars(
        select(OwnerFeedback).where(
            OwnerFeedback.user_id == user_id,
            OwnerFeedback.run_id == run.id,
            OwnerFeedback.id == func.any(ids),
        )
    ).all()
    receipts_map = receipts or {}
    for r in rows:
        per_row = receipts_map.get(str(r.id)) if isinstance(receipts_map.get(str(r.id)), dict) else receipts_map
        merged = {**(r.receipts or {}), **per_row}
        r.receipts = merged
        required = list(r.targets or ["ade_steer"])
        if all(t in merged for t in required):
            r.status = "acknowledged"
            r.acknowledged_at = now
    run.last_agent_seen_at = now
    session.commit()
    return [_feedback_out(r) for r in rows]


def check_control(session: Session, user_id: int, run: OrganizationRun) -> tuple[str | None, list[dict]]:
    """Call-entry control check: updates ``last_agent_seen_at`` without holding a long run-row lock,
    transitions ``pause_requested``->``paused`` and ``stop_requested``->``stopped``, and returns
    ``(halt_banner_or_None, queued_feedback_rows)``."""
    session.refresh(run)
    now = datetime.now(UTC)
    banner: str | None = None
    next_state: str | None = None
    if run.control_state in ("pause_requested", "pausing", "paused"):
        if run.control_state != "paused":
            next_state = "paused"
        banner = f"CONTROL: PAUSED (run={run.id}). Stop issuing writes/System-1 calls, share the Kosha /runs/{run.id} URL, and end your turn cleanly."
    elif run.control_state in ("stop_requested", "stopped"):
        if run.control_state != "stopped":
            next_state = "stopped"
        banner = f"CONTROL: STOPPED (run={run.id}). Save/summarize progress and exit cleanly; cached answers remain in score_cache."
    elif run.control_state == "awaiting_gate":
        banner = f"CONTROL: AWAITING_GATE ({run.active_gate}, run={run.id}). Wait for owner approval in Kosha /runs/{run.id} and end your turn cleanly."
    # Update heartbeat (and any halt transition) in a short committed transaction so the run row lock
    # is never held while a pipeline waits for lock_tree (prevents deadlock with Pause/Stop).
    run.last_agent_seen_at = now
    if next_state is not None:
        run.control_state = next_state
    session.commit()
    return banner, pending_feedback(session, user_id, run.id)


def gate_approved_for_apply(session: Session, run: OrganizationRun) -> bool:
    """For ``gated=true`` runs, bulk ``score_labels ... apply`` requires Gate 3a or Gate 3b approval
    matching the current taxonomy digest (and prompt digest when recorded)."""
    if not run.gated:
        return True
    approved = run.approved_digests or {}
    current_tree = _taxonomy_digest(load(session, run))
    current_prompt = str((run.params or {}).get("latest_prompt_hash") or "")
    for gate in ("gate_3b", "gate_3a"):
        record = approved.get(gate)
        if not isinstance(record, dict) or record.get("taxonomy_digest") != current_tree:
            continue
        approved_prompt = str(record.get("prompt_digest") or "")
        if current_prompt and approved_prompt and approved_prompt != current_prompt:
            continue
        return True
    return False


def live_state(session: Session, user_id: int, run: OrganizationRun) -> dict:
    """Payload for ``GET /api/runs/{id}/live`` powering the lean Phase 2B.1 cockpit."""
    s = status(session, user_id, run)
    now = datetime.now(UTC)
    idle = bool(run.last_agent_seen_at and (now - run.last_agent_seen_at).total_seconds() > AGENT_IDLE_SECONDS
                and run.control_state == "running" and run.status == "running")
    feedback_rows = session.scalars(
        select(OwnerFeedback).where(OwnerFeedback.user_id == user_id, OwnerFeedback.run_id == run.id).order_by(OwnerFeedback.id.desc()).limit(100)
    ).all()
    maps = session.scalars(
        select(MapCoord).where(MapCoord.user_id == user_id, or_(MapCoord.run_id == run.id, MapCoord.run_id.is_(None)))
        .order_by(MapCoord.created_at.desc()).limit(10)
    ).all()
    map_list = [
        {
            "map_id": m.map_id,
            "embedding_rev": m.embedding_rev,
            "points": len(m.coords or []),
            "created_at": m.created_at,
            "png_url": f"/api/runs/{run.id}/maps/{m.map_id}.png" if (m.params or {}).get("png_path") else None,
            "overlay_png_url": f"/api/runs/{run.id}/maps/{m.map_id}_overlay.png" if (m.params or {}).get("overlay_png_path") else None,
            "html_url": f"/api/runs/{run.id}/maps/{m.map_id}.html" if (m.params or {}).get("html_path") else None,
        }
        for m in maps
    ]
    return {
        **s,
        "last_agent_seen_at": run.last_agent_seen_at,
        "agent_idle": idle,
        "approved_digests": run.approved_digests or {},
        "phase_summary": list(run.phase_summary or []),
        "feedback": [_feedback_out(r) for r in feedback_rows],
        "maps": map_list,
        "latest_prompt_preview": (run.params or {}).get("latest_prompt_preview"),
        "has_trace": trace_store.exists(run.id),
    }
