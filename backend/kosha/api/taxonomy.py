"""Categories, facets, the owner's rulings and organization runs over REST.
The rules live in `kosha.taxonomy_service` and `kosha.runs`; these routes find
the rows, commit, and shape the answers. What comes in here is the owner's hand
(source "human"); agents write through MCP."""
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from kosha import runs, trace_store
from kosha import taxonomy_service as taxonomy
from kosha.api.items import get_item
from kosha.auth import current_user, session_user
from kosha.config import get_settings
from kosha.db import get_session, lock_tree
from kosha.items_query import state_condition
from kosha.models import Category, FacetValue, HumanDecision, IntentQuestion, Item, ItemCategory, ItemFacet, MapCoord, OrganizationRun, User
from kosha.schemas import (
    BulkOut,
    CategoryIn,
    CategoryMerge,
    CategoryMove,
    CategoryPatch,
    DecisionIn,
    FacetIn,
    FacetPatch,
    FacetValueIn,
    FilingIn,
    GateDecisionIn,
    OwnerFeedbackIn,
    ReviewIn,
    RunControlIn,
    RunSwitch,
    TaxonomyOut,
)

router = APIRouter(tags=["taxonomy"])


def category_tree(session: Session, user_id: int, loaded: taxonomy.Loaded, against: int | None = None) -> list[dict]:
    """The categories as nested nodes with item counts (an item in two
    categories of one branch counts once there). With `against`, what each
    gains and loses compared with that run, and how many doubtful items it holds."""
    held: dict[int, set[int]] = defaultdict(set)
    unsure: dict[int, set[int]] = defaultdict(set)
    for category_id, item_id, is_unsure in session.execute(select(ItemCategory.category_id, ItemCategory.item_id, runs.UNSURE).join(
            Item, Item.id == ItemCategory.item_id).where(ItemCategory.run_id == loaded.run.id, Item.user_id == user_id, *runs.VISIBLE)):
        held[category_id].add(item_id)
        if is_unsure:
            unsure[category_id].add(item_id)
    inside: dict[int, set[int]] = defaultdict(set)
    doubtful: dict[int, set[int]] = defaultdict(set)
    for c in loaded.categories.values():
        for ancestor in str(c.path).split("."):
            inside[int(ancestor)] |= held[c.id]
            doubtful[int(ancestor)] |= unsure[c.id]
    compared = runs.gains_and_losses(session, user_id, loaded.run.id, against) if against else None
    marks = (loaded.run.params or {}).get("review", {})
    nodes, roots = {}, []
    for stable_id, c in loaded.categories.items():  # parents first
        node = {"id": c.id, "stable_id": stable_id, "parent_id": c.parent_id, "name": c.name, "slug": c.slug, "description": c.description,
                "scorable": c.scorable, "status": c.status, "origin": c.origin, "color": c.color, "count": len(inside[c.id]),
                "own_count": len(held[c.id]), "children": []}
        if compared:
            gained, lost, fresh = compared
            node |= {"gained": gained[c.id], "lost": lost[c.id], "doubtful": len(doubtful[c.id]), "is_new": c.id in fresh, "review": marks.get(stable_id)}
        nodes[c.id] = node
        (nodes[c.parent_id]["children"] if c.parent_id else roots).append(node)
    return roots


def facet_list(session: Session, user_id: int, loaded: taxonomy.Loaded) -> list[dict]:
    counts = dict(session.execute(select(ItemFacet.facet_value_id, func.count()).join(Item, Item.id == ItemFacet.item_id).where(
        ItemFacet.run_id == loaded.run.id, Item.user_id == user_id, *runs.VISIBLE).group_by(ItemFacet.facet_value_id)).all())
    values = defaultdict(list)
    for stable_id, v in loaded.values.items():
        values[v.facet_id].append({"id": v.id, "stable_id": stable_id, "slug": v.slug, "name": v.name, "description": v.description,
                                   "scorable": v.scorable, "count": counts.get(v.id, 0)})
    return [{"id": f.id, "stable_id": stable_id, "slug": f.slug, "name": f.name, "description": f.description, "selection": f.selection,
             "values": values[f.id]} for stable_id, f in loaded.facets.items()]


@router.get("/taxonomy", response_model=TaxonomyOut)
def get_taxonomy(run_id: int | None = None, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """The categories and facets of the active run, or of `run_id`, with counts.
    A run that is not active also says how each category differs from now."""
    now = taxonomy.pointer(session, user.id)
    loaded = taxonomy.load(session, taxonomy.get_run(session, user.id, run_id))
    run = loaded.run

    def count(*where) -> int:
        return session.scalar(select(func.count()).select_from(Item).where(Item.user_id == user.id, *runs.VISIBLE, *where))

    unplaced, unscored = count(state_condition("unplaced", run.id)), count(state_condition("unscored", run.id))
    return {"run_id": run.id, "active_run_id": now.active_run_id, "previous_run_id": now.previous_run_id, "max_categories": run.max_categories,
            "categories": category_tree(session, user.id, loaded, now.active_run_id if run.id != now.active_run_id else None),
            "facets": facet_list(session, user.id, loaded), "uncategorized_count": unplaced + unscored, "unplaced_count": unplaced,
            "unscored_count": unscored, "doubtful_count": count(runs.doubtful(run.id)),
            "open_questions_count": session.scalar(select(func.count()).select_from(IntentQuestion).where(
                IntentQuestion.user_id == user.id, IntentQuestion.status == "open"))}


# --- Categories -------------------------------------------------------------
# Every change goes to the active run, unless `run_id` names a trial.
def editable(session: Session, user: User, run_id: int | None) -> OrganizationRun:
    """The run to change. Takes the lock first, so that it cannot be put away between this check and the change."""
    lock_tree(session, user.id)
    run = taxonomy.get_run(session, user.id, run_id)
    if run.id != taxonomy.active_run_id(session, user.id) and run.status not in taxonomy.TRIAL_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only the active run and open trials can be changed")
    return run


def _category_out(c: Category) -> dict:
    return {"id": c.id, "stable_id": str(c.stable_id), "parent_id": c.parent_id, "name": c.name, "description": c.description,
            "scorable": c.scorable, "color": c.color}


@router.post("/taxonomy/categories", status_code=status.HTTP_201_CREATED)
def create_category(body: CategoryIn, run_id: int | None = None, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    row = taxonomy.create_category(session, editable(session, user, run_id), body.name, body.description, parent_id=body.parent_id,
                                   scorable=body.scorable, color=body.color)
    session.commit()
    return _category_out(row)


@router.patch("/taxonomy/categories/{category_id}")
def update_category(category_id: int, body: CategoryPatch, run_id: int | None = None, user: User = Depends(current_user),
                    session: Session = Depends(get_session)) -> dict:
    """Rename, describe, recolour, make it a container (`scorable: false`), or move it (`parent_id`, null for the top level)."""
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k in ("parent_id", "color")}
    row = taxonomy.update_category(session, editable(session, user, run_id), category_id, changes)
    session.commit()
    return _category_out(row)


@router.post("/taxonomy/categories/{category_id}/move")
def move_category(category_id: int, body: CategoryMove, run_id: int | None = None, user: User = Depends(current_user),
                  session: Session = Depends(get_session)) -> dict:
    row = taxonomy.update_category(session, editable(session, user, run_id), category_id, {"parent_id": body.parent_id})
    session.commit()
    return _category_out(row)


@router.post("/taxonomy/categories/{category_id}/merge")
def merge_category(category_id: int, body: CategoryMerge, run_id: int | None = None, user: User = Depends(current_user),
                   session: Session = Depends(get_session)) -> dict:
    """Fold this category into another, with its items and children. `conflicts`:
    items on which two rulings of yours now meet; the later one holds."""
    row, conflicts = taxonomy.merge_category(session, editable(session, user, run_id), category_id, body.into_id)
    session.commit()
    return {**_category_out(row), "conflicts": conflicts}


@router.delete("/taxonomy/categories/{category_id}")
def delete_category(category_id: int, redirect_stable_id: str | None = None, run_id: int | None = None, user: User = Depends(current_user),
                    session: Session = Depends(get_session)) -> dict:
    """Delete a category with everything inside it. Its items go to `redirect_stable_id`, or lose this category."""
    result = taxonomy.delete_category(session, editable(session, user, run_id), category_id, redirect_stable_id)
    session.commit()
    return result


# --- Facets -----------------------------------------------------------------
def _facet_out(session: Session, user: User, run: OrganizationRun, facet_id: int) -> dict:
    session.commit()
    return next(f for f in facet_list(session, user.id, taxonomy.load(session, run)) if f["id"] == facet_id)


@router.post("/taxonomy/facets", status_code=status.HTTP_201_CREATED)
def create_facet(body: FacetIn, run_id: int | None = None, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    run = editable(session, user, run_id)
    return _facet_out(session, user, run, taxonomy.save_facet(session, run, body.model_dump()).id)


@router.patch("/taxonomy/facets/{facet_id}")
def update_facet(facet_id: int, body: FacetPatch, run_id: int | None = None, user: User = Depends(current_user),
                 session: Session = Depends(get_session)) -> dict:
    run = editable(session, user, run_id)
    taxonomy.save_facet(session, run, body.model_dump(exclude_none=True), facet_id)
    return _facet_out(session, user, run, facet_id)


@router.delete("/taxonomy/facets/{facet_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_facet(facet_id: int, run_id: int | None = None, user: User = Depends(current_user), session: Session = Depends(get_session)):
    taxonomy.delete_facet(session, editable(session, user, run_id), facet_id)
    session.commit()


@router.post("/taxonomy/facets/{facet_id}/values", status_code=status.HTTP_201_CREATED)
def add_value(facet_id: int, body: FacetValueIn, run_id: int | None = None, user: User = Depends(current_user),
              session: Session = Depends(get_session)) -> dict:
    run = editable(session, user, run_id)
    taxonomy.save_value(session, run, facet_id, body.model_dump(exclude={"id"}))
    return _facet_out(session, user, run, facet_id)


@router.patch("/taxonomy/facets/{facet_id}/values/{value_id}")
def update_value(facet_id: int, value_id: int, body: FacetValueIn, run_id: int | None = None, user: User = Depends(current_user),
                 session: Session = Depends(get_session)) -> dict:
    run = editable(session, user, run_id)
    taxonomy.save_value(session, run, facet_id, {**body.model_dump(exclude={"id"}), "id": value_id})
    return _facet_out(session, user, run, facet_id)


@router.delete("/taxonomy/facets/{facet_id}/values/{value_id}")
def delete_value(facet_id: int, value_id: int, redirect_stable_id: str | None = None, run_id: int | None = None,
                 user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    run = editable(session, user, run_id)
    value = session.get(FacetValue, value_id)
    if value is None or value.facet_id != facet_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such facet value")
    taxonomy.delete_values(session, run, [value_id], redirect_stable_id)
    return _facet_out(session, user, run, facet_id)


# --- The owner's rulings ----------------------------------------------------
@router.post("/items/{item_id}/decisions", status_code=status.HTTP_201_CREATED)
def decide(item_id: int, body: DecisionIn, run_id: int | None = None, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Pin the item to a category or facet value, rule one out (`rejected`, or
    `rejected_subtree` with everything inside it), or pin its state. The path is
    one of the active run, or of `run_id`; the ruling holds in every run."""
    item = get_item(session, user, item_id)
    loaded = taxonomy.load(session, editable(session, user, run_id))
    target = body.target_stable_id
    if body.kind != "state" and target is None:
        found = loaded.find(body.path or []) if body.kind == "category" else loaded.facet_value("/".join(body.path or []))
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {body.kind.replace('_', ' ')} at {' › '.join(body.path or [])}")
        target = str(found.stable_id)
    batch = taxonomy.rule(session, user.id, [item.id], loaded.run, lambda: taxonomy.decide(
        session, user.id, [item.id], loaded, kind=body.kind, decision=body.decision, stable_id=target, role=body.role, pinned_state=body.pinned_state))
    made = session.scalar(select(func.max(HumanDecision.id)).where(HumanDecision.user_id == user.id, HumanDecision.item_id == item.id))
    session.commit()
    return {"id": made, "undo_batch_id": batch}


@router.delete("/items/{item_id}/decisions/{decision_id}")
def clear_decision(item_id: int, decision_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Take a ruling back: an unpinned item goes back to whatever filed it before, a rejected category is allowed again."""
    row = session.get(HumanDecision, decision_id)
    if row is None or row.user_id != user.id or row.item_id != item_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such decision")
    batch = taxonomy.rule(session, user.id, [item_id], taxonomy.get_run(session, user.id), lambda: taxonomy.clear(session, user.id, [decision_id]))
    session.commit()
    return {"undo_batch_id": batch}


@router.post("/items/filing", response_model=BulkOut)
def file_items(body: FilingIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Pin items to categories and facet values of the active run in one go (the picker). See `FilingIn.replace`."""
    ids = list(session.scalars(select(Item.id).where(Item.user_id == user.id, Item.id.in_(body.ids))))
    loaded = taxonomy.load(session, taxonomy.get_run(session, user.id))
    try:
        categories = {str(loaded.category_by_id[c.id].stable_id): c.role for c in body.categories}
        values = [str(loaded.value_by_id[i].stable_id) for i in body.facets]
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such category or facet value") from None
    batch = taxonomy.rule(session, user.id, ids, loaded.run,
                          lambda: taxonomy.file_as(session, user.id, ids, loaded, categories, values, body.replace))
    session.commit()
    return {"updated": len(ids), "undo_batch_id": batch}


# --- Runs -------------------------------------------------------------------
@router.get("/runs")
def list_runs(user: User = Depends(current_user), session: Session = Depends(get_session)) -> list[dict]:
    """The active run, the one before it, and the open trials."""
    return [runs.out(session, user.id, r) for r in runs.listed(session, user.id)]


@router.post("/runs/rollback")
def rollback(body: RunSwitch, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    return runs.rollback(session, user.id, body.confirm)


@router.get("/runs/{run_id}")
def get_run(run_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    return runs.out(session, user.id, taxonomy.get_run(session, user.id, run_id))


@router.get("/runs/{run_id}/trace", response_class=FileResponse)
def run_trace(run_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """What the run did, step by step: a page written while it worked."""
    page = trace_store.page(taxonomy.get_run(session, user.id, run_id).id)
    if page is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This run recorded no steps")
    # The page quotes saved posts. Its own policy lets it load nothing and run only its one script; the sandbox
    # also keeps that script away from this site's cookies and API.
    return FileResponse(page, media_type="text/html", headers={
        "Content-Security-Policy": "sandbox allow-scripts; frame-ancestors 'none'", "Cache-Control": "no-store"})


@router.post("/runs/{run_id}/promote")
def promote(run_id: int, body: RunSwitch, request: Request, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Without `confirm`: what would change, and a `confirm_token`. With it: the
    run becomes the library. 409 when anything changed since the preview."""
    target = taxonomy.get_run(session, user.id, run_id)
    if target.gated and (request.headers.get("authorization", "").lower().startswith("bearer ") or not request.session.get("uid")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Gated runs can only be promoted from an authenticated web session in Kosha /proposed")
    return runs.promote(session, user.id, target, body.confirm)


@router.get("/runs/{run_id}/live")
def run_live(run_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Live cockpit state for /runs/:id (control_state, active_gate, milestones, feedback, maps, prompt preview)."""
    return runs.live_state(session, user.id, taxonomy.get_run(session, user.id, run_id))


@router.post("/runs/{run_id}/control")
def run_control(run_id: int, body: RunControlIn, user: User = Depends(session_user), session: Session = Depends(get_session)) -> dict:
    """Web-session-only Pause / Resume / Stop control."""
    return runs.set_control_state(session, user.id, taxonomy.get_run(session, user.id, run_id), body.action)


@router.post("/runs/{run_id}/gates/{gate}/decide")
def run_gate_decide(run_id: int, gate: str, body: GateDecisionIn, user: User = Depends(session_user), session: Session = Depends(get_session)) -> dict:
    """Web-session-only Gate 1-4 approval or revision request bound to current digests."""
    return runs.decide_gate(
        session, user.id, taxonomy.get_run(session, user.id, run_id), gate,
        decision=body.decision, body=body.body, targets=body.targets,
    )


@router.post("/runs/{run_id}/feedback", status_code=status.HTTP_201_CREATED)
def run_feedback(run_id: int, body: OwnerFeedbackIn, user: User = Depends(session_user), session: Session = Depends(get_session)) -> dict:
    """Web-session-only Steer composer note or inline item/folder comment."""
    return runs.add_feedback(
        session, user.id, taxonomy.get_run(session, user.id, run_id), body.body,
        targets=body.targets, context_ref=body.context_ref,
    )


@router.get("/runs/{run_id}/maps/{filename}")
def run_map_file(run_id: int, filename: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Serve a durable map PNG, overlay PNG, or interactive HTML explorer for an authenticated owner."""
    taxonomy.get_run(session, user.id, run_id)
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid map filename")
    map_id = filename.removesuffix("_overlay.png").removesuffix(".png").removesuffix(".html")
    row = session.get(MapCoord, map_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such map")
    maps_dir = (get_settings().kosha_trace_dir / "maps").resolve()
    target = (maps_dir / filename).resolve()
    if not str(target).startswith(str(maps_dir)) or not target.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Map artifact not found")
    if filename.endswith(".html"):
        return FileResponse(target, media_type="text/html", headers={
            "Content-Security-Policy": "sandbox allow-scripts; frame-ancestors 'none'",
            "Cache-Control": "no-store",
        })
    return FileResponse(target, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/runs/{run_id}/review")
def review(run_id: int, body: ReviewIn, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Approve or reject one category of a trial, with everything inside it (see `runs.review`)."""
    return runs.review(session, user.id, taxonomy.get_run(session, user.id, run_id), body.category_id, body.verdict, to=body.to,
                       exceptions={e.item_id: e.to for e in body.exceptions})
