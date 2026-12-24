"""The one place that changes categories, facets, what is filed where, and what
the owner ruled. REST, MCP, the pipeline and the importers all come through here.

How a filing is decided: every change ends in `reconcile`, which hands what is
held now, the new labels or scores, and the owner's decisions to
`constella.core.assign` and writes back its answer. So the category limit, the
one-value facets and "the owner always wins" hold for every writer.

The owner's decisions (`human_decisions`) name categories by `stable_id` and are
never rewritten when a run changes: a merged or deleted category leaves a
redirect in its run (`params.retired`), which is followed when the decisions are
read. The run before it still has the category, so rolling back loses nothing.

Functions here flush but do not commit; the caller owns the transaction. A
function that writes takes `lock_tree` first.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from types import SimpleNamespace

from constella import core
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from kosha.config import (
    DEFAULT_ACCEPT_CUTOFF,
    DEFAULT_DOUBTFUL_BELOW,
    DEFAULT_SECONDARY_ACCEPT_CUTOFF,
    INITIAL_RUN_NAME,
    TOP_NEAR_MISSES,
)
from kosha.db import lock_tree
from kosha.models import (
    Category,
    Facet,
    FacetValue,
    HumanDecision,
    Item,
    ItemCategory,
    ItemEvalState,
    ItemFacet,
    OrganizationRun,
    UndoBatch,
    UserActiveRun,
    categories_id_seq,
)

INSERT_CHUNK = 2000
HUMAN = "human"
TRIAL_STATUSES = ("draft", "running", "review")
PATH_SEP = "/"


class TaxonomyError(ValueError):
    """A change that breaks a rule. `status` is the HTTP answer (400, 404 or 409)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


# --- Runs and the active pointer --------------------------------------------
def bootstrap(session: Session, user_id: int) -> None:
    """Give a new account its first, empty, active run (in the transaction that makes the account)."""
    lock_tree(session, user_id)
    if session.get(UserActiveRun, user_id) is not None:
        return
    run = OrganizationRun(user_id=user_id, name=INITIAL_RUN_NAME, status="promoted", strategy="manual", promoted_at=func.now())
    session.add(run)
    session.flush()
    session.execute(insert(UserActiveRun).values(user_id=user_id, active_run_id=run.id).on_conflict_do_nothing())


def pointer(session: Session, user_id: int) -> UserActiveRun:
    found = session.get(UserActiveRun, user_id, populate_existing=True)
    if found is None:
        raise TaxonomyError("This account has no active run", 409)
    return found


def active_run_id(session: Session, user_id: int) -> int:
    return pointer(session, user_id).active_run_id


def get_run(session: Session, user_id: int, run_id: int | None = None) -> OrganizationRun:
    """The account's run with this id, or its active one."""
    run = session.get(OrganizationRun, active_run_id(session, user_id) if run_id is None else run_id)
    if run is None or run.user_id != user_id:
        raise TaxonomyError(f"No run {run_id}", 404)
    return run


# --- Reading a run's taxonomy -------------------------------------------------
@dataclass
class Loaded:
    """One run's taxonomy, as rows and as Constella's value."""

    run: OrganizationRun
    categories: dict[str, Category]  # by stable id, parents before children
    facets: dict[str, Facet]
    values: dict[str, FacetValue]
    core: core.Taxonomy

    @cached_property
    def category_by_id(self) -> dict[int, Category]:
        return {c.id: c for c in self.categories.values()}

    @cached_property
    def value_by_id(self) -> dict[int, FacetValue]:
        return {v.id: v for v in self.values.values()}

    @cached_property
    def assignable(self) -> core.Taxonomy:
        """For `assign`: `scorable` limits what a scorer is asked, not where an agent may file."""
        tree, facets = self.core.tree, self.core.facets
        return replace(self.core, tree=replace(tree, categories=tuple(replace(c, scorable=True) for c in tree.categories)),
                       facets=tuple(replace(f, values=tuple(replace(v, scorable=True) for v in f.values)) for f in facets))

    def names(self, stable_id: str) -> list[str]:
        """The category's path as names, root first."""
        tree = self.core.tree
        return [tree.by_id[i].name for i in (*reversed(tree.ancestors_of(stable_id)), stable_id)]

    def path(self, stable_id: str) -> str:
        return PATH_SEP.join(self.names(stable_id))

    def find(self, path: str | Iterable[str]) -> Category | None:
        """The category at this full path from the root; names compare without case."""
        parts = split_path(path)
        wanted = [p.casefold() for p in parts]
        return next((c for sid, c in self.categories.items() if [n.casefold() for n in self.names(sid)] == wanted), None)

    def facet_value(self, ref: str) -> FacetValue | None:
        """The value named "facet/value", by slug or by name."""
        facet_name, _, value_name = (p.strip().casefold() for p in ref.partition(PATH_SEP))
        for v in self.values.values():
            facet = self.facet_of(v)
            if facet_name in (facet.slug, facet.name.casefold()) and value_name in (v.slug, v.name.casefold()):
                return v
        return None

    def facet_of(self, value: FacetValue) -> Facet:
        return next(f for f in self.facets.values() if f.id == value.facet_id)


def load(session: Session, run: OrganizationRun) -> Loaded:
    rows = session.scalars(select(Category).where(Category.run_id == run.id)
                           .order_by(Category.depth, Category.sort, Category.name).execution_options(populate_existing=True)).all()
    stable = {c.id: str(c.stable_id) for c in rows}
    categories = tuple(core.Category(
        stable_id=str(c.stable_id), name=c.name, description=c.description, parent_stable_id=stable.get(c.parent_id),
        scorable=c.scorable, status=c.status, origin=c.origin, sort=c.sort, color=c.color) for c in rows)
    facet_rows = session.scalars(select(Facet).where(Facet.run_id == run.id).order_by(Facet.sort, Facet.id)
                                 .execution_options(populate_existing=True)).all()
    value_rows = session.scalars(select(FacetValue).where(FacetValue.run_id == run.id).order_by(FacetValue.sort, FacetValue.id)
                                 .execution_options(populate_existing=True)).all()
    values_of = defaultdict(list)
    for v in value_rows:
        values_of[v.facet_id].append(v)
    facets = tuple(core.Facet(
        stable_id=str(f.stable_id), slug=f.slug, name=f.name, description=f.description, selection=f.selection, status=f.status,
        sort=f.sort, color=f.color, values=tuple(core.FacetValue(
            stable_id=str(v.stable_id), facet_stable_id=str(f.stable_id), slug=v.slug, name=v.name, description=v.description,
            scorable=v.scorable, status=v.status, origin=v.origin, sort=v.sort) for v in values_of[f.id])) for f in facet_rows)
    retired = tuple(core.RetiredNode(sid, r["path"], r.get("into")) for sid, r in (run.params or {}).get("retired", {}).items())
    return Loaded(run, {str(c.stable_id): c for c in rows}, {str(f.stable_id): f for f in facet_rows},
                  {str(v.stable_id): v for v in value_rows},
                  core.Taxonomy(core.CategoryTree(categories, max_categories=run.max_categories), facets, retired))


def split_path(path: str | Iterable[str]) -> list[str]:
    parts = path.strip().strip("#").split(PATH_SEP) if isinstance(path, str) else path
    return [p.strip() for p in parts if p.strip()]


def slugify(name: str) -> str:
    return re.sub(r"[^\w]+", "-", name.strip().lower()).strip("-") or "x"


def free_slug(name: str, taken: Collection[str]) -> str:
    """Two names can share a slug ("C" and "C++"); the second gets a number."""
    base, slug, n = slugify(name), slugify(name), 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def _checked(kind: str, name: str | None, description: str | None) -> tuple[str, str]:
    name, description = (name or "").strip(), " ".join((description or "").split())
    if not name:
        raise TaxonomyError(f"A {kind} needs a name")
    if PATH_SEP in name:
        raise TaxonomyError(f'A name cannot contain "{PATH_SEP}"')
    if not description:
        raise TaxonomyError(f'{kind.capitalize()} "{name}" needs a one-line description: posts are filed by it')
    return name, description


# --- The owner's decisions ----------------------------------------------------
def decisions_version(session: Session, user_id: int) -> str:
    """Changes whenever a decision is added, changed or cleared (part of the promote token)."""
    row = session.execute(select(func.count(), func.max(HumanDecision.id), func.max(HumanDecision.updated_at))
                          .where(HumanDecision.user_id == user_id)).one()
    return hashlib.sha256("|".join(str(v) for v in row).encode()).hexdigest()


def _decisions(session: Session, user_id: int, ids: Collection[int] | None) -> list[HumanDecision]:
    query = select(HumanDecision).where(HumanDecision.user_id == user_id).order_by(HumanDecision.id)
    if ids is not None:
        query = query.where(HumanDecision.item_id == func.any(list(ids)))
    return list(session.scalars(query.execution_options(populate_existing=True)))


def _as_core(d: HumanDecision) -> core.HumanDecision:
    return core.HumanDecision(item_id=str(d.item_id), target_kind=d.target_kind,
                              target_stable_id=str(d.target_stable_id) if d.target_stable_id else None,
                              facet_stable_id=str(d.facet_stable_id) if d.facet_stable_id else None, decision=d.decision,
                              role=d.role, pinned_state=d.pinned_state, updated_at=d.updated_at.isoformat())


def _known(taxonomy: core.Taxonomy, d: HumanDecision) -> bool:
    """Whether this run has (or had, and merged or deleted) what the decision is about."""
    sid = str(d.target_stable_id)
    return d.target_stable_id is None or taxonomy.resolve(sid) is not None or sid in taxonomy._redirects


def decide(session: Session, user_id: int, ids: Collection[int], loaded: Loaded, *, kind: str, decision: str = "pinned",
           stable_id: str | None = None, role: str | None = None, pinned_state: str | None = None) -> None:
    """Record one ruling of the owner about each item. It replaces what it
    contradicts: an earlier ruling about the same category, another pinned main
    category, another pin in a one-value facet, a "leave it out" state. The
    caller applies it with `reconcile`."""
    if kind == "state":
        if pinned_state not in ("unplaced", "skipped"):
            raise TaxonomyError("A state is unplaced or skipped")
        decision, stable_id, role = "pinned", None, None
    else:
        known = loaded.categories if kind == "category" else loaded.values
        if stable_id not in known:
            raise TaxonomyError(f"No such {kind.replace('_', ' ')} in this run", 404)
        if decision not in ("pinned", "rejected", "rejected_subtree") or (decision == "rejected_subtree" and kind != "category"):
            raise TaxonomyError(f"Unknown decision {decision!r}")
        pinned_state, role = None, role if kind == "category" and decision == "pinned" else None
    tree, live = loaded.core.tree, loaded.core.resolve
    held = defaultdict(list)
    for d in _decisions(session, user_id, ids):
        held[d.item_id].append(d)
    # Items whose main category is another one than this.
    filed = set() if kind != "category" else set(session.scalars(select(ItemCategory.item_id).where(
        ItemCategory.run_id == loaded.run.id, ItemCategory.role == "primary", ItemCategory.item_id == func.any(list(ids)),
        ItemCategory.category_id != loaded.categories[stable_id].id)))
    facet = loaded.facet_of(loaded.values[stable_id]) if kind == "facet_value" else None
    gone, rows = [], []
    for item_id in dict.fromkeys(ids):
        wanted, pins = role, []
        for d in held[item_id]:
            target = live(str(d.target_stable_id)) if d.target_stable_id else None
            if kind == "state":
                replaced = d.target_kind == "state" or (d.decision == "pinned" and (pinned_state == "skipped" or d.target_kind == "category"))
            elif d.target_kind == "state":
                replaced = decision == "pinned"
            elif d.target_kind != kind:
                replaced = False
            elif target == stable_id:
                replaced = True
            elif decision == "rejected_subtree":
                replaced = target in tree.by_id and stable_id in tree.ancestors_of(target)
            else:
                replaced = (facet is not None and decision == "pinned" and d.decision == "pinned" and facet.selection == "single"
                            and target in loaded.values and loaded.values[target].facet_id == facet.id)
            if replaced:
                gone.append(d.id)
            elif kind == "category" and d.target_kind == "category" and d.decision == "pinned" and target is not None:
                pins.append(d)
        if kind == "category" and decision == "pinned":
            if len(pins) >= loaded.run.max_categories:
                raise TaxonomyError(f"A post has at most {loaded.run.max_categories} categories, and this one has {len(pins)} you pinned. "
                                    "Unpin one first.", 409)
            wanted = wanted or ("secondary" if item_id in filed else "primary")
            for d in pins:
                if wanted == "primary" and d.role == "primary":
                    d.role, d.updated_at = "secondary", func.clock_timestamp()
        rows.append({"user_id": user_id, "item_id": item_id, "target_kind": kind, "target_stable_id": stable_id,
                     "facet_stable_id": facet.stable_id if facet else None, "decision": decision, "role": wanted, "pinned_state": pinned_state})
    session.flush()  # a pin steps down before another takes its place
    if gone:
        session.execute(delete(HumanDecision).where(HumanDecision.id == func.any(gone)))
    _insert(session, HumanDecision, rows)


def clear(session: Session, user_id: int, decision_ids: Collection[int]) -> set[int]:
    """Forget these rulings; returns the items they were about."""
    return set(session.scalars(delete(HumanDecision).where(HumanDecision.user_id == user_id, HumanDecision.id == func.any(list(decision_ids)))
                               .returning(HumanDecision.item_id)))


# --- Filing -------------------------------------------------------------------
def _insert(session: Session, model, rows: list[dict]) -> None:
    for start in range(0, len(rows), INSERT_CHUNK):
        session.execute(insert(model).values(rows[start:start + INSERT_CHUNK]))


def held_labels(session: Session, loaded: Loaded, ids: Collection[int], filing: dict | None = None) -> dict[int, core.Assignment]:
    """What anything but the owner has filed these items under in this run, now or
    in the `filing` of an undo batch (of which only nodes that still exist count).
    A row the owner pinned over an earlier label counts as that label again."""
    held = {i: core.Assignment(item_id=str(i)) for i in ids}
    source = lambda row: row.replaced_source if row.source == HUMAN else row.source  # noqa: E731

    def rows(model, node: str, known: Collection[int]):
        if filing is None:
            return session.scalars(select(model).where(model.run_id == loaded.run.id, model.item_id == func.any(list(ids)))
                                   .execution_options(populate_existing=True))
        return [SimpleNamespace(**r) for r in filing[model.__tablename__]
                if r["run_id"] == loaded.run.id and r["item_id"] in held and r[node] in known]

    for row in rows(ItemCategory, "category_id", loaded.category_by_id):
        if source(row):
            held[row.item_id].categories.append(core.CategoryMatch(
                str(loaded.category_by_id[row.category_id].stable_id), row.role, row.confidence, source(row)))
    for row in rows(ItemFacet, "facet_value_id", loaded.value_by_id):
        if source(row):
            value = loaded.value_by_id[row.facet_value_id]
            facet = loaded.facet_of(value)
            held[row.item_id].facets.setdefault(facet.slug, []).append(
                core.FacetMatch(str(facet.stable_id), str(value.stable_id), row.confidence, source(row)))
    return held


def reconcile(session: Session, loaded: Loaded, ids: Collection[int], held: Mapping[int, core.Assignment] | None = None, *,
              added: Iterable[core.Assignment] = (), scored: Mapping[str, Mapping[str, float]] | None = None,
              choices: Mapping[str, str] | None = None, hashes: Mapping[str, str] | None = None,
              accept: float = DEFAULT_ACCEPT_CUTOFF, secondary_accept: float = DEFAULT_SECONDARY_ACCEPT_CUTOFF,
              ) -> dict[int, core.Assignment]:
    """Work out where each item belongs in this run and write exactly that.

    `held` is what is filed now (read when not given), `added` new labels from
    an agent or an import, `scored`/`choices`/`hashes` one scoring round
    (constella's ScoreRun). Without scores the evaluation facts are left alone.
    The cut-offs are for this round's scores: a label in `held` was accepted
    when it was filed, and stays whatever its confidence."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    run, taxonomy = loaded.run, loaded.assignable
    held = held_labels(session, loaded, ids) if held is None else held
    # Follow merges, and drop labels whose category is gone.
    labels = {i: _resolved(loaded.core, a) for i, a in held.items()}
    decisions = [_as_core(d) for d in _decisions(session, run.user_id, ids) if _known(taxonomy, d)]
    result = core.assign(scored or {}, taxonomy, accept=accept, secondary_accept=secondary_accept if scored is not None else 0.0,
                         facet_accept=accept, doubtful_below=DEFAULT_DOUBTFUL_BELOW, human_decisions=decisions,
                         agent_proposals=[*added, *(map(_accepted, labels.values()) if scored is not None else labels.values())],
                         choice_selections=choices, classification_hashes=hashes, top_near_misses=TOP_NEAR_MISSES)
    if scored is not None:
        for item_id, a in labels.items():
            _give_back_confidence(taxonomy, result[str(item_id)], a)
    # What each pinned row stands on: the label it goes back to when the owner unpins it.
    under = {(i, m.category_stable_id): m for i, a in labels.items() for m in a.categories}
    under |= {(i, m.facet_value_stable_id): m for i, a in labels.items() for ms in a.facets.values() for m in ms}
    category_rows, facet_rows = [], []
    for item_id in ids:
        found = result.get(str(item_id))
        if found is None:
            continue
        common = {"item_id": item_id, "user_id": run.user_id, "run_id": run.id}

        def origin(match, stable_id, item_id=item_id):
            below = under.get((item_id, stable_id)) if match.source == HUMAN else None
            return {"source": match.source, "confidence": below.confidence if below else match.confidence,
                    "replaced_source": below.source if below else None}

        category_rows += [{**common, "category_id": loaded.categories[m.category_stable_id].id, "role": m.role,
                           **origin(m, m.category_stable_id)} for m in found.categories]
        facet_rows += [{**common, "facet_id": loaded.facets[m.facet_stable_id].id,
                        "facet_value_id": loaded.values[m.facet_value_stable_id].id, **origin(m, m.facet_value_stable_id)}
                       for ms in found.facets.values() for m in ms]
    for model, rows in ((ItemCategory, category_rows), (ItemFacet, facet_rows)):
        session.execute(delete(model).where(model.run_id == run.id, model.item_id == func.any(ids)))
        _insert(session, model, rows)
    if scored is not None:
        found = {i: result[str(i)] for i in ids if str(i) in result}
        judged = {i for i in found if str(i) in (choices or {}) or loaded.categories.keys() & scored.get(str(i), {}).keys()}
        _write_evaluations(session, run, {i: found[i] for i in judged}, ("evaluated_hash", "doubtful_json", "near_misses_json"))
        # A round that asked only about facets says nothing about where else an item could be filed.
        _write_evaluations(session, run, {i: a for i, a in found.items() if i not in judged}, ("doubtful_json",))
    session.flush()
    return {i: result[str(i)] for i in ids if str(i) in result}


def _accepted(held: core.Assignment) -> core.Assignment:
    """The scorer's earlier labels without their confidence, which `assign` takes as certain."""
    return replace(held, categories=[replace(m, confidence=None) if m.source == "classifier" else m for m in held.categories])


def _give_back_confidence(taxonomy: core.Taxonomy, found: core.Assignment, held: core.Assignment) -> None:
    """The other half of `_accepted`: the labels it hid the confidence of get it back, and are doubtful again when it is low."""
    known = {m.category_stable_id: m.confidence for m in held.categories if m.source == "classifier" and m.confidence is not None}
    hidden = {m.category_stable_id for m in found.categories if m.source == "classifier" and m.confidence is None} & known.keys()
    found.categories = [replace(m, confidence=known[m.category_stable_id]) if m.category_stable_id in hidden else m for m in found.categories]
    found.doubtful_criterion_keys = [*(f"cat:{taxonomy.path_or_slug(m.category_stable_id)}" for m in found.categories
                                       if m.category_stable_id in hidden and m.confidence < DEFAULT_DOUBTFUL_BELOW), *found.doubtful_criterion_keys]


def _resolved(taxonomy: core.Taxonomy, held: core.Assignment) -> core.Assignment:
    categories, facets = {}, {}
    for m in held.categories:
        if (live := taxonomy.resolve(m.category_stable_id)) in taxonomy.tree.by_id:
            categories.setdefault(live, replace(m, category_stable_id=live))
    for m in (m for ms in held.facets.values() for m in ms):
        if (live := taxonomy.resolve(m.facet_value_stable_id)) in taxonomy.values:
            facets.setdefault(live, replace(m, facet_value_stable_id=live, facet_stable_id=taxonomy.values[live].facet_stable_id))
    by_facet: dict = {}
    for m in facets.values():
        by_facet.setdefault(taxonomy.facet(m.facet_stable_id).slug, []).append(m)
    return replace(held, categories=list(categories.values()), facets=by_facet)


def _write_evaluations(session: Session, run: OrganizationRun, found: dict[int, core.Assignment], columns: tuple[str, ...]) -> None:
    """Note what a round found. Of an item noted before, only `columns` change."""
    rows = [{"item_id": i, "run_id": run.id, "user_id": run.user_id, "evaluated_hash": a.evaluated_hash,
             "doubtful_json": a.doubtful_criterion_keys, "near_misses_json": [[sid, round(p, 4)] for sid, p in a.near_misses]}
            for i, a in found.items()]
    for start in range(0, len(rows), INSERT_CHUNK):
        statement = insert(ItemEvalState.__table__).values(rows[start:start + INSERT_CHUNK])
        session.execute(statement.on_conflict_do_update(index_elements=["item_id", "run_id"], set_={
            **{c: statement.excluded[c] for c in columns}, "updated_at": func.now()}))


def label(session: Session, loaded: Loaded, plan: Iterable[tuple[int, str, str | None, float | None]], source: str = "agent") -> dict:
    """File items as an agent or an import: rows of (item id, stable id of a
    category or facet value, role, confidence). The owner's rulings and the
    category limit stand; the counts say what became of each row. A role given
    here goes to the new label, and the agent's label that held it steps back."""
    plan = list(dict.fromkeys(plan))
    ids = list(dict.fromkeys(p[0] for p in plan))
    held = held_labels(session, loaded, ids)
    by_hand = {(d.item_id, loaded.core.resolve(str(d.target_stable_id))): d.decision
               for d in _decisions(session, loaded.run.user_id, ids) if d.target_stable_id}
    before = {i: {m.category_stable_id for m in a.categories} | {m.facet_value_stable_id for ms in a.facets.values() for m in ms} for i, a in held.items()}
    added: dict[int, core.Assignment] = {}
    for item_id, stable_id, role, confidence in plan:
        new = added.setdefault(item_id, core.Assignment(item_id=str(item_id)))
        if stable_id in loaded.categories:
            mine = held[item_id]
            old = next((m for m in mine.categories if m.category_stable_id == stable_id), None)
            if role in ("primary", "secondary"):
                mine.categories = [replace(m, role="other" if m.role == role else m.role) for m in mine.categories]
            mine.categories = [m for m in mine.categories if m.category_stable_id != stable_id]
            new.categories.append(core.CategoryMatch(stable_id, role or (old.role if old else "other"),
                                                     confidence if confidence is not None else old.confidence if old else None, source))
        else:
            value = loaded.values[stable_id]
            facet = loaded.facet_of(value)
            if facet.selection == "single":  # the new value takes the place of the old one
                held[item_id].facets.pop(facet.slug, None)
            new.facets.setdefault(facet.slug, []).append(core.FacetMatch(str(facet.stable_id), stable_id, confidence, source))
    result = reconcile(session, loaded, ids, held, added=added.values())
    counts = {"new": 0, "already": 0, "by_hand": 0, "rejected_by_you": 0, "over_limit": 0}
    for item_id, stable_id, _, _ in plan:
        a = result[item_id]
        landed = {m.category_stable_id for m in a.categories} | {m.facet_value_stable_id for ms in a.facets.values() for m in ms}
        ruling = by_hand.get((item_id, stable_id))
        kind = ("by_hand" if ruling == "pinned" else "already" if stable_id in before[item_id] else "new") if stable_id in landed else (
            "rejected_by_you" if ruling or _under_block(loaded, by_hand, item_id, stable_id) else "over_limit")
        counts[kind] += 1
    return counts


def _under_block(loaded: Loaded, by_hand: dict, item_id: int, stable_id: str) -> bool:
    return stable_id in loaded.categories and any(
        by_hand.get((item_id, a)) == "rejected_subtree" for a in loaded.core.tree.ancestors_of(stable_id))


def unlabel(session: Session, loaded: Loaded, ids: Collection[int], stable_id: str) -> dict:
    """Take an agent's, scorer's or import's label off. What the owner pinned stays."""
    held = held_labels(session, loaded, ids)
    pinned = {d.item_id for d in _decisions(session, loaded.run.user_id, ids)
              if d.decision == "pinned" and d.target_stable_id and loaded.core.resolve(str(d.target_stable_id)) == stable_id}
    removed = [i for i, a in held.items() if i not in pinned
               and stable_id in {m.category_stable_id for m in a.categories} | {m.facet_value_stable_id for ms in a.facets.values() for m in ms}]
    for i in removed:
        a = held[i]
        a.categories = [m for m in a.categories if m.category_stable_id != stable_id]
        a.facets = {slug: [m for m in ms if m.facet_value_stable_id != stable_id] for slug, ms in a.facets.items()}
    reconcile(session, loaded, removed, {i: held[i] for i in removed})
    return {"removed": len(removed), "by_hand": len(pinned)}


def project(session: Session, loaded: Loaded) -> list[str]:
    """Make this run show exactly what the owner has ruled by now, on every item
    a ruling or an earlier pin touches. Returns what was pinned to a category or
    value this run does not have."""
    run = loaded.run
    decisions = _decisions(session, run.user_id, None)
    ids = {d.item_id for d in decisions}
    for model in (ItemCategory, ItemFacet):
        ids |= set(session.scalars(select(model.item_id).where(model.run_id == run.id, model.source == HUMAN)))
    reconcile(session, loaded, sorted(ids))
    missing = {str(d.target_stable_id): d for d in decisions if d.decision == "pinned" and not _known(loaded.core, d)}
    return sorted(described(session, run.user_id, missing))


def described(session: Session, user_id: int, stable_ids: Iterable[str]) -> list[str]:
    """Names for ids that this run lacks, from whichever run has them."""
    wanted = [uuid.UUID(s) for s in stable_ids]
    if not wanted:
        return []
    names = dict(session.execute(text("""
        SELECT DISTINCT ON (c.stable_id) c.stable_id, (SELECT string_agg(a.name, ' › ' ORDER BY a.depth) FROM categories a WHERE a.path @> c.path)
        FROM categories c WHERE c.user_id = :u AND c.stable_id = ANY(:ids) ORDER BY c.stable_id, c.run_id DESC"""),
        {"u": user_id, "ids": wanted}).all())
    names |= dict(session.execute(select(FacetValue.stable_id, Facet.name + ": " + FacetValue.name).join(Facet, Facet.id == FacetValue.facet_id)
                                  .where(FacetValue.user_id == user_id, FacetValue.stable_id.in_(wanted))).all())
    return [names.get(s, "a deleted category") for s in wanted]


def shown_runs(session: Session, user_id: int) -> list[OrganizationRun]:
    """The active run and the open trials: where a ruling shows at once. Any other run catches up when it becomes active."""
    active = get_run(session, user_id)
    return [active, *session.scalars(select(OrganizationRun).where(OrganizationRun.user_id == user_id, OrganizationRun.id != active.id,
                                                                    OrganizationRun.status.in_(TRIAL_STATUSES)).order_by(OrganizationRun.id))]


def apply_rulings(session: Session, user_id: int, ids: Collection[int]) -> None:
    for run in shown_runs(session, user_id):
        reconcile(session, load(session, run), ids)


def rule(session: Session, user_id: int, ids: Collection[int], run: OrganizationRun, change) -> int:
    """One action of the owner on these items, as one undo batch: `change()`
    records the rulings (`decide`, `clear`), then every run on screen follows them."""
    lock_tree(session, user_id)
    others = [r.id for r in shown_runs(session, user_id) if r.id != run.id]
    before = snapshot(session, user_id, ids, [run.id, *others], rulings=True)
    change()
    apply_rulings(session, user_id, ids)
    return save_batch(session, user_id, before)


def file_as(session: Session, user_id: int, ids: Collection[int], loaded: Loaded, categories: Mapping[str, str | None],
            values: Collection[str], replace_all: bool) -> None:
    """Pin the items to these categories (stable id -> role) and facet values.
    With `replace_all` they are the whole answer: other pins are cleared, and
    whatever anything else filed the items under is ruled out."""
    if replace_all:
        for item_id in ids:
            wanted = {*categories, *values}
            old = [d for d in _decisions(session, user_id, [item_id]) if d.decision == "pinned"
                   and (d.target_kind == "state" or loaded.core.resolve(str(d.target_stable_id)) not in wanted)]
            clear(session, user_id, [d.id for d in old])
            held = held_labels(session, loaded, [item_id])[item_id]
            for kind, found in (("category", [m.category_stable_id for m in held.categories]),
                                ("facet_value", [m.facet_value_stable_id for ms in held.facets.values() for m in ms])):
                for stable_id in set(found) - wanted:
                    decide(session, user_id, [item_id], loaded, kind=kind, decision="rejected", stable_id=stable_id)
    for stable_id, role in categories.items():
        decide(session, user_id, ids, loaded, kind="category", stable_id=stable_id, role=role)
    for stable_id in values:
        decide(session, user_id, ids, loaded, kind="facet_value", stable_id=stable_id)


# --- Undo -----------------------------------------------------------------------
FILING = ((ItemCategory, ("item_id", "run_id", "user_id", "category_id", "role", "confidence", "source", "replaced_source")),
          (ItemFacet, ("item_id", "run_id", "user_id", "facet_id", "facet_value_id", "confidence", "source", "replaced_source")))
EVAL_COLUMNS = ("item_id", "run_id", "user_id", "evaluated_hash", "skipped", "doubtful", "near_misses")
DECISION_COLUMNS = ("user_id", "item_id", "target_kind", "target_stable_id", "facet_stable_id", "decision", "role", "pinned_state")


def snapshot(session: Session, user_id: int, ids: Collection[int], run_ids: Collection[int], *, evaluations: bool = False,
             rulings: bool = False) -> dict:
    """How these items are filed now in these runs, for one undo batch.
    `evaluations` adds what the scorer noted (a scoring round replaces it), and
    `rulings` what the owner ruled: only for an action that changes rulings, so
    that undoing any other leaves them alone."""
    ids = list(dict.fromkeys(ids))
    before = {"run_id": next(iter(run_ids)), "filing": {"ids": ids, "run_ids": list(run_ids), **_filing_rows(session, ids, run_ids)}}
    if evaluations:
        before["filing"]["item_eval_state"] = [_row_dict(r, EVAL_COLUMNS) for r in session.scalars(select(ItemEvalState).where(
            ItemEvalState.run_id == func.any(list(run_ids)), ItemEvalState.item_id == func.any(ids)))]
    if rulings:
        before["filing"]["human_decisions"] = _ruling_rows(session, user_id, ids)
    return before


def _row_dict(row, columns: Iterable[str]) -> dict:
    return {c: str(v) if isinstance(v := getattr(row, c), uuid.UUID) else v for c in columns}


def _filing_rows(session: Session, ids: Collection[int], run_ids: Collection[int]) -> dict[str, list[dict]]:
    return {model.__tablename__: [_row_dict(r, columns) for r in session.scalars(select(model).where(
        model.run_id == func.any(list(run_ids)), model.item_id == func.any(list(ids))).execution_options(populate_existing=True))]
            for model, columns in FILING}


def _ruling_rows(session: Session, user_id: int, ids: Collection[int]) -> list[dict]:
    """The rulings on these items as an undo batch keeps them, in an order of their own (a step down changes a row in place)."""
    rows = [_row_dict(d, DECISION_COLUMNS) for d in _decisions(session, user_id, ids)]
    return sorted(rows, key=lambda r: [str(r[c]) for c in DECISION_COLUMNS])


def save_batch(session: Session, user_id: int, before: dict) -> int:
    if "human_decisions" in before.get("filing", {}):  # and how the action left them: see `restore`
        filing = before["filing"]
        filing["rulings_after"] = _ruling_rows(session, user_id, filing["ids"])
        filing["after"] = _filing_rows(session, filing["ids"], filing["run_ids"])
    batch = UndoBatch(user_id=user_id, before={"items": [], **before})
    session.add(batch)
    session.flush()
    return batch.id


def restore(session: Session, batch: UndoBatch) -> None:
    """Put a snapshot back. Refused once another run is active: its batches
    describe a library that is no longer shown. What the owner ruled after the
    batch always holds: undoing one of their own rulings is refused when a later
    one is about the same items, and the labels put back by any other undo are
    filed under the rulings of now. Undoing a ruling takes back the ruling and
    what followed from it, in every run on screen, and nothing that was filed
    since. A run that was put away since stays as it is."""
    user_id, before = batch.user_id, batch.before
    lock_tree(session, user_id)
    run = session.get(OrganizationRun, before["run_id"])
    if run is None or run.user_id != user_id or (run.id != active_run_id(session, user_id) and run.status not in TRIAL_STATUSES):
        raise TaxonomyError("This change was made in a run that is no longer active, so it cannot be undone here", 409)
    if "review" in before:
        run.params = {**(run.params or {}), "review": before["review"]}
    filing = before["filing"]
    ids = list(session.scalars(select(Item.id).where(Item.user_id == user_id, Item.id == func.any(filing["ids"]))))
    if "human_decisions" in filing:
        if _ruling_rows(session, user_id, ids) != [d for d in filing["rulings_after"] if d["item_id"] in ids]:
            raise TaxonomyError("You ruled on some of these posts again after this change. Undo the later change first.", 409)
        session.execute(delete(HumanDecision).where(HumanDecision.user_id == user_id, HumanDecision.item_id == func.any(ids)))
        _insert(session, HumanDecision, [d for d in filing["human_decisions"] if d["item_id"] in ids])
        undone = [b["filing"] for b in session.scalars(select(UndoBatch.before).where(
            UndoBatch.user_id == user_id, UndoBatch.id < batch.id, UndoBatch.undone_at > batch.created_at, UndoBatch.before.has_key("filing")))]
        for shown in shown_runs(session, user_id):
            into = load(session, shown)
            reconcile(session, into, ids, _labels_without_ruling(session, into, ids, filing, undone) if shown.id in filing["run_ids"] else None)
        return
    run_ids = [r.id for r in shown_runs(session, user_id) if r.id in filing["run_ids"]]
    for model, key, node in ((ItemCategory, "category_id", Category), (ItemFacet, "facet_value_id", FacetValue)):
        session.execute(delete(model).where(model.run_id == func.any(run_ids), model.item_id == func.any(ids)))
        rows = [r for r in filing[model.__tablename__] if r["item_id"] in ids and r["run_id"] in run_ids]
        still = set(session.scalars(select(node.id).where(node.user_id == user_id, node.id == func.any([r[key] for r in rows]))))
        _insert(session, model, [r for r in rows if r[key] in still])
    if "item_eval_state" in filing:
        session.execute(delete(ItemEvalState).where(ItemEvalState.run_id == func.any(run_ids), ItemEvalState.item_id == func.any(ids)))
        _insert(session, ItemEvalState, [r for r in filing["item_eval_state"] if r["item_id"] in ids and r["run_id"] in run_ids])
    session.flush()
    ruled = {d.item_id for d in _decisions(session, user_id, ids)}
    for run_id in run_ids:
        pinned_then = {r["item_id"] for r in (*filing["item_categories"], *filing["item_facets"]) if r["run_id"] == run_id and r["source"] == HUMAN}
        reconcile(session, load(session, session.get(OrganizationRun, run_id)), sorted((ruled | pinned_then) & set(ids)))


def _labels_without_ruling(session: Session, loaded: Loaded, ids: list[int], filing: dict, undone: list[dict]) -> dict[int, core.Assignment]:
    """The labels of agents, the scorer and imports with one ruling taken back: what
    is filed now, plus what the ruling took out. A label the ruling left alone gets
    its old role back. Out stays a label whose own filing was undone after the
    ruling (`undone`): the snapshot such a batch put back did not have it."""
    now = held_labels(session, loaded, ids)
    then, after = held_labels(session, loaded, ids, filing), held_labels(session, loaded, ids, filing["after"])
    earlier = [held_labels(session, loaded, set(f["ids"]) & set(ids), f) for f in undone if loaded.run.id in f["run_ids"]]
    for i in ids:
        had = [labels[i] for labels in earlier if i in labels]
        old, left = ({m.category_stable_id: m for m in a.categories} for a in (then[i], after[i]))
        same = {m.category_stable_id for m in now[i].categories if m == left.get(m.category_stable_id)} & old.keys()
        new = [m for m in now[i].categories if m.category_stable_id not in same]
        back = [m for s, m in old.items() if s in same or (
            s not in left and s not in {n.category_stable_id for n in new} and all(s in {m.category_stable_id for m in a.categories} for a in had))]
        roles = {m.role for m in new} - {"other"}  # one of each at most, and the newer label holds it
        now[i].categories = [*new, *(replace(m, role="other") if m.role in roles else m for m in back)]
        for slug, matches in then[i].facets.items():
            held = now[i].facets.setdefault(slug, [])
            single = loaded.core.facet(matches[0].facet_stable_id).selection == "single"
            gone = {m.facet_value_stable_id for m in (*held, *after[i].facets.get(slug, ()))}
            held += [m for m in matches if m.facet_value_stable_id not in gone and not (single and held)
                     and all(m.facet_value_stable_id in {v.facet_value_stable_id for v in a.facets.get(slug, ())} for a in had)]
    return now


# --- Changing the tree ------------------------------------------------------------
def _flush(session: Session, kind: str) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise TaxonomyError(f"A {kind} with this name already exists here", 409) from exc


def _category(loaded: Loaded, category_id: int) -> Category:
    if category_id not in loaded.category_by_id:
        raise TaxonomyError("No such category in this run", 404)
    return loaded.category_by_id[category_id]


def _siblings(loaded: Loaded, parent_id: int | None, but: int | None = None) -> list[Category]:
    return [c for c in loaded.categories.values() if c.parent_id == parent_id and c.id != but]


def _check_sibling(loaded: Loaded, name: str, parent_id: int | None, but: int | None = None) -> set[str]:
    siblings = _siblings(loaded, parent_id, but)
    if any(c.name.casefold() == name.casefold() for c in siblings):
        raise TaxonomyError(f'"{name}" already exists here', 409)
    return {c.slug for c in siblings}


def create_category(session: Session, run: OrganizationRun, name: str, description: str, *, parent_id: int | None = None,
                    scorable: bool = True, color: str | None = None, status: str = "approved", origin: str = HUMAN) -> Category:
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    return _add_category(session, loaded, name, description, _category(loaded, parent_id) if parent_id is not None else None,
                         scorable=scorable, color=color, status=status, origin=origin)


def _add_category(session: Session, loaded: Loaded, name: str, description: str, parent: Category | None, *, scorable: bool = True,
                  color: str | None = None, status: str, origin: str) -> Category:
    """One new row, also put into `loaded.categories`, where the next one looks for its siblings."""
    run, parent_id = loaded.run, parent.id if parent else None
    name, description = _checked("category", name, description)
    slug = free_slug(name, _check_sibling(loaded, name, parent_id))
    new_id = session.scalar(categories_id_seq)
    row = Category(id=new_id, user_id=run.user_id, run_id=run.id, stable_id=uuid.uuid4(), parent_id=parent_id,
                   path=f"{parent.path}.{new_id}" if parent else str(new_id), depth=parent.depth + 1 if parent else 1,
                   slug=slug, name=name, description=description, scorable=scorable, color=color, status=status, origin=origin,
                   sort=max((c.sort for c in _siblings(loaded, parent_id)), default=-1) + 1)
    session.add(row)
    _flush(session, "category")
    loaded.categories[str(row.stable_id)] = row
    return row


def ensure_path(session: Session, run: OrganizationRun, path: str | Iterable[str], description: str | None, *, status: str, origin: str) -> Category:
    """The category at this path, made with any missing parents."""
    return ensure_paths(session, run, [(path, description)], status=status, origin=origin)[0]


def ensure_paths(session: Session, run: OrganizationRun, wanted: Iterable[tuple[str | Iterable[str], str | None]], *, status: str,
                 origin: str) -> list[Category]:
    """The category at each (path, description), made with any missing parents. A
    parent made on the way gets a plain description of what it groups. The run is
    read once, however many paths there are."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    at = {tuple(n.casefold() for n in loaded.names(s)): c for s, c in loaded.categories.items()}
    result = []
    for path, description in wanted:
        parts = split_path(path)
        if not parts:
            raise TaxonomyError("A category name is missing")
        found = None
        for depth in range(1, len(parts) + 1):
            key = tuple(p.casefold() for p in parts[:depth])
            if key not in at:
                text_ = description if depth == len(parts) else f"Everything about {parts[depth - 1]}, including {parts[depth]}."
                at[key] = _add_category(session, loaded, parts[depth - 1], text_ or "", found, status=status, origin=origin)
            found = at[key]
        result.append(found)
    return result


CATEGORY_FIELDS = ("scorable", "color", "sort", "status")


def update_category(session: Session, run: OrganizationRun, category_id: int, changes: dict) -> Category:
    """Rename, describe, move (`parent_id`) or change its settings. Its stable id never changes."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    row = _category(loaded, category_id)
    changes = dict(changes)
    name, description = _checked("category", changes.get("name", row.name), changes.get("description", row.description))
    parent_id = changes.get("parent_id", row.parent_id)
    if (name, parent_id) != (row.name, row.parent_id):
        taken = _check_sibling(loaded, name, parent_id, but=row.id)
        if name != row.name or row.slug in taken:
            row.slug = free_slug(name, taken)
    row.name, row.description = name, description
    for field in CATEGORY_FIELDS:
        if field in changes and not (changes[field] is None and field != "color"):
            setattr(row, field, changes[field])
    if parent_id != row.parent_id:
        _move(session, loaded, row, _category(loaded, parent_id) if parent_id is not None else None)
    _flush(session, "category")
    session.refresh(row)
    return row


def _move(session: Session, loaded: Loaded, row: Category, parent: Category | None) -> None:
    """Re-parent a category and rewrite the ltree path of everything beneath it. Items point at ids and are untouched."""
    if parent is not None and (parent.id == row.id or str(row.stable_id) in loaded.core.tree.ancestors_of(str(parent.stable_id))):
        raise TaxonomyError("A category cannot be moved inside itself")
    old_path, old_depth = str(row.path), row.depth
    new_path, new_depth = (f"{parent.path}.{row.id}", parent.depth + 1) if parent else (str(row.id), 1)
    session.flush()
    session.execute(text("""
        UPDATE categories SET path = CAST(:new AS ltree) || subpath(path, nlevel(CAST(:old AS ltree))), depth = depth + :deeper
        WHERE run_id = :run AND path <@ CAST(:old AS ltree) AND id <> :id
    """), {"new": new_path, "old": old_path, "id": row.id, "run": row.run_id, "deeper": new_depth - old_depth})
    row.parent_id, row.path, row.depth = parent.id if parent else None, new_path, new_depth
    session.flush()


def _retire(session: Session, loaded: Loaded, gone: dict[str, str | None], affected: Collection[int]) -> None:
    """Remove nodes (with a redirect each, or None) and file their items again without them."""
    run = loaded.run
    held = held_labels(session, loaded, affected)
    retired = {sid: {"path": loaded.core.path_or_slug(sid), "into": into} for sid, into in gone.items()}
    run.params = {**(run.params or {}), "retired": {**(run.params or {}).get("retired", {}), **retired}}
    uuids = [uuid.UUID(s) for s in gone]
    for model in (Category, Facet, FacetValue):
        session.execute(delete(model).where(model.run_id == run.id, model.stable_id.in_(uuids)))
    session.flush()
    session.expire_all()  # rows that went by cascade are still in the session's memory
    reconcile(session, load(session, run), affected, held)


def pinned_to(session: Session, loaded: Loaded, stable_ids: Collection[str]) -> set[int]:
    return {d.item_id for d in _decisions(session, loaded.run.user_id, None)
            if d.decision == "pinned" and d.target_stable_id and loaded.core.resolve(str(d.target_stable_id)) in stable_ids}


def _items_in(session: Session, model, key, node_ids: Collection[int]) -> set[int]:
    return set(session.scalars(select(model.item_id).where(key == func.any(list(node_ids)))))


def merge_category(session: Session, run: OrganizationRun, category_id: int, into_id: int) -> tuple[Category, int]:
    """Fold a category into another: its items, its children and the owner's
    rulings about it go there. Returns the survivor and on how many items two
    rulings now disagree (the later one holds)."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    row, into = _category(loaded, category_id), _category(loaded, into_id)
    source, target = str(row.stable_id), str(into.stable_id)
    if row.id == into.id or source in loaded.core.tree.ancestors_of(target):
        raise TaxonomyError("A category cannot be merged into itself or into one inside it")
    decisions = _decisions(session, run.user_id, None)
    conflicts = loaded.core.merge(source, target, [_as_core(d) for d in decisions if _known(loaded.core, d)]).conflicts
    for child in _siblings(loaded, row.id):
        _check_sibling(loaded, child.name, into.id, but=row.id)
        child.slug = free_slug(child.name, {c.slug for c in _siblings(loaded, into.id)})
        _move(session, loaded, child, into)
    session.expire_all()
    loaded = load(session, run)
    affected = _items_in(session, ItemCategory, ItemCategory.category_id, [category_id]) | {
        d.item_id for d in decisions if d.target_stable_id and loaded.core.resolve(str(d.target_stable_id)) in (source, target)}
    _retire(session, loaded, {source: target}, affected)
    return session.get(Category, into_id), len(conflicts)


def delete_category(session: Session, run: OrganizationRun, category_id: int, redirect_stable_id: str | None = None) -> dict:
    """Delete a category with everything inside it. Its items go to the
    redirect, or stay without it. Refused while the owner has pinned items here
    and gave no redirect."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    row = _category(loaded, category_id)
    tree, source = loaded.core.tree, str(row.stable_id)
    doomed = [s for s in tree.by_id if s == source or source in tree.ancestors_of(s)]
    if redirect_stable_id is not None and (redirect_stable_id not in tree.by_id or redirect_stable_id in doomed):
        raise TaxonomyError("Its posts can only go to a category that stays")
    pinned = pinned_to(session, loaded, doomed)
    if pinned and redirect_stable_id is None:
        raise TaxonomyError(f"You pinned {len(pinned)} {'post' if len(pinned) == 1 else 'posts'} here. "
                            "Choose a category to move them to, or unpin them first.", 409)
    affected = _items_in(session, ItemCategory, ItemCategory.category_id, [loaded.categories[s].id for s in doomed]) | pinned
    _retire(session, loaded, dict.fromkeys(doomed, redirect_stable_id), affected)
    return {"categories": len(doomed), "items": len(affected)}


# --- Changing facets ----------------------------------------------------------------
def _facet(loaded: Loaded, facet_id: int) -> Facet:
    found = next((f for f in loaded.facets.values() if f.id == facet_id), None)
    if found is None:
        raise TaxonomyError("No such facet in this run", 404)
    return found


def save_facet(session: Session, run: OrganizationRun, changes: dict, facet_id: int | None = None, origin: str = HUMAN,
               status: str = "approved") -> Facet:
    """Create a facet, or change one. `values`, when given, is the whole list:
    `{id?, name, description}` each. One with an id is kept (and its items with
    it), one without is new, and one that is missing is deleted."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    row = _facet(loaded, facet_id) if facet_id is not None else None
    name, description = _checked("facet", changes.get("name", row.name if row else None), changes.get("description", row.description if row else None))
    selection = changes.get("selection") or (row.selection if row else "multi")
    if selection not in ("single", "multi"):
        raise TaxonomyError("selection is single or multi")
    others = [f for f in loaded.facets.values() if f is not row]
    if any(f.name.casefold() == name.casefold() for f in others):
        raise TaxonomyError(f'A facet called "{name}" already exists', 409)
    narrowed = row is not None and row.selection == "multi" and selection == "single"
    if row is None:
        row = Facet(user_id=run.user_id, run_id=run.id, stable_id=uuid.uuid4(), slug=free_slug(name, {f.slug for f in others}),
                    status=status, sort=max((f.sort for f in others), default=-1) + 1)
        session.add(row)
    elif name != row.name:
        row.slug = free_slug(name, {f.slug for f in others})
    row.name, row.description, row.selection = name, description, selection
    if "color" in changes:
        row.color = changes["color"]
    _flush(session, "facet")
    if changes.get("values") is not None:
        _save_values(session, loaded, row, changes["values"], origin, status)
    if narrowed:  # an item with several values keeps one
        loaded = load(session, run)
        reconcile(session, loaded, _items_in(session, ItemFacet, ItemFacet.facet_id, [row.id]))
    return row


def save_value(session: Session, run: OrganizationRun, facet_id: int, given: dict, origin: str = HUMAN, status: str = "approved") -> None:
    """Add one value to a facet, or change one (`id`), leaving the others as they are."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    facet = _facet(loaded, facet_id)
    values = [{"id": v.id, "name": v.name, "description": v.description} for v in loaded.values.values() if v.facet_id == facet.id]
    if given.get("id") is None:
        values.append(given)
    elif not any(v["id"] == given["id"] for v in values):
        raise TaxonomyError("No such facet value", 404)
    else:
        values = [given if v["id"] == given["id"] else v for v in values]
    save_facet(session, run, {"values": values}, facet_id, origin, status)


def _save_values(session: Session, loaded: Loaded, facet: Facet, wanted: list[dict], origin: str, status: str) -> None:
    current = {v.id: v for v in loaded.values.values() if v.facet_id == facet.id}
    names, kept, slugs = set(), {}, {}
    for given in wanted:
        name, description = _checked("facet value", given.get("name"), given.get("description"))
        if name.casefold() in names:
            raise TaxonomyError(f'"{name}" is listed twice', 409)
        names.add(name.casefold())
        if given.get("id") is not None and given["id"] not in current:
            raise TaxonomyError("No such facet value", 404)
        kept[len(kept)] = (given, name, description)
    ids = {given["id"] for given, _, _ in kept.values() if given.get("id") is not None}
    delete_values(session, loaded.run, [i for i in current if i not in ids])
    current = {v.id: v for v in session.scalars(select(FacetValue).where(FacetValue.facet_id == facet.id))}
    # A kept value keeps its slug (saved searches name it) unless it was renamed.
    for given, name, _ in kept.values():
        old = current.get(given.get("id"))
        if old is not None and old.name == name:
            slugs[old.id] = old.slug
    for old in current.values():  # renamed ones step aside, so that two values can swap names
        if old.id not in slugs:
            old.slug = f"~{old.id}"
    session.flush()
    taken = set(slugs.values())
    for sort, (given, name, description) in kept.items():
        row = current.get(given.get("id"))
        if row is None:
            row = FacetValue(user_id=facet.user_id, run_id=facet.run_id, facet_id=facet.id, stable_id=uuid.uuid4(), origin=origin, status=status)
        row.slug = slugs.get(row.id) or free_slug(name, taken)
        taken.add(row.slug)
        row.name, row.description, row.sort = name, description, sort
        if given.get("scorable") is not None:
            row.scorable = given["scorable"]
        session.add(row)
    _flush(session, "facet value")


def delete_values(session: Session, run: OrganizationRun, value_ids: Collection[int], redirect_stable_id: str | None = None) -> None:
    if not value_ids:
        return
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    if any(i not in loaded.value_by_id for i in value_ids):
        raise TaxonomyError("No such facet value", 404)
    doomed = {str(loaded.value_by_id[i].stable_id) for i in value_ids}
    if redirect_stable_id is not None and (redirect_stable_id not in loaded.values or redirect_stable_id in doomed):
        raise TaxonomyError("Its posts can only go to a value that stays")
    pinned = pinned_to(session, loaded, doomed)
    if pinned and redirect_stable_id is None:
        names = ", ".join(sorted(loaded.values[s].name for s in doomed))
        raise TaxonomyError(f"You set {names} on {len(pinned)} {'post' if len(pinned) == 1 else 'posts'} yourself. "
                            "Take it off them first.", 409)
    affected = _items_in(session, ItemFacet, ItemFacet.facet_value_id, value_ids) | pinned
    _retire(session, loaded, dict.fromkeys(doomed, redirect_stable_id), affected)


def delete_facet(session: Session, run: OrganizationRun, facet_id: int) -> None:
    """Delete a facet and its values. Refused while the owner has set one of them on an item."""
    lock_tree(session, run.user_id)
    loaded = load(session, run)
    row = _facet(loaded, facet_id)
    delete_values(session, run, [v.id for v in loaded.values.values() if v.facet_id == row.id])
    _retire(session, load(session, run), {str(row.stable_id): None}, set())


# --- Copying a taxonomy ---------------------------------------------------------------
def fork(session: Session, source: OrganizationRun, target: OrganizationRun) -> None:
    """Copy the categories and facets (not what is filed) with the same stable ids and new row ids."""
    loaded = load(session, source)
    new_id: dict[int, int] = {}
    new_path: dict[int, str] = {}
    rows = []
    for c in loaded.categories.values():  # parents first
        new_id[c.id] = session.scalar(categories_id_seq)
        new_path[c.id] = f"{new_path[c.parent_id]}.{new_id[c.id]}" if c.parent_id else str(new_id[c.id])
        rows.append({"id": new_id[c.id], "parent_id": new_id.get(c.parent_id), "path": new_path[c.id], "run_id": target.id, "user_id": target.user_id,
                     **{k: getattr(c, k) for k in ("stable_id", "slug", "name", "description", "scorable", "depth", "status", "origin", "color", "sort")}})
    _insert(session, Category, rows)
    for f in loaded.facets.values():
        copy = Facet(run_id=target.id, user_id=target.user_id,
                     **{k: getattr(f, k) for k in ("stable_id", "slug", "name", "description", "selection", "status", "color", "sort")})
        session.add(copy)
        session.flush()
        session.add_all(FacetValue(run_id=target.id, user_id=target.user_id, facet_id=copy.id,
                                   **{k: getattr(v, k) for k in ("stable_id", "slug", "name", "description", "scorable", "status", "origin", "sort")})
                        for v in loaded.values.values() if v.facet_id == f.id)
    if retired := (source.params or {}).get("retired"):
        target.params = {**(target.params or {}), "retired": retired}
    session.flush()


def approve_subtree(session: Session, loaded: Loaded, stable_id: str, status: str) -> None:
    """Set the status of a category and everything inside it."""
    session.execute(update(Category).where(Category.run_id == loaded.run.id, Category.path.op("<@")(loaded.categories[stable_id].path))
                    .values(status=status).execution_options(synchronize_session=False))
