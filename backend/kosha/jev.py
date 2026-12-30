"""Paid decisions for Kosha: what an item's question reads, the answer cache, the
estimate before spending, the budgets and the ledger rows. The stages and
settings keep the name "jev" (TypeSafe's model, which Kosha used first); the
model that answers is `DEFAULT_DECIDER` unless a stage names another provider.

The client, the request packing and the price constants are Constella's
(`constella.providers`, which serves several decision APIs). Fastino GLiDE was chosen
on 2026-12-05: on 100 Kosha bookmarks at the 0.8 cut it was 89% precise and placed
90% of items, against TypeSafe Jev's 75% and 78%. Measured facts this module is
built on (constella/agentic_development_docs/measurements_2026-11-21_jev.md):

- A rule-built summary loses up to 21 of 33 true "yes" answers; the first
  2,000 characters of the text agree with the full text 99 to 100%. So the model
  reads the head of the item's text, never the summary.
- The two request layouts agree only 92 to 97% at 0.8. The cache key includes
  the layout, so an answer from one is never taken for the other's: an ad-hoc
  question uses `JEV_LAYOUT`, scoring against the taxonomy uses "item".
"""
import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from constella import providers as cj
from constella.core import Item as ScoredItem
from constella.core import scoring_text
from constella.providers import Answer, Spend
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from kosha.config import DECIDERS, DEFAULT_ACCEPT_CUTOFF, DEFAULT_DECIDER, SCORING_MIN_CHARS, SCORING_TOTAL_CHARS
from kosha.db import SessionLocal, lock_spend
from kosha.keys import get_key
from kosha.models import EnrichCacheRow, OrganizationRun, ScoreCacheRow, SpendLedger
from kosha.prefs import load_settings
from kosha.search.text_sql import link_texts, media_gists

log = logging.getLogger(__name__)

# --- Tunables ---------------------------------------------------------------
JEV_LAYOUT = "question"  # the question is the state, many items per request (about 2.5x cheaper than one request per item)
JEV_CONFIRM_ITEMS = 2000  # asking about more new items than this needs a confirm token first
DEFAULT_THRESHOLD = DEFAULT_ACCEPT_CUTOFF  # Fastino GLiDE at 0.8: 89% of labels correct on 100 bookmarks (2026-12-05)
PROVIDER = "jev"  # the spend ledger's provider, kept so the monthly budget counts across the change
DESCRIBE = "describe"  # the key in items.evidence of the line a chat model wrote; Constella's `describe` calls it "description"
INSERT_CHUNK = 1000  # rows per INSERT, to stay under the driver's parameter limit
# The four-level usefulness score (SEARCH_DESIGN.md D.4), low to high.
USEFULNESS_LEVELS = (
    "Unrelated.",
    "Same broad area, nothing usable.",
    "Contains a usable idea, technique or reference.",
    "Directly addresses the need: a how-to, a tool or a worked example.",
)

# The parts of an item the model reads. The body is in English when a translation is held (a
# short original is kept beside it), with the quoted post under it. What was learned from
# elsewhere (media, links, described lines, the agent's note) stays apart, so that
# `scoring_text` can keep room for it when it makes the one cut. The owner's own note is not read.
ORIGINAL_BESIDE_TRANSLATION_MAX_CHARS = 300
TEXT_SQL = text(f"""
SELECT i.id,
    CASE WHEN i.body IS NULL OR position(i.title in i.body) <> 1 THEN i.title END AS title,
    concat_ws(E'\\n',
        coalesce(i.body_en, i.body),
        CASE WHEN i.body_en IS NOT NULL AND char_length(i.body) <= {ORIGINAL_BESIDE_TRANSLATION_MAX_CHARS} THEN i.body END,
        (SELECT string_agg(concat_ws(' ', q.title, left(q.body, :max)), E'\\n')
           FROM item_relations r JOIN items q ON q.id = r.to_item_id
          WHERE r.from_item_id = i.id AND r.relation = 'quotes')) AS body_block,
    {media_gists()} AS media_gists,
    {link_texts()} AS link_texts,
    i.evidence, i.agent_note
FROM items i
WHERE i.user_id = :user_id AND i.id = ANY(:ids)
ORDER BY i.id
""")


# Ask sets this around one pipeline call: the most that call's Jev stages may
# spend (what is left of the question's allowance). None means no such limit.
call_allowance: ContextVar[float | None] = ContextVar("jev_call_allowance", default=None)


class BudgetError(RuntimeError):
    """The call would pass the run's or the month's Jev budget. Nothing was spent."""


def get_client(provider: str = DEFAULT_DECIDER):
    """The decision client. Tests replace this with a fake that has `.provider`,
    `.model`, `.is_local` and `.ask_async(pairs, by, on_answers)`."""
    if provider not in DECIDERS:
        raise ValueError(f'Unknown decision provider "{provider}"; one of: {", ".join(DECIDERS)}')
    return cj.Jev(provider=provider, api_key=get_key(provider))


def _lines(value: str | None) -> list[str]:
    return (value or "").split("\n")


def scored_items(session: Session, user_id: int, ids: list[int]) -> list[ScoredItem]:
    """The items as Constella reads them; `scoring_text(item)` is the exact text
    that is sent. Items with almost no text are left out: nothing can be judged."""
    found = []
    for r in session.execute(TEXT_SQL, {"user_id": user_id, "ids": list(ids), "max": SCORING_TOTAL_CHARS}):
        learned = {"description" if source == DESCRIBE else source: [lines] if isinstance(lines, str) else lines
                   for source, lines in (r.evidence or {}).items()}
        item = ScoredItem(id=str(r.id), title=(r.title or "").strip() or None, text=(r.body_block or "").strip(),
                          meta={"evidence": {"media": _lines(r.media_gists), "link": _lines(r.link_texts), **learned}, "agent_note": r.agent_note})
        if len(scoring_text(item, SCORING_TOTAL_CHARS).strip()) >= SCORING_MIN_CHARS:
            found.append(item)
    return found


def item_texts(session: Session, user_id: int, ids: list[int]) -> dict[int, str]:
    """The exact text the model reads for each item that has enough of it."""
    return {int(i.id): scoring_text(i, SCORING_TOTAL_CHARS) for i in scored_items(session, user_id, ids)}


class PostgresScoreCache:
    """Constella's cache protocol on `score_cache`. Constella calls these plain
    methods from worker threads while requests are in flight, so each opens a
    short session of its own; what was paid for is committed as it arrives and
    survives whatever the rest of the call does."""

    def __init__(self, user_id: int):
        self.user_id = user_id

    def get_many(self, keys) -> dict[str, Answer]:
        if not keys:
            return {}
        with SessionLocal() as session:
            rows = session.scalars(select(ScoreCacheRow).where(
                ScoreCacheRow.user_id == self.user_id, ScoreCacheRow.cache_key == func.any(sorted(set(keys))))).all()
        return {r.cache_key: Answer(r.value, r.selected, r.confidence,
                                    r.probabilities if isinstance(r.probabilities, dict) else None,
                                    tuple(r.probabilities) if isinstance(r.probabilities, list) else None) for r in rows}

    def put_many(self, entries) -> None:
        rows = []
        for key, (provider, model, layout, a) in entries.items():
            p = a.option_probabilities if a.option_probabilities is not None else a.level_probabilities
            rows.append({"user_id": self.user_id, "cache_key": key, "provider": provider, "model": model, "layout": layout,
                         "value": a.value, "selected": a.selected, "confidence": a.confidence,
                         "probabilities": list(p) if isinstance(p, tuple) else p})
        with SessionLocal() as session:
            for start in range(0, len(rows), INSERT_CHUNK):
                session.execute(insert(ScoreCacheRow).values(rows[start:start + INSERT_CHUNK]).on_conflict_do_nothing())
            session.commit()


class PostgresEnrichCache:
    """The same for `constella.enrich.describe`: lines already paid for."""

    def __init__(self, user_id: int, model: str | None = None):
        self.user_id, self.model = user_id, model

    def get_many(self, keys) -> dict[str, str]:
        if not keys:
            return {}
        with SessionLocal() as session:
            return dict(session.execute(select(EnrichCacheRow.cache_key, EnrichCacheRow.line).where(
                EnrichCacheRow.user_id == self.user_id, EnrichCacheRow.cache_key == func.any(sorted(set(keys))))).all())

    def put_many(self, lines) -> None:
        if not lines:
            return
        try:
            with SessionLocal() as session:
                session.execute(insert(EnrichCacheRow).values(
                    [{"user_id": self.user_id, "cache_key": k, "line": v, "model": self.model} for k, v in lines.items()]
                ).on_conflict_do_nothing())
                session.commit()
        except SQLAlchemyError:  # raised here, it would end `describe` before it reports what the provider has billed
            log.exception("described lines were not cached")


@dataclass
class Estimate:
    n: int  # pairs in the call
    to_ask: int  # pairs the cache has no answer for
    usd: float  # what asking those would cost
    uncached_usd: float  # what the whole call would cost with an empty cache


def estimate(user_id: int, pairs: list, layout: str = JEV_LAYOUT, client=None) -> Estimate:
    """What a call would cost, from character counts and the cache. No network."""
    if not pairs:
        return Estimate(0, 0, 0.0, 0.0)
    client = client or get_client()
    spend = cj.estimate_uncached(client, pairs, PostgresScoreCache(user_id), layout)
    return Estimate(len(pairs), spend.asked, spend.usd, cj.estimate(pairs, layout, client.provider).usd)


def month_spend(session: Session, user_id: int) -> float:
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return float(session.scalar(select(func.coalesce(func.sum(SpendLedger.amount_usd), 0)).where(
        SpendLedger.user_id == user_id, SpendLedger.provider == PROVIDER, SpendLedger.created_at >= start)))


def run_spend(session: Session, user_id: int, run_id: int) -> float:
    """Everything an organization run has paid for, any provider."""
    return float(session.scalar(select(func.coalesce(func.sum(SpendLedger.amount_usd), 0)).where(
        SpendLedger.user_id == user_id, SpendLedger.meta["run_id"].as_integer() == run_id)))


def run_budget(settings: dict, asked: float | None) -> float:
    """What an organization run may spend in total: the budget it was started with
    (the per-call budget when none was given), never more than the owner's
    `jev_run_max_budget_usd`. The agent picks the first number, the owner the cap."""
    return min(asked or settings["jev_run_budget_usd"], settings["jev_run_max_budget_usd"])


def check_budget(session: Session, user_id: int, usd: float, run: OrganizationRun | None = None) -> None:
    """Refuse a call that would pass a budget: Ask's allowance, the month, the
    per-call budget `jev_run_budget_usd` (inside an organization run as well), and the
    run's own budget (`run_budget`)."""
    allowance = call_allowance.get()
    if allowance is not None and usd > allowance:
        raise BudgetError(f"est ${usd:.4f} is over what this question may still spend on Jev (${allowance:.4f}); "
                          "narrow the set first (head N, or a tighter filter)")
    settings = load_settings(session, user_id)
    spent = month_spend(session, user_id)
    if spent + usd > settings["jev_monthly_budget_usd"]:
        raise BudgetError(f"est ${usd:.4f} would pass the monthly Jev budget "
                          f"(${spent:.4f} of ${settings['jev_monthly_budget_usd']:.2f} spent)")
    if usd > settings["jev_run_budget_usd"]:
        raise BudgetError(f"est ${usd:.4f} is over the per-call Jev budget of ${settings['jev_run_budget_usd']:.2f} "
                          "(setting jev_run_budget_usd); narrow the set first")
    check_run_budget(session, user_id, usd, run)


def check_run_budget(session: Session, user_id: int, usd: float, run: OrganizationRun | None) -> None:
    """A run's own budget covers everything it pays for, the chat model of `enrich describe` included."""
    if run is not None:
        budget = run_budget(load_settings(session, user_id), (run.params or {}).get("budget_usd"))
        used = run_spend(session, user_id, run.id)
        if used + usd > budget:
            raise BudgetError(f"est ${usd:.4f} would pass run {run.id}'s budget (${used:.4f} of ${budget:.2f} spent)")


def pay(session: Session, user_id: int, operation: str, client, estimate_usd: float, uncached_usd: float,
        call: Callable[[], tuple], run: OrganizationRun | None = None):
    """Run one paid `call`, which returns (result, Spend), inside the budgets,
    and write one ledger row. The row also records what the call would have
    cost with an empty cache, so two strategies can be compared fairly when the
    second one benefits from the first one's answers.

    Under the user's spend lock the estimate is checked (`check_budget`, raising
    BudgetError with nothing spent) and written as a provisional ledger row,
    committed before the provider is called, so calls running at the same time
    count each other. Afterwards the row becomes what was really paid; when the
    provider fails midway it becomes `<operation>_failed` with the part that was
    billed."""
    lock_spend(session, user_id)
    check_budget(session, user_id, estimate_usd, run)
    owner = {"run_id": run.id} if run else {}
    row = SpendLedger(user_id=user_id, provider=PROVIDER, operation=operation, units=0, amount_usd=Decimal(f"{estimate_usd:.6f}"),
                      meta={"model": client.model, "unit": "tokens", "provisional": True, **owner})
    session.add(row)
    session.commit()  # ends the transaction, which releases the lock

    def settle(spend: Spend, name: str) -> None:
        failed = name != operation
        row.operation, row.units, row.amount_usd = name, spend.input_tokens, Decimal(f"{spend.usd:.6f}")
        row.meta = {"model": client.model, "decider": client.provider, "unit": "tokens", "requests": spend.requests, "asked": spend.asked,
                    "cached": spend.cached, "uncached_usd": round(spend.usd if failed else uncached_usd, 6), **owner}
        if failed and not spend.usd:
            session.delete(row)  # nothing was billed: the reservation goes
        session.commit()

    try:
        result, spend = call()
    except BaseException as exc:
        # Requests that got through before the failure were billed and their answers are cached.
        session.rollback()
        partial = getattr(exc, "partial", None)
        settle(partial[1] if partial else Spend(), f"{operation}_failed")
        raise
    settle(spend, operation)
    return result, spend


def ask(session: Session, user_id: int, pairs: list, operation: str, run: OrganizationRun | None = None,
        expected: Estimate | None = None, layout: str = JEV_LAYOUT, client=None) -> tuple[list[Answer], Spend]:
    """Answer every (Question, item id, text) pair, asking only what the cache lacks (see `pay`)."""
    client = client or get_client()
    expected = expected or estimate(user_id, pairs, layout, client)
    return pay(session, user_id, operation, client, expected.usd, expected.uncached_usd,
               lambda: cj.ask_cached(client, pairs, PostgresScoreCache(user_id), layout), run)


def score(session: Session, user_id: int, items: list[ScoredItem], taxonomy, operation: str, *, kind: str = "noul",
          shortlist: dict | None = None, routing: str | None = None, run: OrganizationRun | None = None,
          client=None, expected: Estimate | None = None) -> tuple[cj.ScoreRun, Spend]:
    """One scoring round against the taxonomy (constella's `score_items`, `score_coarse_to_fine`, or `score_hybrid`)."""
    client = client or get_client()
    expected = expected or estimate_score(user_id, items, taxonomy, kind=kind, shortlist=shortlist, client=client)

    def call():
        cache = PostgresScoreCache(user_id)
        if routing == "coarse_to_fine":
            result = cj.score_coarse_to_fine(client, items, taxonomy, step2_kind=kind, cache=cache)
        elif routing == "hybrid":
            result = cj.score_hybrid(client, items, taxonomy, shortlist=shortlist, cache=cache)
        else:
            result = cj.score_items(client, items, taxonomy, shortlist=shortlist, kind=kind, cache=cache)
        return result, result.spend

    return pay(session, user_id, operation, client, expected.usd, expected.uncached_usd, call, run)


def estimate_score(user_id: int, items: list[ScoredItem], taxonomy, *, kind: str = "noul", shortlist: dict | None = None,
                   client=None) -> Estimate:
    client = client or get_client()
    spend = cj.estimate_items(client, items, taxonomy, shortlist=shortlist, kind=kind, cache=PostgresScoreCache(user_id))
    full = cj.estimate_items(client, items, taxonomy, shortlist=shortlist, kind=kind)
    return Estimate(spend.asked + spend.cached, spend.asked, spend.usd, full.usd)
