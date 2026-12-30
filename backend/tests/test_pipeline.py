"""The pipeline: parser, every stage, Jev (a fake), write safety, label runs,
the routes and the MCP endpoint, on a small seeded library."""
import base64
import re
from datetime import UTC, datetime, timedelta

import pytest
from constella.providers import Answer, JevError, Spend
from constella.trace import RunTrace
from constella.trace import writer as trace_writer
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import OperationalError

from kosha import add_item as add_item_module
from kosha import confirm as confirming
from kosha import jev, runs
from kosha import taxonomy_service as taxonomy
from kosha.app import app
from kosha.config import DEFAULT_SETTINGS, EMBEDDING_DIM
from kosha.models import (
    Category,
    Collection,
    HumanDecision,
    Item,
    ItemCategory,
    ItemCollection,
    ItemEmbedding,
    ItemEvalState,
    ItemLink,
    List,
    ListItem,
    ResultSet,
    SavedView,
    ScoreCacheRow,
    SpendLedger,
)
from kosha.pipeline import executor, run_query
from kosha.pipeline.parser import split
from kosha.search import engine
from kosha.search.embeddings import DOC_MODEL
from kosha.search.index import reindex
from kosha.search.query import QueryError
from tests.conftest import API_TOKEN

NOW = datetime.now(UTC)
N_RAG, N_ROBOT, N_COOK = 30, 6, 4


def vec(axis: int, tilt: float = 0.0) -> list[float]:
    """Mostly along one dimension, a little along the next, so items of a topic sit close but apart."""
    v = [0.0] * EMBEDDING_DIM
    v[axis], v[axis + 10] = 1.0, tilt
    return v


TOPICS = ("robot", "cook", "retriev")


def topic_of(words: str) -> str:
    return next((t for t in TOPICS if t in words.lower()), "retriev")


class FakeJev:
    """Says yes (0.95) when the text is about the topic of the question (retrieval
    unless it names another), else 0.1; a "which one?" picks the option on the
    text's topic. Counts what it is asked, in place of a provider."""
    provider, model, is_local = "fastino", "fake-jev", False

    def __init__(self):
        self.asked = 0
        self.fail_after = None  # answer this many, then lose the connection
        self.during = lambda: None  # runs while the "provider" works

    def answer(self, question, words: str) -> Answer:
        if question.kind == "choice":
            named = {key: f"{(question.option_names or {}).get(key, '')} {description}".lower() for key, description in question.options.items()}
            topic = next((t for t in TOPICS if t in words.lower()), None)
            picked = next((key for key, text in named.items() if topic and topic in text), "__none__")
            return Answer(None, picked, 0.9, {key: 0.9 if key == picked else 0.02 for key in question.options})
        return Answer(0.95 if topic_of(question.instructions) in words.lower() else 0.1, confidence=0.9 if question.levels else None)

    async def ask_async(self, pairs, by, on_answers=None):
        assert by in (jev.JEV_LAYOUT, "item")
        self.during()
        done = pairs if self.fail_after is None else pairs[:self.fail_after]
        self.asked += len(done)
        answers = [self.answer(question, words) for question, _, words in done]
        spend = Spend(requests=1, input_tokens=100 * len(done), usd=0.001 * len(done), asked=len(done))
        if on_answers:
            await on_answers(dict(enumerate(answers)))
        if len(done) < len(pairs):
            error = JevError("connection dropped")
            error.partial = (answers + [None] * (len(pairs) - len(done)), spend)
            raise error
        return answers, spend


@pytest.fixture
def fake(monkeypatch):
    client = FakeJev()
    monkeypatch.setattr(jev, "get_client", lambda provider="fastino": client)
    topic_axis = lambda text: 1 if "robot" in text.lower() else 2 if "cook" in text.lower() else 0  # noqa: E731
    monkeypatch.setattr(executor, "query_vector", lambda session, user_id, text: vec(topic_axis(text)))
    monkeypatch.setattr(engine, "query_vector", lambda session, user_id, text: vec(topic_axis(text)))
    monkeypatch.setattr(executor, "embed_texts", lambda texts, model, kind: ([vec(topic_axis(t)) for t in texts], 10))
    executor._library_terms.clear()
    executor._criterion_vectors.clear()
    return client


@pytest.fixture
def lib(session, user, fake):
    """30 retrieval posts by ada, 6 robotics by bob, 4 cooking by cy (one too thin to judge)."""
    made = {"rag": [], "robot": [], "cook": []}

    def item(n, topic, body, handle, axis, **fields):
        row = Item(user_id=user.id, source="x", source_id=str(n), body=body, author_handle=handle, author_name=handle.title(),
                   lang="en", saved_order=n, saved_at_est=NOW - timedelta(days=n), likes=n, **{"content_types": ["text"], **fields})
        session.add(row)
        session.flush()
        session.add(ItemEmbedding(item_id=row.id, model=DOC_MODEL, content_hash="h", vector=vec(axis, n / 1000)))
        made[topic].append(row.id)
        return row

    n = 0
    for _ in range(N_RAG):
        n += 1
        item(n, "rag", f"Retrieval augmented generation note {n}: chunking and rerankers for grounded answers", "ada", 0)
    for _ in range(N_ROBOT):
        n += 1
        item(n, "robot", f"Robot arm build log {n}: servo torque and inverse kinematics", "bob", 1, content_types=["text", "video"])
    for _ in range(N_COOK - 1):
        n += 1
        item(n, "cook", f"Cooking pasta at home, attempt {n}: salt the water", "cy", 2)
    thin = item(n + 1, "cook", "hi", "cy", 2)
    session.add(ItemLink(item_id=made["robot"][0], url="https://github.com/acme/arm", domain="github.com", title="arm"))
    folder = Collection(user_id=user.id, source="x", source_id="f1", name="Hardware", kind="x_folder")
    session.add(folder)
    session.flush()
    session.add(ItemCollection(item_id=made["robot"][0], collection_id=folder.id))
    reindex(session)
    session.commit()
    return {**made, "thin": thin.id, "all": N_RAG + N_ROBOT + N_COOK}


def q(session, user, text, **kw):
    return run_query(session, user.id, text, **kw)


def err(session, user, text, **kw):
    with pytest.raises(QueryError) as caught:
        run_query(session, user.id, text, **kw)
    session.rollback()
    return caught.value


def tree_of(session, user, run_id=None):
    session.expire_all()
    return taxonomy.load(session, taxonomy.get_run(session, user.id, run_id))


def category(session, user, path, description=None, run_id=None, status="approved", origin="human", **changes):
    """The id of the category at this path, made as the owner makes one."""
    run = taxonomy.get_run(session, user.id, run_id)
    row = taxonomy.ensure_path(session, run, path, description or f"Posts about {path.split('/')[-1]}.", status=status, origin=origin)
    if changes:
        taxonomy.update_category(session, run, row.id, changes)
    session.commit()
    return row.id


def agent_files(session, user, path, ids, role=None, confidence=None, run_id=None):
    tree = tree_of(session, user, run_id)
    sid = str(tree.find(path).stable_id)
    taxonomy.label(session, tree, [(i, sid, role, confidence) for i in ids])
    session.commit()


def owner_rules(session, user, path, ids, decision="pinned", role=None):
    tree = tree_of(session, user)
    taxonomy.rule(session, user.id, ids, tree.run, lambda: taxonomy.decide(
        session, user.id, ids, tree, kind="category", decision=decision, stable_id=str(tree.find(path).stable_id), role=role))
    session.commit()


def owner_rules_value(session, user, ref, ids, decision="pinned"):
    tree = tree_of(session, user)
    taxonomy.rule(session, user.id, ids, tree.run, lambda: taxonomy.decide(
        session, user.id, ids, tree, kind="facet_value", decision=decision, stable_id=str(tree.facet_value(ref).stable_id)))
    session.commit()


def rows_of(session, category_id):
    session.expire_all()
    return {r.item_id: r for r in session.scalars(select(ItemCategory).where(ItemCategory.category_id == category_id))}


def undo(batch_id) -> int:
    return TestClient(app, headers={"Authorization": f"Bearer {API_TOKEN}"}).post(f"/api/undo/{batch_id}").status_code


def confirmed(session, user, text, **kw):
    """Preview a write, then apply it."""
    held = q(session, user, text, **kw)
    assert held["confirm"], held["text"]
    return q(session, user, text, confirm=held["confirm"], **kw)


# --- Parser -----------------------------------------------------------------
def test_split_keeps_quotes_and_regex_whole():
    text = 'where from:a "x | y" | grep /rag|retriev/ | jev "a | b?" >= 0.9 | head 5'
    stages = split(text)
    assert [s.name for s in stages] == ["where", "grep", "jev", "head"]
    assert stages[1].arg == "/rag|retriev/" and text[stages[1].pos:].startswith("grep")
    assert [t.text for t in stages[2].toks()] == ["a | b?", ">=", "0.9"] and stages[2].toks()[0].quoted
    assert text[stages[3].arg_pos] == "5"
    assert split("@mine | count")[0].name == "@" and split("@mine | count")[0].arg == "mine"


@pytest.mark.parametrize("text,message,position", [
    ("all | bogus 3", 'Unknown stage "bogus"', 6),
    ("all | haed 3", 'did you mean "head"', 6),
    ("grep x", "A pipeline starts with", 0),
    ("all | | head 3", "Empty stage", 6),
    ('all | grep "open', "Missing closing quote", 11),
    ("all | head many", "is not a number", 11),
    ("all | label \"A\" | head 3", "must be the last stage", 6),
    ("all | tag \"A\"", 'Unknown stage "tag"', 6),
    ("all | label \"A\"", "say in one line what belongs there", 12),
    ("all | facet \"use/nope\"", "No facet value", 12),
    ("all | enrich everything", "enrich fetch | enrich describe", 13),
    ("all | score_labels kind maybe", "is not one of", 24),
    ("where frm:ada | head 3", "Unknown", 6),
    ("all | grep from:ada", "grep takes words", 16),
    ("all | sort shoe", 'Unknown sort "shoe"', 11),
    ("all | show id colour", 'Unknown field "colour"', 14),
    ("all | count by shoe", "count by one of", 15),
    ("all | jev about rag", "question in quotes", 10),
    ('all | jev "q?" >= 3', "between 0 and 1", 18),
    ("all | union nothing", "needs a saved set", 12),
    ("@nope | count", "No result set named @nope", 0),
    ('all | semantic "x" top', "top needs a value", 19),
])
def test_errors_have_positions(session, user, lib, text, message, position):
    error = err(session, user, text)
    assert message in error.message and error.position == position


# --- Stages -----------------------------------------------------------------
def test_narrowing_and_slicing(session, user, lib):
    assert q(session, user, "all")["n"] == lib["all"]
    assert q(session, user, "where from:bob,cy")["n"] == N_ROBOT + N_COOK
    assert q(session, user, "all | grep ~retrievl")["n"] == N_RAG  # fuzzy
    assert q(session, user, "all | grep /robot|pasta/")["n"] == N_ROBOT + N_COOK - 1
    assert q(session, user, "all | grep -v retrieval")["n"] == N_ROBOT + N_COOK
    assert q(session, user, "all | grep retriev* | where from:bob")["n"] == 0
    assert q(session, user, "all | where type:video | where from:bob")["n"] == N_ROBOT
    result = q(session, user, "all | sort likes | head 3 | show id")
    assert [r["id"] for r in result["rows"]] == [lib["thin"], *reversed(lib["cook"][-3:-1])]  # most likes = highest n
    assert q(session, user, "all | sort likes asc | skip 2 | tail 5")["n"] == 5
    first = [r["id"] for r in q(session, user, "all | sample 7 | show id")["rows"]]
    assert len(first) == 7 and first == [r["id"] for r in q(session, user, "all | sample 7 | show id")["rows"]]
    assert first != [r["id"] for r in q(session, user, "all | sample 7 3 | show id")["rows"]]
    # every stage reports what entered and what left
    stages = q(session, user, "where from:ada | grep retrieval | head 4")["stages"]
    assert [(s["stage"], s["in"], s["out"]) for s in stages] == [("where", 0, N_RAG), ("grep", N_RAG, N_RAG), ("head", N_RAG, 4)]


def test_ranking_stages(session, user, lib):
    result = q(session, user, 'all | semantic "robot arms" top 4 | show id score')
    assert {r["id"] for r in result["rows"]} <= set(lib["robot"]) and result["rows"][0]["score"] > 0.9
    assert q(session, user, 'where from:ada | semantic "robot arms" | head 3')["n"] == 3  # ranks the incoming set only
    hybrid = q(session, user, 'all | hybrid "robot servo torque" top 5 | show id')
    assert {r["id"] for r in hybrid["rows"]} <= set(lib["robot"]) and hybrid["n"] == 5
    similar = q(session, user, f"all | similar {lib['cook'][0]} top 2 | show id")
    assert {r["id"] for r in similar["rows"]} <= set(lib["cook"]) and lib["cook"][0] not in {r["id"] for r in similar["rows"]}
    q(session, user, "where from:bob | as @bots")
    assert {r["id"] for r in q(session, user, "all | similar @bots top 6 | show id")["rows"]} == set(lib["robot"])


def test_sets_and_algebra(session, user, lib):
    saved = q(session, user, "where from:bob | as @bots")
    assert saved["set"] == "bots" and "saved=@bots" in saved["text"]
    assert q(session, user, "@bots | count")["n"] == N_ROBOT
    assert q(session, user, "where from:cy | union @bots")["n"] == N_ROBOT + N_COOK
    assert q(session, user, "all | intersect @bots")["n"] == N_ROBOT
    assert q(session, user, "all | except @bots")["n"] == lib["all"] - N_ROBOT
    assert q(session, user, "where @bots type:video")["n"] == N_ROBOT  # a set is also a filter atom
    row = session.scalar(select(ResultSet).where(ResultSet.name == "bots"))
    row.expires_at = NOW - timedelta(minutes=1)
    session.commit()
    assert "No result set named @bots" in err(session, user, "@bots | count").message


def test_summaries(session, user, lib):
    text = q(session, user, "all | count by author")["text"]
    assert f"@ada  {N_RAG}" in text and f"@bob  {N_ROBOT}" in text and text.index("@ada") < text.index("@bob")
    assert "... 2 more values" in q(session, user, "all | count by author top 1")["text"]
    for dim, expected in (("source", f"x  {lib['all']}"), ("type", f"video  {N_ROBOT}"), ("lang", f"en  {lib['all']}"),
                          ("domain", "github.com  1"), ("folder", "Hardware  1"), ("year", str(NOW.year)), ("month", f"{NOW:%Y}")):
        assert expected in q(session, user, f"all | count by {dim}")["text"], dim
    stats = q(session, user, "where from:ada | stats")["text"]
    assert f"n={N_RAG} authors=1" in stats and "placed=0 (0%) uncategorized=30" in stats and "embedded=30" in stats
    assert "stats likes: n=6 min=31 median=33.50 max=36" in q(session, user, "where from:bob | stats likes")["text"]
    terms = q(session, user, "where from:bob | terms 10")["text"]
    assert "robot" in terms and "servo" in terms and "retriev" not in terms
    assert "whole library" in q(session, user, "all | terms")["text"]


def test_groups_and_drill_down(session, user, lib):
    """`k` is a target for Leiden, not a limit, so the number of groups is read
    from the reply. What must hold: every item is in exactly one group."""
    category(session, user, "Robots", "Robot hardware builds.")

    def grouped(result, prefix) -> dict[str, set[int]]:
        last = int(re.search(rf"saved @{re.escape(prefix)}1\.\.@{re.escape(prefix)}(\d+)", result["text"])[1])
        sets = {f"{prefix}{n}": session.scalar(select(ResultSet.item_ids).where(ResultSet.name == f"{prefix}{n}")) for n in range(1, last + 1)}
        assert all(re.search(rf"@{re.escape(name)}  n={len(ids)}\b", result["text"]) and len(ids) == len(set(ids)) for name, ids in sets.items())
        return {name: set(ids) for name, ids in sets.items()}

    result = q(session, user, "all | groups 3 as t viz")
    text, first = result["text"], grouped(result, "t")
    assert sum(map(len, first.values())) == lib["all"] == len(set().union(*first.values()))
    robots = next(name for name, ids in first.items() if lib["robot"][0] in ids)
    assert first[robots] == set(lib["robot"])
    card = text[text.index(f"@{robots}  n="):].split("\n@t")[0]
    assert "servo" in card and "author: @bob" in card and "closest=Robots" in card  # its terms, its authors, its closest category
    assert base64.b64decode(result["image"]).startswith(b"\x89PNG")
    second = grouped(q(session, user, "@t1 | groups 2 as t1."), "t1.")
    assert len(second) > 1 and sum(map(len, second.values())) == len(first["t1"]) and set().union(*second.values()) == first["t1"]
    # Too few for a map: the groups are still there, and a line says why there is no picture.
    few = q(session, user, "where from:cy | groups 1 viz")
    assert few["image"] is None and "viz: no map" in few["text"] and "@g1  n=4" in few["text"]


def test_show_fields_and_token_cap(session, user, lib):
    category(session, user, "Robots")
    owner_rules(session, user, "Robots", [lib["robot"][0]])
    row = q(session, user, f"where id:{lib['robot'][0]} | show id author date body:20 title categories state folder domain url summary:10")["rows"][0]
    assert row["author"] == "@bob" and row["body"] == "Robot arm build log…" and (row["categories"], row["state"]) == ("Robots*!", "placed")
    assert row["folder"] == "Hardware" and row["domain"] == "github.com" and len(row["date"]) == 10
    default = q(session, user, "all")
    assert default["text"].count("\n") == 1 + executor.DEFAULT_ROWS and default["rows"] == []  # counts plus five compact rows
    # 40 rows of 400 characters would be about 4,000 tokens: cut at whole rows with a hint
    session.execute(Item.__table__.update().values(body=func.repeat("retrieval words ", 40)))
    session.commit()
    capped = q(session, user, "all | show id body:400")
    assert len(capped["text"]) <= executor.RESPONSE_MAX_TOKENS * executor.CHARS_PER_TOKEN
    shown = len(capped["rows"])
    assert 5 < shown < lib["all"] and f'showing {shown} of {lib["all"]}; more: add "| skip {shown}" before show' in capped["text"]
    assert q(session, user, "help")["text"] == executor.GRAMMAR


# --- Jev --------------------------------------------------------------------
def test_jev_threshold_cache_and_ledger(session, user, lib, fake):
    first = q(session, user, 'all | jev "Is this about retrieval-augmented generation?" >= 0.9 | as @rag')
    assert first["n"] == N_RAG and fake.asked == lib["all"] - 1  # the thin item is never sent
    assert first["spent_usd"] == pytest.approx(0.001 * (lib["all"] - 1)) and "skipped_thin=1" in first["text"]
    assert "p: <0.2:9  0.2-0.5:0  0.5-0.8:0  0.8-0.9:0  >=0.9:30" in first["text"]
    assert session.scalar(select(func.count()).select_from(ScoreCacheRow)) == lib["all"] - 1
    # the same question again costs nothing: no call, no dollars, and the ledger says what it would have cost
    again = q(session, user, 'all | jev "Is this about retrieval-augmented generation?" >= 0.9')
    assert again["n"] == N_RAG and fake.asked == lib["all"] - 1 and again["spent_usd"] == 0
    assert "asked=0 cached=39" in again["text"]
    ledger = session.scalars(select(SpendLedger).where(SpendLedger.provider == "jev").order_by(SpendLedger.id)).all()
    assert [float(r.amount_usd) for r in ledger] == [pytest.approx(0.039), 0.0]
    assert ledger[1].meta["cached"] == 39 and ledger[1].meta["uncached_usd"] > 0
    # a reworded question is a new question; a changed text is asked again
    q(session, user, 'where from:bob | jev "Is this about robots?" as bot')
    assert fake.asked == lib["all"] - 1 + N_ROBOT
    session.get(Item, lib["robot"][0]).body = "Robot arm build log, rewritten with new servo notes"
    session.commit()
    q(session, user, 'where from:bob | jev "Is this about robots?" as bot')
    assert fake.asked == lib["all"] + N_ROBOT
    # answers travel with a saved set and can be filtered, sorted and shown
    assert q(session, user, "@rag | where p:>=0.9")["n"] == N_RAG and q(session, user, "@rag | where p:0.2..0.5")["n"] == 0
    mixed = q(session, user, 'all | jev "Is this about retrieval-augmented generation?" | sort p asc | head 1 | show id p')
    assert mixed["rows"][0]["p"] == 0.1
    assert q(session, user, 'all | jev "Is this about retrieval-augmented generation?" | where -p:>=0.9')["n"] == N_ROBOT + N_COOK


def test_jev_failure_midway_keeps_the_paid_part_in_the_ledger(session, user, lib, fake, monkeypatch):
    """A call that fails after some requests were answered: those answers are
    cached and billed, so the ledger must show them and the retry asks the rest."""
    fake.fail_after = 10
    message = err(session, user, 'all | jev "Is this about retrieval-augmented generation?"').message
    assert "connection dropped" in message and "$0.0100 was spent on 10 answers" in message
    row = session.scalars(select(SpendLedger).where(SpendLedger.operation == "jev_failed")).one()
    assert float(row.amount_usd) == pytest.approx(0.01) and row.meta["asked"] == 10
    fake.fail_after = None
    again = q(session, user, 'all | jev "Is this about retrieval-augmented generation?"')
    assert f"asked={lib['all'] - 11} cached=10" in again["text"]


def test_jev_score_budget_and_confirm(session, user, lib, fake, monkeypatch):
    scored = q(session, user, 'where from:ada | head 3 | jev score "How useful is this for building a RAG system?" as use | show id use')
    assert [r["use"] for r in scored["rows"]] == [0.95] * 3
    assert session.scalar(select(ScoreCacheRow.confidence).limit(1)) == 0.9
    assert "2 to 10 levels" in err(session, user, 'all | jev score "q?" "only one"').message
    # over the per-call budget: refused before anything is sent
    asked = fake.asked
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_run_budget_usd", 0.000001)
    assert "per-call Jev budget" in err(session, user, 'all | jev "Is this about cooking?"').message and fake.asked == asked
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_run_budget_usd", 0.5)
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_monthly_budget_usd", 0.000001)
    assert "monthly Jev budget" in err(session, user, 'all | jev "Is this about cooking?"').message and fake.asked == asked
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_monthly_budget_usd", 5.0)
    # many new questions: an estimate and a confirm token first
    monkeypatch.setattr(jev, "JEV_CONFIRM_ITEMS", 10)
    held = q(session, user, 'all | jev "Is this about cooking?" >= 0.9')
    assert "needs_confirm" in held["text"] and "est=$" in held["text"] and held["confirm"] and fake.asked == asked
    done = q(session, user, 'all | jev "Is this about cooking?" >= 0.9', confirm=held["confirm"])
    assert done["n"] == N_COOK - 1 and fake.asked == asked + lib["all"] - 1


@pytest.fixture
def filed(session, user, lib):
    """Categories to score against, one that only groups, and a facet."""
    ids = {path: category(session, user, path, description, **changes) for path, description, changes in (
        ("AI", "Artificial intelligence.", {"scorable": False}),
        ("AI/RAG", "Retrieval augmented generation: retrieving documents to ground answers.", {}),
        ("Robots", "Robot hardware builds.", {}), ("Kitchen", "Cooking at home.", {}))}
    taxonomy.save_facet(session, taxonomy.get_run(session, user.id), {"name": "Use", "description": "What it is good for.", "values": [
        {"name": "Dinner", "description": "Cook this."}, {"name": "Later", "description": "Robot to build."}]})
    session.commit()
    return ids


def test_score_labels(session, user, lib, fake, filed):
    judged = lib["all"] - 1  # one item is too thin
    dry = q(session, user, "all | score_labels")
    assert f"placed {judged} of {judged}" in dry["text"] and "AI/RAG  30" in dry["text"] and "Robots  6" in dry["text"] and "facet use/dinner  3" in dry["text"]
    assert "asked about 3 categories" in dry["text"] and "2 facet values" in dry["text"]  # the grouping category is not asked about
    assert fake.asked == judged * 5 and session.scalar(select(func.count()).select_from(ItemCategory)) == 0  # nothing is written without apply
    # Another cut-off, a scope, or applying it: the same answers, for free.
    assert "placed 0 of" in q(session, user, "all | score_labels >= 0.99")["text"]
    assert "placed 0 of" in q(session, user, 'where from:bob | score_labels scope "AI"')["text"]
    assert q(session, user, "all | score_labels | where p:>=0.8")["n"] == judged
    preview = q(session, user, "all | score_labels apply")
    assert "PREVIEW" in preview["text"] and preview["confirm"] and preview["spent_usd"] == 0 and fake.asked == judged * 5
    owner_rules(session, user, "AI/RAG", [lib["rag"][0]], "rejected")
    applied = confirmed(session, user, "all | score_labels apply")
    assert "filed=38 of=39" in applied["text"] and fake.asked == judged * 5
    rows = rows_of(session, filed["AI/RAG"])
    assert set(rows) == set(lib["rag"][1:]) and all((r.role, r.source, r.confidence) == ("primary", "classifier", 0.95) for r in rows.values())
    assert q(session, user, "where facet:use/dinner")["n"] == 3 and q(session, user, "where state:unscored")["n"] == 1
    assert q(session, user, "where origin:classifier conf:>0.9")["n"] == 38
    near = q(session, user, f"where id:{lib['rag'][0]} | show id state")["rows"][0]
    assert near["state"] == "unplaced"  # judged, and nothing else fits
    assert undo(applied["batch_id"]) == 204 and rows_of(session, filed["AI/RAG"]) == {}
    assert q(session, user, "where state:unscored")["n"] == lib["all"]  # what the round noted is undone with it


def test_score_labels_replaces_only_the_scorers_own_word(session, user, lib, fake, filed):
    confirmed(session, user, "all | score_labels apply")
    agent_files(session, user, "Kitchen", [lib["robot"][0]], "primary")
    session.execute(Item.__table__.update().where(Item.id.in_(lib["robot"][:2])).values(body="Cooking a long stew on a Sunday, slowly"))
    session.commit()
    q(session, user, "where from:bob | score_labels apply")
    robots, kitchen = rows_of(session, filed["Robots"]), rows_of(session, filed["Kitchen"])
    assert set(robots) == set(lib["robot"][2:])                       # both texts changed, so the scorer takes its word back
    assert kitchen[lib["robot"][0]].source == "agent" and kitchen[lib["robot"][1]].source == "classifier"


@pytest.mark.parametrize("round_", ["targets facets >= 0.9", "targets facets", 'scope "Robots"'])
def test_a_round_keeps_the_second_categories_it_did_not_ask_about(session, user, lib, fake, filed, round_):
    """The cut-off for a second category is for this round's answers, not for what an earlier round filed."""
    surer, pinned = lib["rag"][:2]
    for item_id, path, role, confidence in ((surer, "AI/RAG", "primary", 0.95), (surer, "Kitchen", "secondary", 0.87), (pinned, "AI/RAG", "primary", 0.82)):
        into = tree_of(session, user)
        taxonomy.label(session, into, [(item_id, str(into.find(path).stable_id), role, confidence)], "classifier")
    session.commit()
    owner_rules(session, user, "Kitchen", [pinned], role="primary")
    filing = lambda: sorted((r.item_id, r.category_id, r.role, r.source, r.confidence or 0) for r in session.scalars(  # noqa: E731
        select(ItemCategory).execution_options(populate_existing=True)))
    before = filing()
    assert len(before) == 4
    q(session, user, f"where id:{surer},{pinned} | score_labels {round_} apply")
    assert filing() == before
    noted = {s.item_id: s.doubtful for s in session.scalars(select(ItemEvalState).execution_options(populate_existing=True))}
    assert noted == {surer: ["cat:Kitchen"], pinned: ["cat:AI/RAG"]}  # still worth a look


def test_a_set_without_embeddings_says_so(session, user, lib, fake, filed):
    session.execute(delete(ItemEmbedding))
    session.commit()
    assert "no item in the set has enough text and an embedding (jobs: embed)" in q(session, user, "all | score_labels shortlist 1")["text"]
    assert "no item in the set has an embedding yet" in q(session, user, "all | groups")["text"]


def test_score_labels_which_one_and_how_well(session, user, lib, fake, filed):
    one = q(session, user, "where from:ada,bob | score_labels kind choice targets categories")
    assert "placed 36 of 36" in one["text"] and "AI/RAG  30" in one["text"] and fake.asked == 36  # one question an item
    session.execute(Item.__table__.update().where(Item.id == lib["robot"][0]).values(body="Nothing here about any of the subjects held"))
    session.commit()
    none = q(session, user, f"where id:{lib['robot'][0]} | score_labels kind choice targets categories apply")
    assert "placed 0 of 1" in none["text"]  # "none of these" files it nowhere
    graded = q(session, user, "where from:cy | score_labels kind score targets categories shortlist 1")
    assert "placed 3 of 3" in graded["text"] and "Kitchen  3" in graded["text"]
    monkey = err(session, user, 'all | score_labels scope "Nope"')
    assert "No category at Nope" in monkey.message and monkey.position == 25


def test_score_labels_choice_saves_needs_new_folder_on_dry_run_and_apply(session, user, lib, fake, filed):
    item_id = lib["robot"][0]
    session.execute(Item.__table__.update().where(Item.id == item_id).values(body="Substantive post about quantum circuits and qubits"))
    session.commit()
    orig = fake.answer

    def answer_with_new(question, words: str) -> Answer:
        if question.kind == "choice" and "quantum" in words.lower():
            assert "__new_category__" in question.options and "__none__" in question.options
            return Answer(None, "__new_category__", 0.85, {k: 0.85 if k == "__new_category__" else 0.02 for k in question.options})
        return orig(question, words)

    fake.answer = answer_with_new
    dry = q(session, user, f"where id:{item_id} | score_labels kind choice targets categories")
    assert "placed 0 of 1" in dry["text"] and "needs_new_folder: 1 items (saved @needs_new_folder)" in dry["text"]
    saved = session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder"))
    assert saved is not None and saved.item_ids == [item_id]
    assert q(session, user, "where @needs_new_folder")["n"] == 1

    applied = q(session, user, f"where id:{item_id} | score_labels kind choice targets categories new_as custom_gap apply")
    assert "placed 0 of 1" in applied["text"] and "needs_new_folder: 1 items (saved @custom_gap)" in applied["text"]
    custom = session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "custom_gap"))
    assert custom is not None and custom.item_ids == [item_id]
    assert session.scalar(select(func.count()).select_from(ItemCategory).where(ItemCategory.item_id == item_id)) == 0

    # Batch accumulation (v15.2): scoring a DIFFERENT item (rag[0]) preserves item_id in @needs_new_folder;
    # re-scoring item_id itself once it fits clears it from @needs_new_folder.
    fake.answer = orig
    q(session, user, f"where id:{lib['rag'][0]} | score_labels kind noul targets categories")
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == [item_id]
    q(session, user, f"where id:{lib['rag'][0]} | score_labels kind choice targets facets")
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == [item_id]
    q(session, user, f"where id:{lib['rag'][0]} | score_labels kind choice targets categories")
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == [item_id]
    # Updating item_id's text so it now matches Robots clears it from @needs_new_folder on re-score
    session.execute(Item.__table__.update().where(Item.id == item_id).values(body="Detailed guide on humanoid robotics and actuator control"))
    session.commit()
    q(session, user, f"where id:{item_id} | score_labels kind choice targets categories")
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == []


def test_score_labels_apply_preview_does_not_overwrite_source_set(session, user, lib, fake, filed):
    q(session, user, "where from:ada | as @needs_new_folder | count")
    before = list(session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids)
    assert len(before) == N_RAG
    pipeline = "@needs_new_folder | score_labels kind choice targets categories apply"
    preview = q(session, user, pipeline)
    assert "PREVIEW" in preview["text"] and preview["confirm"]
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == before
    assert session.scalar(select(func.count()).select_from(ItemCategory)) == 0
    done = q(session, user, pipeline, confirm=preview["confirm"])
    assert f"filed={N_RAG} of={N_RAG}" in done["text"]
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == []


def test_score_labels_preserves_unresolved_source_members_and_creates_empty_skipped_set(session, user, lib, fake, filed):
    item_a, item_b = sorted(lib["rag"][:2])
    q(session, user, f"where id:{item_a},{item_b} | as @needs_new_folder | count")
    fake.fail_after = 1  # item_a is answered and resolved; item_b fails and must remain for retry
    q(session, user, "@needs_new_folder | score_labels kind choice targets categories apply")
    assert session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_new_folder")).item_ids == [item_b]

    # A batch whose items lack embeddings still creates an empty gap set so later unions never fail.
    fake.fail_after = None
    session.execute(delete(ItemEmbedding))
    session.commit()
    q(session, user, f"where id:{item_a} | score_labels kind choice targets categories shortlist 1 new_as empty_batch")
    assert q(session, user, "where @empty_batch")["n"] == 0


# --- Enriching --------------------------------------------------------------
def test_a_facet_round_leaves_what_the_category_round_noted(session, user, lib, fake, filed):
    confirmed(session, user, "all | score_labels targets categories >= 0.96 apply")  # nothing is sure enough, all is judged
    noted = lambda: {s.item_id: (s.evaluated_hash, s.near_misses) for s in session.scalars(  # noqa: E731
        select(ItemEvalState).execution_options(populate_existing=True))}
    before = noted()
    assert q(session, user, "where state:unplaced")["n"] == len(before) == lib["all"] - 1 and all(h and near for h, near in before.values())
    confirmed(session, user, "all | score_labels targets facets >= 0.96 apply")
    assert noted() == before and q(session, user, "where state:unplaced")["n"] == lib["all"] - 1


def test_facets_a_round_would_write_are_counted_and_confirmed(session, user, lib, fake, filed):
    text = "all | score_labels targets facets apply"
    held = q(session, user, text)
    owner_rules_value(session, user, "use/dinner", [lib["cook"][0]], "rejected")  # what would be written is no longer what was shown
    assert q(session, user, text, confirm=held["confirm"])["confirm"] and q(session, user, "where facet:use/dinner")["n"] == 0
    assert f"filed={N_COOK - 2 + N_ROBOT} of={lib['all'] - 1}" in confirmed(session, user, text)["text"]
    assert q(session, user, "where facet:use/dinner")["n"] == N_COOK - 2


def test_enrich_fetch_reads_links_once(session, user, lib, monkeypatch):
    from constella.enrich import LinkMeta

    from kosha.pipeline import enrichment

    asked = []

    def pages(urls):
        asked.append(urls)
        return [LinkMeta(url=u, status="ok", title="Six-axis arm", description="Drawings and firmware for a printable arm") for u in urls]

    monkeypatch.setattr(enrichment, "_fetch", pages)
    link = session.scalars(select(ItemLink)).one()
    first = q(session, user, "all | enrich fetch")
    session.expire_all()
    assert "tried=1 filled=1 failed=0 left=0" in first["text"] and asked == [["https://github.com/acme/arm"]]
    assert (link.title, link.description) == ("arm", "Drawings and firmware for a printable arm")  # what was held stays
    assert "printable arm" in jev.item_texts(session, user.id, [lib["robot"][0]])[lib["robot"][0]]
    assert "tried=0" in q(session, user, "all | enrich fetch")["text"]


def test_enrich_describe_asks_first_and_pays_once(session, user, lib, monkeypatch):
    from constella import enrich

    from kosha import llm

    calls = []

    def describe(items, *, dry_run, cache, max_usd, **options):
        keys = {i.id: f"k{i.id}" for i in items}
        known = cache.get_many(keys.values())
        todo = [i.id for i in items if keys[i.id] not in known]
        run = enrich.DescribeRun(dry_run, cached=len(known), requests=1 if todo else 0)
        if dry_run:
            run.unsent_ids, run.usd = todo, 0.002 * len(todo)
            return run
        calls.append(todo)
        cache.put_many({keys[i]: f"A line about {i}" for i in todo})
        run.lines, run.usd = {i.id: f"A line about {i.id}" for i in items}, 0.001 * len(todo)
        return run

    monkeypatch.setattr(llm.enrich, "describe", describe)
    monkeypatch.setattr(llm, "_api_key", lambda *a, **k: "a-key")
    text = "where from:bob | enrich describe max 0.1"
    held = q(session, user, text)
    assert "needs_confirm" in held["text"] and "6 items" in held["text"] and "at most $0.0120" in held["text"] and not calls
    done = q(session, user, text, confirm=held["confirm"])
    assert "described=6" in done["text"] and done["spent_usd"] == pytest.approx(0.006) and len(calls[0]) == 6
    one = lib["robot"][0]
    assert f"A line about {one}" in jev.item_texts(session, user.id, [one])[one]  # the scorer reads it
    row = session.scalars(select(SpendLedger).where(SpendLedger.operation == "describe")).one()
    assert float(row.amount_usd) == pytest.approx(0.006)
    again = q(session, user, text)  # nothing new to send: no token, no money
    assert again["confirm"] is None and again["spent_usd"] == 0 and calls[-1] == []
    assert undo(done["batch_id"]) == 204
    session.expire_all()
    assert "A line about" not in jev.item_texts(session, user.id, [one])[one]


def test_a_paid_line_that_cannot_be_cached_does_not_stop_the_call(user, monkeypatch):
    """`describe` would raise, and the ledger would never hear of a batch the provider has billed."""
    def down():
        raise OperationalError("INSERT", {}, Exception("server closed the connection"))

    monkeypatch.setattr(jev, "SessionLocal", down)
    jev.PostgresEnrichCache(user.id).put_many({"k": "A line"})


def test_enrich_annotate(session, user, lib):
    one = lib["thin"]
    assert one not in jev.item_texts(session, user.id, [one])
    noted = q(session, user, f'where id:{one} | enrich annotate "A greeting from the cooking group, nothing more"')
    session.expire_all()
    assert "cooking group" in jev.item_texts(session, user.id, [one])[one]  # enough to judge now
    assert "agent_note: A greeting" in q(session, user, f"where id:{one} | explore")["text"]
    assert undo(noted["batch_id"]) == 204
    session.expire_all()
    assert one not in jev.item_texts(session, user.id, [one])
    assert "at most 300" in err(session, user, f'where id:{one} | enrich annotate "{"x" * 301}"').message


# --- Writes -----------------------------------------------------------------
def test_small_write_applies_directly_with_jev_confidence(session, user, lib):
    rag = category(session, user, "AI/RAG")
    hand, removed, mine = lib["rag"][:3]
    owner_rules(session, user, "AI/RAG", [hand])
    owner_rules(session, user, "AI/RAG", [removed], "rejected")
    agent_files(session, user, "AI/RAG", [mine], confidence=0.5)
    result = q(session, user, 'where from:ada | sort likes asc | head 10 | jev "about retrieval augmented generation?" >= 0.9 | label "AI/RAG"')
    assert result["confirm"] is None and result["batch_id"] and "new=7 already=1 by_hand=1 rejected_by_you=1" in result["text"]
    rows = rows_of(session, rag)
    assert (rows[hand].source, rows[hand].role) == ("human", "primary")  # never touched
    assert removed not in rows  # never put back
    assert rows[mine].confidence == 0.95
    fresh = rows[lib["rag"][5]]
    assert (fresh.source, fresh.confidence, fresh.role) == ("agent", 0.95, "primary")
    # one undo batch puts everything back
    assert undo(result["batch_id"]) == 204
    rows = rows_of(session, rag)
    assert set(rows) == {hand, mine} and rows[mine].confidence == 0.5
    assert session.scalar(select(HumanDecision.decision).where(HumanDecision.item_id == removed)) == "rejected"


def test_large_write_previews_then_needs_the_token(session, user, lib, monkeypatch):
    text = 'where from:ada | label "AI/RAG" describe "Retrieval for language models"'
    preview = q(session, user, text)
    assert "PREVIEW" in preview["text"] and "30 items: new=30" in preview["text"]
    assert preview["text"].count("@ada") == executor.PREVIEW_SAMPLES and preview["confirm"].startswith("c_")
    assert session.scalar(select(func.count()).select_from(Category)) == 0 and session.scalar(select(func.count()).select_from(ItemCategory)) == 0
    # a token for another write, a forged one, or the same one after the set changed: a new preview, nothing written
    other = q(session, user, 'where from:ada | label "AI/Other" describe "Something else"')["confirm"]
    for bad in (other, "c_ffffffffff_deadbeef", "nonsense"):
        again = q(session, user, text, confirm=bad)
        assert "does not match" in again["text"] and again["batch_id"] is None
    changed = q(session, user, text.replace("| label", "| head 29 | label"), confirm=preview["confirm"])
    assert "PREVIEW" in changed["text"] and session.scalar(select(func.count()).select_from(ItemCategory)) == 0
    monkeypatch.setattr(confirming.time, "time", lambda: 10**10)  # an expired token
    assert "PREVIEW" in q(session, user, text, confirm=preview["confirm"])["text"]
    monkeypatch.undo()
    done = q(session, user, text, confirm=preview["confirm"])
    assert "new=30" in done["text"] and "(new, proposed)" in done["text"] and done["batch_id"]
    created = {c.name: c for c in session.scalars(select(Category))}
    assert created["RAG"].status == created["AI"].status == "proposed" and created["RAG"].origin == "agent"
    assert created["RAG"].parent_id == created["AI"].id and len(rows_of(session, created["RAG"].id)) == N_RAG


def test_roles_facets_unlabel_state_list_and_view(session, user, lib, filed):
    a, b = lib["rag"][:2]
    agent_files(session, user, "AI/RAG", [a, b], "primary")
    owner_rules(session, user, "Robots", [b], role="primary")
    role = lambda item, path: getattr(rows_of(session, filed[path]).get(item), "role", None)  # noqa: E731
    assert (role(b, "Robots"), role(b, "AI/RAG")) == ("primary", "secondary")  # the owner's pin leads
    moved = q(session, user, f'where id:{a},{b} | label "Kitchen" role primary')
    assert "new=2 already=0 by_hand=0 rejected_by_you=0 over_limit=0" in moved["text"]
    assert (role(a, "Kitchen"), role(a, "AI/RAG")) == ("primary", "secondary")
    # b has two at most and the owner's stays first, so the agent's newer word takes the place of its older one
    assert (role(b, "Robots"), role(b, "Kitchen"), role(b, "AI/RAG")) == ("primary", "secondary", None)
    assert undo(moved["batch_id"]) == 204 and (role(a, "Kitchen"), role(a, "AI/RAG"), role(b, "AI/RAG")) == (None, "primary", "secondary")

    taken = q(session, user, f'where id:{a},{b} | unlabel "Robots"')
    assert "removed=0 by_hand=1" in taken["text"] and role(b, "Robots") == "primary"
    assert "removed=2" in q(session, user, f'where id:{a},{b} | unlabel "AI/RAG"')["text"] and role(a, "AI/RAG") is None

    assert "new=4" in q(session, user, 'where from:cy | facet "use/dinner"')["text"]
    assert q(session, user, "where facet:use/dinner facet:use/later")["n"] == 4 and "use/dinner  4" in q(session, user, "all | count by facet")["text"]
    assert "facet_only  4" in q(session, user, "all | count by state")["text"]
    assert "removed=4" in q(session, user, 'where from:cy | unfacet "use/dinner"')["text"] and q(session, user, "where facet:use/dinner")["n"] == 0

    starred = q(session, user, "where from:bob | star")
    assert "changed=6" in starred["text"] and q(session, user, "where is:starred")["n"] == N_ROBOT
    q(session, user, "where from:bob | head 2 | archive")
    assert q(session, user, "where from:bob")["n"] == N_ROBOT - 2 and q(session, user, "where is:archived | unarchive")["n"] == 2
    assert q(session, user, "where from:bob | read")["n"] == N_ROBOT and q(session, user, "where is:unread from:bob")["n"] == 0
    q(session, user, "where from:bob | unstar")
    assert q(session, user, "where is:starred")["n"] == 0

    listed = q(session, user, 'where from:bob | head 3 | list "To build"')
    assert "added=3" in listed["text"] and "added=3 already=3" in q(session, user, 'where from:bob | list "To build"')["text"]
    assert q(session, user, 'where list:"To build"')["n"] == N_ROBOT and session.scalar(select(func.count()).select_from(List)) == 1
    undo(listed["batch_id"])
    assert session.scalar(select(func.count()).select_from(ListItem)) == 3

    q(session, user, 'where from:bob type:video | sort likes asc | save view "Robot videos"')
    assert session.scalar(select(SavedView.query).where(SavedView.name == "Robot videos")) == "from:bob type:video sort:likes-asc"
    assert "filter and a sort only" in err(session, user, 'where from:bob | head 2 | save view "x"').message


# --- Organization runs ------------------------------------------------------
def test_a_trial_leaves_the_library_alone(session, user, lib, client, filed, monkeypatch):
    owner_rules(session, user, "Kitchen", [lib["cook"][0]])
    main = taxonomy.active_run_id(session, user.id)
    run = runs.start(session, user.id, "trial", "label-by-label", budget_usd=1.0)
    question = 'jev "about retrieval or robots?"'
    confirmed(session, user, f'where from:ada | {question} | label "AI/RAG" role primary', run_id=run.id)
    q(session, user, f'where from:bob | {question} | label "Machines" role primary describe "Robot things"', run_id=run.id)
    # the trial sees its own filing; the library and the app's views do not
    assert q(session, user, 'where category:"AI/RAG"', run_id=run.id)["n"] == N_RAG
    assert q(session, user, "where state:uncategorized", run_id=run.id)["n"] == N_COOK
    assert q(session, user, "where state:uncategorized")["n"] == lib["all"] - 1 and q(session, user, 'where category:"AI/RAG"')["n"] == 0
    assert 'No category' in err(session, user, "where category:Machines").message
    assert client.get("/api/stats").json()["uncategorized"] == lib["all"] - 1
    assert client.get(f"/api/items/{lib['rag'][0]}").json()["categories"] == []
    status = runs.status(session, user.id, run)
    assert status["coverage"] == pytest.approx(36 / 40) and status["categories"] == 5 and status["unscored"] == N_COOK
    assert status["spend_usd"] == pytest.approx(0.036) and status["budget_usd"] == 1.0
    assert f"run={run.id} $0.0360/$1.00" in q(session, user, "all | count", run_id=run.id, reason="how far along")["text"]
    # every step is on the run's page, with the reason that was given
    page = client.get(f"/api/runs/{run.id}/trace")
    assert page.status_code == 200 and "how far along" in page.text and "allow-same-origin" not in page.headers["content-security-policy"] and "default-src 'none'" in page.text
    assert client.get(f"/api/runs/{main}/trace").status_code == 404
    # A page read once still shows a step that came right after, though no later step pushes it out.
    q(session, user, "all | count", run_id=run.id, reason="one more look")
    assert "one more look" in client.get(f"/api/runs/{run.id}/trace").text
    # When writing it goes wrong, whatever the reason, the page of some moments ago is served.
    with monkeypatch.context() as broken:
        broken.setattr(RunTrace, "_write_page", lambda self: 1 / 0)
        assert "one more look" in client.get(f"/api/runs/{run.id}/trace").text
    assert trace_writer.PAGE_EVERY_S > 0  # a library's own setting, for every trace in this process
    # a run's own budget is a hard stop
    run.params = {**run.params, "budget_usd": 0.0361}
    session.commit()
    assert "would pass run" in err(session, user, 'all | jev "about cooking?"', run_id=run.id).message
    other = runs.start(session, user.id, "second", "groups-first")
    table = runs.compare(session, user.id, [run.id, other.id])
    assert "coverage: 0.9 | 0.0" in table and "strategy: label-by-label | groups-first" in table
    closed = runs.close(session, user.id, run)
    assert closed["status"] == "review" and float(session.get(type(run), run.id).spend_usd) == pytest.approx(0.036)
    # promote: a preview, then the library is this run, and what an agent proposed in it is approved
    preview = runs.promote(session, user.id, run)
    assert not preview["applied"] and preview["newly_placed"] == 36 and preview["decisions_kept"] == 1
    assert taxonomy.active_run_id(session, user.id) == main
    assert runs.promote(session, user.id, run, preview["confirm_token"])["applied"]
    assert q(session, user, 'where category:"AI/RAG" origin:agent')["n"] == N_RAG and q(session, user, "where category:Kitchen origin:human")["n"] == 1
    assert session.scalar(select(Category.status).where(Category.name == "Machines")) == "approved"
    assert "No open trial run" in err(session, user, "all | count", run_id=main).message


# --- Routes -----------------------------------------------------------------
def test_query_route(client, lib):
    body = client.post("/api/query", json={"q": "where from:bob | count by author"}).json()
    assert body["n"] == N_ROBOT and body["text"].startswith(f"n={N_ROBOT} spent=$0.0000") and body["stages"][0]["out"] == N_ROBOT
    bad = client.post("/api/query", json={"q": "all | haed 3"})
    assert bad.status_code == 422 and bad.json()["detail"]["position"] == 6
    preview = client.post("/api/query", json={"q": 'where from:ada | label "T" describe "Things"'}).json()
    applied = client.post("/api/query", json={"q": 'where from:ada | label "T" describe "Things"', "confirm": preview["confirm"]}).json()
    assert applied["batch_id"] and client.post(f"/api/undo/{applied['batch_id']}").status_code == 204


def test_jev_check_route(client, lib, fake):
    body = {"q": "from:ada,bob", "question": "Is this about robots?", "threshold": 0.8}
    dry = client.post("/api/jev/check", json={**body, "dry_run": True}).json()
    assert dry["n"] == N_RAG + N_ROBOT and dry["estimate_usd"] > 0 and fake.asked == 0
    done = client.post("/api/jev/check", json=body).json()
    assert done["kept"] == N_ROBOT and done["spent_usd"] == pytest.approx(0.036) and fake.asked == 36
    page = client.get("/api/items", params={"q": "from:ada,bob", "snapshot_id": done["snapshot_id"]}).json()
    assert page["total"] == N_ROBOT and {i["id"] for i in page["items"]} == set(lib["robot"]) and page["items"][0]["score"] == 0.95
    assert client.post("/api/jev/check", json={**body, "dry_run": True}).json()["estimate_usd"] == 0  # all cached now
    assert client.post("/api/jev/check", json={**body, "q": "frm:x"}).status_code == 422


# --- add_item and MCP -------------------------------------------------------
def test_page_fetch_rules():
    assert not add_item_module.public_https("http://example.com/")  # https only
    assert not add_item_module.public_https("https://example.com:99999/a")  # a port that cannot be: refused, not raised
    for private in ("https://127.0.0.1/", "https://localhost/", "https://10.0.0.5/x", "https://169.254.169.254/latest", "https://[::1]/"):
        assert not add_item_module.public_https(private), private
    assert add_item_module.fetch_page_meta("https://127.0.0.1:8000/api/health") == {}
    page = '<html><head><title>Plain &amp; simple</title><meta content="About pgvector" name="description"><meta property="og:title" content="OG title"></head>'
    assert add_item_module.page_meta(page, "https://example.com/a") == {"title": "OG title", "description": "About pgvector", "image": None}
    # an attribute-first tag before the wanted one must not leak into it; a bot check's title is no title
    page = '<head><meta content="ie=edge" http-equiv="x-ua-compatible"/><title>Plain &amp; simple</title><meta property="og:image" content="/a.png"></head>'
    assert add_item_module.page_meta(page, "https://example.com/a") == {"title": "Plain & simple", "description": None, "image": "https://example.com/a.png"}
    assert add_item_module.page_meta("<title>Client Challenge</title>", "https://example.com/") == {}


def rpc(client, method, params=None, **headers):
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                           headers={"Accept": "application/json, text/event-stream", **headers})
    return response


def call(client, tool, **arguments):
    result = rpc(client, "tools/call", {"name": tool, "arguments": arguments}).json()["result"]
    assert "structuredContent" not in result  # the text is not sent twice
    return result["content"][0]["text"]


def test_mcp_smoke(user, lib, session, monkeypatch):
    monkeypatch.setattr(add_item_module, "fetch_page_meta", lambda url: {"title": "A page about servos", "description": "Torque tables"})
    with TestClient(app, base_url="http://127.0.0.1:8000") as http:
        assert rpc(http, "tools/list").status_code == 401
        assert rpc(http, "tools/list", Authorization="Bearer wrong").status_code == 401
        http.headers["Authorization"] = f"Bearer {API_TOKEN}"
        tools = {t["name"]: t for t in rpc(http, "tools/list").json()["result"]["tools"]}
        assert set(tools) == {"query", "taxonomy", "intent", "edit_item", "add_item", "jobs", "runs"}
        assert 'jev "about RAG / retrieval-augmented generation?" >= 0.9 | label "AI/RAG"' in tools["query"]["description"]

        assert call(http, "query", pipeline="where from:bob | count by author").startswith(f"n={N_ROBOT} spent=$0.0000")
        assert call(http, "query", pipeline="all | haed 2").startswith('ERROR at character 6: Unknown stage "haed"')
        write = 'where from:ada | label "AI/RAG" describe "Retrieval"'
        token = call(http, "query", pipeline=write).split('confirm="')[1].split('"')[0]
        assert "new=30" in call(http, "query", pipeline=write, confirm=token)

        tree = call(http, "taxonomy", operations=[
            {"op": "describe", "path": "AI/RAG", "description": "Retrieval augmented generation"},
            {"op": "create", "path": "AI/Agents", "description": "Coding agents"},
            {"op": "rename", "path": "AI/Agents", "name": "Coding agents"},
            {"op": "move", "path": "AI/Coding agents", "parent": ""},
            {"op": "merge", "path": "Coding agents", "into": "AI/RAG"},
            {"op": "create", "path": "Robots", "description": "Robot builds"},
            {"op": "create_facet", "name": "Use", "description": "What for", "values": [{"name": "Try", "description": "Try this"}]},
            {"op": "delete", "path": "Nope"}, {"op": "create", "path": "Never", "description": "Not reached"}])
        assert "create AI/Agents: ok" in tree and "merge Coding agents into AI/RAG: ok" in tree and "FAILED delete Nope" in tree and "Never" not in tree
        assert "RAG  30" in tree and "Retrieval augmented generation" in tree and "[proposed]" in tree and "use/try" in tree
        assert "Unknown op" in call(http, "taxonomy", operations=[{"op": "approve", "path": "AI"}])  # approving is the owner's

        asked = call(http, "intent", action="ask_user", question="Are robot kits to buy or to build?", context="It splits 6 posts",
                     options=[{"label": "Buy", "description": "Finished kits"}, {"label": "Build", "description": "Plans and parts"}], samples=[lib["robot"][0]])
        assert "[open] Are robot kits" in asked and "~/.local/share/smriti-memory/profile.md" in asked  # the path itself, never read here
        number = int(asked.split("question=")[1].split()[0])
        assert f"question={number}" in call(http, "intent")
        assert "Not an option" in call(http, "intent", action="answer", id=number, selected=["Rent"])
        assert "answer: Build / with kids" in call(http, "intent", action="answer", id=number, selected=["Build"], text="with kids", rule="Plans count")
        assert "no open questions" in call(http, "intent") and "rule: Plans count" in call(http, "intent", status="answered")

        added = call(http, "add_item", url="https://example.com/servos", note="for the arm", categories=["Robots"])
        assert added.startswith("added item ") and "A page about servos" in added
        item_id = int(added.split()[2].rstrip(":"))
        assert call(http, "add_item", url="https://example.com/servos").startswith(f"already held item {item_id}")
        assert call(http, "add_item").startswith("ERROR: Give a url or some text")
        assert "changed summary, starred, primary_category" in call(http, "edit_item", id=item_id, summary="Servo torque tables", starred=True, primary_category="Robots")
        assert f"{item_id} | web | Servo torque tables | Robots*" in call(http, "query", pipeline="where source:web is:starred torque | show id source summary categories")

        # edit_item keeps what it replaces: undo puts the owner's note, summary and star back
        edited = call(http, "edit_item", id=item_id, note="agent note", summary="agent summary", starred=False)
        assert "changed note, summary, starred batch=" in edited
        assert "undone" in call(http, "runs", action="undo", batch=int(edited.split("batch=")[1].split()[0]))
        assert f"{item_id} | Servo torque tables" in call(http, "query", pipeline=f"where id:{item_id} is:starred | show id summary")

        assert "saved=41" in call(http, "jobs") and "no_embedding=1" in call(http, "jobs", action="status")
        assert "own_text=" in call(http, "jobs", action="summarize")
        started = call(http, "runs", action="start", name="trial", strategy="groups")
        run_id = int(started.split()[0].split("=")[1])
        assert "Robots" in call(http, "taxonomy", run=run_id)  # a trial starts from the library's categories
        assert "coverage=0.0" in call(http, "runs", action="status", run=run_id) and "closed:" in call(http, "runs", action="close", run=run_id)
        assert "PREVIEW" in call(http, "runs", action="promote", run=run_id) and f"run={run_id}" in call(http, "runs", action="list")
    web = session.get(Item, item_id)
    assert (web.source, web.title, web.note, web.summary_method, web.url) == ("web", "A page about servos", "for the arm", "agent", "https://example.com/servos")


# --- Pre-deploy review fixes ------------------------------------------------
def test_run_budget_is_never_none_and_never_over_the_owners_maximum(session, user, lib, fake, monkeypatch):
    plain = runs.start(session, user.id, "no budget given", "x")
    assert plain.params["budget_usd"] == DEFAULT_SETTINGS["jev_run_budget_usd"]
    greedy = runs.start(session, user.id, "asks for a lot", "x", budget_usd=100.0)
    assert greedy.params["budget_usd"] == DEFAULT_SETTINGS["jev_run_max_budget_usd"]
    assert q(session, user, 'where from:bob | jev "Is this about robots?"', run_id=plain.id)["n"] == N_ROBOT  # was a TypeError
    greedy.params = {"name": "old row", "budget_usd": None}  # a run started before the fix
    session.commit()
    expected_budget = f"/${DEFAULT_SETTINGS['jev_run_budget_usd']:.2f}"
    assert expected_budget in q(session, user, 'where from:cy | jev "Is this about cooking?"', run_id=greedy.id)["text"]
    # the per-call budget holds inside a run too
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_run_budget_usd", 0.000001)
    asked = fake.asked
    assert "per-call Jev budget" in err(session, user, 'all | jev "Is this about pasta?"', run_id=plain.id).message and fake.asked == asked


def test_jev_reserves_its_estimate_while_the_call_runs(session, user, lib, fake, monkeypatch):
    """Check and reserve happen under one lock: a second call made while the
    first is still at Jev sees the first one's estimate in the month's spend."""
    from kosha.db import SessionLocal

    seen = []

    def meanwhile():
        fake.during = lambda: None
        with SessionLocal() as other:
            seen.append(jev.month_spend(other, user.id))
            with pytest.raises(jev.BudgetError, match="monthly"):
                jev.ask(other, user.id, [(executor.Question("noul", "Is this about robots?"), 1, "robot text long enough")], "jev")

    fake.during = meanwhile
    monkeypatch.setitem(DEFAULT_SETTINGS, "jev_monthly_budget_usd", 0.0061)  # room for one such call, not two
    monkeypatch.setattr(jev.cj, "estimate_uncached", lambda client, pairs, cache, layout: Spend(usd=0.001 * len(pairs), asked=len(pairs)))
    assert q(session, user, 'where from:bob | jev "Is this about robots?"')["n"] == N_ROBOT
    assert seen == [pytest.approx(0.006)]
    row = session.scalars(select(SpendLedger).where(SpendLedger.provider == "jev")).one()
    assert float(row.amount_usd) == pytest.approx(0.006) and "provisional" not in row.meta and row.meta["asked"] == N_ROBOT


def test_confirm_tokens_are_bound_to_what_they_confirm(session, user, lib, fake, monkeypatch):
    # spend: the token names how many questions are new and the estimate; a changed cache makes it stale
    monkeypatch.setattr(jev, "JEV_CONFIRM_ITEMS", 10)
    held = q(session, user, 'all | jev "Is this about cooking?"')
    q(session, user, 'where from:cy | jev "Is this about cooking?"')
    again = q(session, user, 'all | jev "Is this about cooking?"', confirm=held["confirm"])
    assert "needs_confirm" in again["text"] and again["confirm"] != held["confirm"]
    assert "needs_confirm" not in q(session, user, 'all | jev "Is this about cooking?"', confirm=again["confirm"])["text"]
    # a scoring round: another cut-off files other items, so its token is another one
    category(session, user, "Kitchen", "Cooking at home.")
    monkeypatch.setattr(jev, "JEV_CONFIRM_ITEMS", 2000)
    monkeypatch.setattr(executor, "WRITE_DIRECT_MAX", 1)
    held = q(session, user, "where from:cy | score_labels apply")
    owner_rules(session, user, "Kitchen", [lib["cook"][0]], "rejected")
    assert q(session, user, "where from:cy | score_labels apply", confirm=held["confirm"])["batch_id"] is None


def test_save_view_does_not_replace_a_view_without_confirm(session, user, lib):
    q(session, user, 'where from:bob | save view "Mine"')
    held = q(session, user, 'where from:ada | save view "Mine"')
    assert "PREVIEW" in held["text"] and "from:bob" in held["text"] and held["confirm"]
    assert session.scalar(select(SavedView.query).where(SavedView.name == "Mine")) == "from:bob"
    assert "PREVIEW" not in q(session, user, 'where from:bob | save view "Mine"')["text"]  # the same filter again is no change
    q(session, user, 'where from:ada | save view "Mine"', confirm=held["confirm"])
    assert session.scalar(select(SavedView.query).where(SavedView.name == "Mine")) == "from:ada"


def test_pipeline_text_is_capped_and_answer_tests_are_linear(session, user, lib, client):
    import time

    long = "where " + "id:1 " * 1000
    assert "at most 4000 characters" in err(session, user, long).message
    assert client.post("/api/query", json={"q": long}).status_code == 422
    started = time.perf_counter()
    executor._answer_tests(executor.Ctx(session, user.id, ""), executor.Stage("where", "p:" + "1" * 200_000 + "x", 0, 6))
    assert time.perf_counter() - started < 1  # the old pattern needed minutes for this
    q(session, user, 'all | jev "Is this about retrieval-augmented generation?" | as @r')
    assert q(session, user, "@r | where p:>=.9")["n"] == N_RAG and q(session, user, "@r | where p:0.05..0.5")["n"] == N_ROBOT + N_COOK - 1


def test_mcp_changes_to_the_owners_categories_need_confirm(session, user, lib):
    from kosha import mcp_server

    a = lib["rag"][0]
    category(session, user, "Real/Child", status="proposed", origin="agent")
    session.execute(Category.__table__.update().where(Category.name == "Real").values(status="approved", origin="human"))
    category(session, user, "Mine", status="proposed", origin="agent")
    owner_rules(session, user, "Real", [a])
    op = lambda run=None, **kw: mcp_server._taxonomy_op(session, user, run, kw)  # noqa: E731
    names = lambda run=None: {tree_of(session, user, run).path(s) for s in tree_of(session, user, run).categories}  # noqa: E731

    # the owner's category: a preview with counts, nothing changed, and a token that fits only this operation
    held = op(op="rename", path="Real", name="Fake")
    assert held.startswith("PREVIEW rename Real") and "1 of them made or approved by the owner, and 1 posts" in held
    token = held.split('"confirm": "')[1].split('"')[0]
    session.rollback()
    assert op(op="describe", path="Real", description="Else", confirm=token).startswith("PREVIEW")
    session.rollback()
    assert op(op="rename", path="Real", name="Fake", confirm=token) == "rename Real: ok" and names() == {"Fake", "Fake/Child", "Mine"}
    # the agent's own is changed at once, until the owner pins something there
    assert op(op="rename", path="Mine", name="Yours") == "rename Mine: ok"
    owner_rules(session, user, "Yours", [a])
    assert op(op="delete", path="Yours").startswith("PREVIEW")
    session.rollback()
    # a facet of the owner's counts by itself, also when an agent made every value in it (or there is none)
    run = taxonomy.get_run(session, user.id)
    taxonomy.save_facet(session, run, {"name": "Use", "description": "What for."})
    session.commit()
    assert op(op="add_value", facet="use", name="Try", description="Try this") == "add_value use/Try: ok"
    for change in ({"op": "update_facet", "description": "Else"}, {"op": "delete_facet"}):
        assert op(facet="use", **change).startswith(f"PREVIEW {change['op']} use") and [f.description for f in tree_of(session, user).facets.values()] == ["What for."]
        session.rollback()
    assert op(op="create_facet", name="Mood", description="How it feels", values=[{"name": "Calm", "description": "Calm"}]).endswith("ok")
    assert op(op="delete_facet", facet="mood") == "delete_facet mood: ok"  # the agent's own
    # in a trial everything applies at once, and the library does not move
    trial = runs.start(session, user.id, "trial", "x").id
    assert op(trial, op="move", path="Yours", parent="Fake") == "move Yours: ok"
    assert names(trial) == {"Fake", "Fake/Child", "Fake/Yours"} and names() == {"Fake", "Fake/Child", "Yours"}


def test_rerank_stage_and_similar_default(session, user, lib, monkeypatch):
    seen = []

    def fake_rerank(session_, user_id, text, ids, method):
        seen.append((text, method, len(ids)))
        return ids[::-1], {i: n / len(ids) for n, i in enumerate(ids)}, 0.0005

    monkeypatch.setattr(executor.reranking, "rerank_with_cost", fake_rerank)
    plain = q(session, user, 'all | hybrid "retrieval" | head 5 | show id')
    out = q(session, user, 'all | hybrid "retrieval" | head 5 | rerank jev top 2 | show id score')
    # The text of the stage before it; the head reversed; the cost on the stage and in the total.
    assert seen == [("retrieval", "jev", 5)] and [r["id"] for r in out["rows"]] == [r["id"] for r in plain["rows"]][::-1][:2]
    assert out["rows"][0]["score"] == 0.8 and out["spent_usd"] == 0.0005 and "rerank 5→2 $0.0005 (jev judged=5)" in out["text"]
    q(session, user, 'where from:bob | rerank "robot arms"')
    assert seen[-1] == ("robot arms", "voyage", N_ROBOT)
    assert "needs a text" in err(session, user, "all | rerank voyage").message

    def broken(*args):
        raise executor.reranking.RerankError("VOYAGE_API_KEY is not set")

    monkeypatch.setattr(executor.reranking, "rerank_with_cost", broken)
    assert "unavailable" in err(session, user, 'all | rerank "x"').message

    # `similar` keeps SIMILAR_TOP_N unless `top N` or a following `head N` asks for more.
    monkeypatch.setattr(engine, "SIMILAR_TOP_N", 3)
    assert q(session, user, f"all | similar {lib['rag'][0]}")["n"] == 3
    assert q(session, user, f"all | similar {lib['rag'][0]} | head 7")["n"] == 7
    assert q(session, user, f"all | similar {lib['rag'][0]} | head 2")["n"] == 2
    assert q(session, user, f"all | similar {lib['rag'][0]} top 9")["n"] == 9
    assert search_total(session, user, f"similar:{lib['rag'][0]}") == 3


def search_total(session, user, text):
    return engine.search(session, user.id, text, weak=True)["total"]
