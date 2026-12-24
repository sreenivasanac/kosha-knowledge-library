"""Filters compiled to SQL, ranking, snapshots, suggest and the search routes,
on a small seeded library."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from kosha.config import EMBEDDING_DIM
from kosha.db import SessionLocal
from kosha.db import engine as database
from kosha import taxonomy_service as taxonomy
from kosha.models import (
    Collection,
    Item,
    ItemEvalState,
    ItemCollection,
    ItemEmbedding,
    ItemLink,
    ItemMedia,
    ItemRelation,
    ResultSet,
    SearchHistory,
)
from kosha.search import engine
from kosha.search.embeddings import DOC_MODEL
from kosha.search.engine import rrf, search
from kosha.search.index import reindex
from kosha.search.query import QueryError, compile_filter, parse
from kosha.search.suggest import suggest
from kosha.summaries import METHOD_OWN_TEXT, METHOD_RULE, summarize

NOW = datetime.now(UTC)


def axis(n: int) -> list[float]:
    """A unit vector along dimension n: two of them are orthogonal."""
    return [1.0 if i == n else 0.0 for i in range(EMBEDDING_DIM)]


def blend(*parts: tuple[int, float]) -> list[float]:
    vector = [0.0] * EMBEDDING_DIM
    for n, weight in parts:
        vector[n] = weight
    return vector


@pytest.fixture
def library(session, user):
    """Six saved items, one archived, one context item; returns {name: id}."""
    def item(source_id, body, handle="ada", **fields):
        defaults = dict(lang="en", content_types=["text"], saved_order=int(source_id),
                        saved_at_est=NOW - timedelta(days=100 - int(source_id)))
        row = Item(user_id=user.id, source="x", source_id=source_id, body=body, author_handle=handle,
                   author_name=handle.title(), **{**defaults, **fields})
        session.add(row)
        session.flush()
        return row

    pg = item("1", "Tuning pgvector HNSW indexes for retrieval, a thread", likes=5000, posted_at=NOW - timedelta(days=200))
    rag = item("2", "Hybrid search beats plain retrieval augmented generation", handle="bob", likes=10,
               posted_at=NOW - timedelta(days=5), starred=True, title="RAG notes")
    video = item("3", "Watch this demo", handle="bob", duration_s=120, content_types=["text", "video"],
                 note="todo: retrieving the transcript", read_at=NOW)
    repo = item("4", "A Postgres job queue", handle="cy", content_types=["text", "link"])
    quoting = item("5", "Agree with this", handle="cy")
    long_post = item("6", "Retrievers explained. " * 60, handle="dee", lang="de")
    archived = item("7", "Old retrieval post", archived_at=NOW)
    context = item("8", "The quoted original about embeddings", handle="eve", is_saved=False)

    session.add(ItemLink(item_id=repo.id, url="https://github.com/acme/pgqueue", domain="github.com", title="pgqueue: jobs in Postgres"))
    session.add(ItemLink(item_id=rag.id, url="https://blog.example.com/rag", domain="blog.example.com"))
    session.add(ItemMedia(item_id=video.id, source_key="v1", type="video", extract_text="we cache the prompt prefix",
                          extract_kind="transcript"))
    session.add(ItemRelation(from_item_id=quoting.id, relation="quotes", to_item_id=context.id, to_source_id="8", target_state="held"))
    session.add(ItemRelation(from_item_id=pg.id, relation="thread_member", to_source_id="99"))
    folder = Collection(user_id=user.id, source="x", source_id="f1", name="Coding with AI", kind="x_folder")
    session.add(folder)
    session.flush()
    session.add(ItemCollection(item_id=repo.id, collection_id=folder.id))
    # rag: filed by an agent; pg: by the owner; video: judged, and the owner said no; repo: left out on purpose
    run = taxonomy.get_run(session, user.id)
    taxonomy.ensure_path(session, run, "AI/RAG", "Retrieval augmented generation.", status="approved", origin="human")
    taxonomy.save_facet(session, run, {"name": "Use", "description": "What for.", "values": [
        {"name": "Try", "description": "Try it."}, {"name": "Read", "description": "Read it."}]})
    taxonomy.save_facet(session, run, {"name": "Format", "description": "What it is.", "selection": "single", "values": [
        {"name": "Demo", "description": "A demo."}]})
    now = taxonomy.load(session, run)
    ai_id, rag_id = (str(now.find(p).stable_id) for p in ("AI", "AI/RAG"))
    use = {v: str(now.facet_value(v).stable_id) for v in ("use/try", "use/read", "format/demo")}
    taxonomy.label(session, now, [(rag.id, rag_id, "primary", 0.7), (rag.id, use["use/try"], None, None), (pg.id, use["use/read"], None, None),
                                  (video.id, use["use/try"], None, None), (video.id, use["format/demo"], None, None)])
    taxonomy.decide(session, user.id, [pg.id], now, kind="category", stable_id=ai_id)
    taxonomy.decide(session, user.id, [video.id], now, kind="category", stable_id=rag_id, decision="rejected")
    taxonomy.decide(session, user.id, [repo.id], now, kind="state", pinned_state="skipped")
    taxonomy.apply_rulings(session, user.id, [pg.id, video.id, repo.id])
    session.add(ItemEvalState(item_id=quoting.id, user_id=user.id, run_id=run.id, evaluated_hash="h", near_misses=[[rag_id, 0.7]]))
    reindex(session)
    session.commit()
    return {"pg": pg.id, "rag": rag.id, "video": video.id, "repo": repo.id, "quoting": quoting.id,
            "long": long_post.id, "archived": archived.id, "context": context.id}


def found(session, user, q):
    names = {v: k for k, v in session.info["library"].items()}
    ids = session.scalars(select(Item.id).where(*compile_filter(session, user.id, parse(q))))
    return {names[i] for i in ids}


@pytest.mark.parametrize("q, expected", [
    ("", {"pg", "rag", "video", "repo", "quoting", "long"}),  # saved and not archived by default
    ("is:archived", {"archived"}),
    ("include:archived retrieval", {"pg", "rag", "video", "archived"}),
    ("include:context from:eve", {"context"}),
    # text: stemmed word, phrase, prefix, fuzzy, regex, negation, fields
    ("retrieval", {"pg", "rag", "video"}),  # stemmed: the video matches through "retrieving" in its note
    ("retrieve in:body", {"pg", "rag"}),
    ('"hybrid search"', {"rag"}),
    ('"search hybrid"', set()),
    ("retriev*", {"pg", "rag", "video", "long"}),  # prefix also reaches the German item's plain words
    ("~pgvectr", {"pg"}),
    (r"/hnsw\s+index/", {"pg"}),
    ("retrieval -hybrid", {"pg", "video"}),
    ("pgvector OR queue", {"pg", "repo"}),
    ("embeddings", {"quoting"}),  # the quoted post's text
    ("pgqueue", {"repo"}),  # a link title
    ("in:transcript (prompt)", {"video"}),
    ("in:body (prompt)", set()),
    ("note:todo", {"video"}),
    ("title:rag", {"rag"}),
    ("the", {"pg", "rag", "video", "repo", "quoting", "long"}),  # only stop words: no constraint
    # filing
    ("category:ai", {"pg", "rag"}),
    ("=category:ai", {"pg"}),
    ("category:ai/rag", {"rag"}),
    ("category:rag", {"rag"}),  # a leaf name that only one category has
    ("-category:ai", {"video", "repo", "quoting", "long"}),
    ("facet:use/try", {"rag", "video"}),
    ("facet:use/try facet:use/read", {"rag", "video", "pg"}),  # two values of one facet: either
    ("facet:use/try facet:format/demo", {"video"}),            # two facets: both
    ("facet:use/try -facet:format/demo", {"rag"}),
    ("category:ai facet:use/try", {"rag"}),
    ("state:placed", {"pg", "rag"}),
    ("state:facet_only", {"video"}),
    ("state:skipped", {"repo"}),
    ("state:unplaced", {"quoting"}),
    ("state:unscored", {"long"}),
    ("state:uncategorized", {"quoting", "long"}),
    ("origin:agent", {"rag", "pg", "video"}),
    ("origin:human", {"pg"}),
    ("origin:agent category:ai conf:<0.85", {"rag"}),
    ("origin:human category:ai/rag", set()),  # the modifiers bind to the same filing
    ("origin:human facet:use/read", set()),
    ("conf:>0.9", set()),
    # people and structure
    ("from:bob", {"rag", "video"}),
    ("from:@BOB,cy", {"rag", "video", "repo", "quoting"}),
    ('from:"Dee"', {"long"}),
    ("-from:bob -from:cy", {"pg", "long"}),
    ("quotes:@eve", {"quoting"}),
    ("has:quote", {"quoting"}),
    ("is:thread", {"pg"}),
    ('folder:"coding with ai"', {"repo"}),
    # content
    ("type:video", {"video"}),
    ("has:link", {"rag", "repo"}),
    ("has:note", {"video"}),
    ("has:transcript", {"video"}),
    ("type:video -has:transcript", set()),
    ("lang:de", {"long"}),
    ("len:>1000", {"long"}),
    ("is:long", {"long"}),
    ("duration:<5m", {"video"}),
    ("duration:>10m", set()),
    ("domain:github.com", {"repo"}),
    ("site:example.com", {"rag"}),  # subdomains included
    ("link:pgqueue", {"repo"}),
    ("source:x type:link", {"repo"}),
    # time, state, engagement
    ("after:30d", {"rag"}),
    ("before:30d", {"pg"}),
    ("saved:..97d", {"pg", "rag", "video"}),
    ("captured:1d..", {"pg", "rag", "video", "repo", "quoting", "long"}),
    ("recent:2", {"quoting", "long"}),
    ("is:starred", {"rag"}),
    ("is:read", {"video"}),
    ("is:unread is:starred", {"rag"}),
    ("likes:>1000", {"pg"}),
    ("likes:1..100", {"rag"}),
    ("(from:bob OR from:cy) -type:video", {"rag", "repo", "quoting"}),
])
def test_filters(session, user, library, q, expected):
    session.info["library"] = library
    assert found(session, user, q) == expected


def test_field_scoped_terms_stay_filters_in_ranked_modes(session, user, library):
    """`title:rag` must not be handed to the rankers alone: the semantic one cannot see the field."""
    lifted = lambda q: set(session.scalars(select(Item.id).where(*compile_filter(session, user.id, parse(q), lift_rank_atoms=True))))  # noqa: E731
    assert lifted("title:rag") == {library["rag"]} and lifted("note:todo retrieval") == {library["video"]}
    assert len(lifted("rag")) == 6  # a bare word still only ranks


def test_id_list_set_and_compile_errors(session, user, library, client):
    session.info["library"] = library
    assert found(session, user, f"id:{library['pg']},{library['repo']}") == {"pg", "repo"}
    assert found(session, user, f"thread:{library['pg']}") == {"pg"}
    session.add(ResultSet(user_id=user.id, name="h7", item_ids=[library["rag"], library["video"]]))
    session.commit()
    assert found(session, user, "@h7 -type:video") == {"rag"}
    made = client.post("/api/lists", json={"name": "To read"}).json()
    client.post(f"/api/lists/{made['id']}/items", json={"item_ids": [library["long"]]})
    assert found(session, user, 'list:"to read"') == {"long"}
    # A lone list: reads in the list's own order; with a sort, or more in the query, the usual order.
    client.post(f"/api/lists/{made['id']}/items", json={"item_ids": [library["pg"], library["repo"]]})
    client.put(f"/api/lists/{made['id']}/order", json={"item_ids": [library["repo"], library["long"], library["pg"]]})
    listed = lambda **params: [i["id"] for i in client.get("/api/items", params=params).json()["items"]]  # noqa: E731
    assert listed(q='list:"To read"') == [library["repo"], library["long"], library["pg"]]
    assert listed(q='list:"To read" sort:saved') == [library["long"], library["repo"], library["pg"]]
    assert listed(q='list:"To read"', sort="saved-asc") == [library["pg"], library["repo"], library["long"]]
    for q, position in (("x category:nope", 11), ("@nope", 0)):
        with pytest.raises(QueryError) as caught:
            compile_filter(session, user.id, parse(q))
        assert caught.value.position == position


def test_rrf_fusion():
    fused = rrf([([1, 2, 3], 1.0), ([3, 4], 1.0)])
    assert [i for i, _ in fused] == [3, 1, 2, 4]  # in both lists wins; equal scores go to the lower id
    assert dict(fused)[3] == pytest.approx(1 / 63 + 1 / 61)
    assert dict(fused)[1] == pytest.approx(1 / 61) and dict(fused)[2] == dict(fused)[4] == pytest.approx(1 / 62)
    assert [i for i, _ in rrf([([1, 2], 1.0), ([2, 1], 3.0)])] == [2, 1]  # the heavier ranker decides
    assert rrf([]) == [] and rrf([([], 1.0)]) == []
    assert engine.fusion_weights("hnsw", "hybrid") == engine.WEIGHTS_IDENTIFIER
    assert engine.fusion_weights("what should I read before building search", "hybrid") == engine.WEIGHTS_LONG
    assert engine.fusion_weights("tuning vector indexes well", "hybrid") == engine.WEIGHTS_DEFAULT
    assert engine.fusion_weights("anything at all", "keyword") == (1.0, 0.0)


def test_modes_and_ranking(session, user, library, monkeypatch):
    # Meaning lives on axis 0: the repo is closest, the video next; the rest are unrelated.
    for name, vector in (("repo", axis(0)), ("video", blend((0, 0.9), (1, 0.44))), ("pg", axis(2)), ("rag", axis(3))):
        session.add(ItemEmbedding(item_id=library[name], model=DOC_MODEL, content_hash="h", vector=vector))
    session.commit()
    monkeypatch.setattr(engine, "query_vector", lambda session, user_id, text: axis(0))
    ids = lambda result: [i.id for i in result["items"]]  # noqa: E731

    keyword = search(session, user.id, "retrieval", mode="keyword")
    words = {library["pg"], library["rag"], library["video"]}  # the video through "retrieving" in its note
    assert keyword["mode"] == "keyword" and set(ids(keyword)) == words
    semantic = search(session, user.id, "retrieval", mode="semantic")
    assert ids(semantic) == [library["repo"], library["video"]]  # nearest first; unrelated ones are cut
    hybrid = search(session, user.id, "retrieval")
    assert hybrid["mode"] == "hybrid" and set(ids(hybrid)) == words | {library["repo"]}
    assert ids(hybrid).index(library["video"]) < ids(hybrid).index(library["repo"])  # in both rankers beats semantic only
    assert all(hybrid["scores"][i] > 0 for i in ids(hybrid)) and "<mark>" in hybrid["snippets"][library["pg"]]
    assert "<mark>" not in hybrid["snippets"][library["repo"]]  # a semantic-only hit shows its opening

    # Qualifiers filter first: both rankers stay inside the set.
    assert set(ids(search(session, user.id, "retrieval from:bob"))) == {library["video"], library["rag"]}
    related = search(session, user.id, "zebra from:cy")
    assert ids(related) == [library["repo"]] and related["notice"] == "no_exact_matches"
    similar = search(session, user.id, f"similar:{library['repo']}")
    assert similar["mode"] == "hybrid" and ids(similar) == [library["video"]]

    # No words to rank by, or an explicit sort: a plain filter in SQL order.
    plain = search(session, user.id, "from:bob")
    assert plain["mode"] == "filter" and plain["snapshot_id"] is None and ids(plain) == [library["video"], library["rag"]]
    by_likes = search(session, user.id, "retrieval sort:likes")
    assert by_likes["mode"] == "filter" and ids(by_likes) == [library["pg"], library["rag"], library["video"]]
    assert ids(search(session, user.id, "", sort="likes-asc"))[0] == library["rag"]
    assert ids(search(session, user.id, "retriev*")) == [library["long"], library["video"], library["rag"], library["pg"]]


def test_snapshot_paging_is_stable(session, user, client):
    for n in range(60):
        session.add(Item(user_id=user.id, source="x", source_id=str(n), body="retrieval " * (n % 7 + 1) + f"post {n}", lang="en"))
    reindex(session)
    session.commit()
    params = {"q": "retrieval", "mode": "keyword", "page_size": 25}
    first = client.get("/api/items", params=params).json()
    assert first["total"] == 60 and first["mode"] == "keyword" and first["snapshot_id"] and not first["refreshed"]
    snapshot = {"snapshot_id": first["snapshot_id"]}
    page2 = client.get("/api/items", params={**params, **snapshot, "page": 2}).json()

    # New matches and a changed row arrive while the reader is on page 2.
    session.add(Item(user_id=user.id, source="x", source_id="new", body="retrieval retrieval retrieval", title="retrieval", lang="en"))
    session.delete(session.get(Item, page2["items"][3]["id"]))
    reindex(session)
    session.commit()
    again = client.get("/api/items", params={**params, **snapshot, "page": 2}).json()
    assert again["snapshot_id"] == first["snapshot_id"] and again["total"] == 60
    kept = [i["id"] for i in page2["items"] if i["id"] != page2["items"][3]["id"]]
    assert [i["id"] for i in again["items"]] == kept  # same order; the deleted row is skipped
    page3 = client.get("/api/items", params={**params, **snapshot, "page": 3}).json()
    seen = [i["id"] for p in (first, page2, page3) for i in p["items"]]
    assert len(seen) == len(set(seen)) == 60
    assert all(i["score"] is not None and "<mark>" in i["snippet"] for i in first["items"])

    # A fresh search sees the new row; an expired or foreign snapshot runs again.
    assert client.get("/api/items", params=params).json()["total"] == 60  # 61 matches minus the deleted one
    session.get(ResultSet, first["snapshot_id"]).expires_at = NOW - timedelta(minutes=1)
    session.commit()
    rerun = client.get("/api/items", params={**params, **snapshot}).json()
    assert rerun["refreshed"] and rerun["snapshot_id"] != first["snapshot_id"]
    other = client.get("/api/items", params={**params, **snapshot, "q": "post"}).json()
    assert other["refreshed"] and other["total"] == 59


def test_items_route_errors_and_legacy_filters(client, library):
    bad = client.get("/api/items", params={"q": "from:bob frm:x"})
    assert bad.status_code == 422 and bad.json()["detail"]["position"] == 9 and "frm" in bad.json()["detail"]["message"]
    assert client.get("/api/items", params={"q": "x", "mode": "nope"}).status_code == 422
    assert client.get("/api/items", params={"q": "", "sort": "nope"}).status_code == 422
    both = client.get("/api/items", params={"q": "from:bob", "content_type": "video"}).json()
    assert [i["id"] for i in both["items"]] == [library["video"]] and both["mode"] == "filter"
    assert client.get("/api/items", params={"q": "is:archived"}).json()["total"] == 1
    assert client.get("/api/items").json()["mode"] is None  # no q: the plain list, as before
    assert client.get("/api/search/recent").json() == ["is:archived", "from:bob"]


def test_two_identical_searches_at_once(user):
    """The second waits for the first and then only moves the time on: no
    unique-key error, and one row."""
    started = datetime.now(UTC)
    pids = []

    def second() -> datetime:
        with SessionLocal() as b:
            pids.append(b.scalar(select(func.pg_backend_pid())))
            b.execute(text("SET LOCAL lock_timeout = '10s'"))  # an error here, never a hang
            asked = datetime.now(UTC)
            engine.record_search(b, user.id, "from:bob")
            b.commit()
            return asked

    def waiting(watch) -> bool:
        return bool(pids) and watch.scalar(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"), {"pid": pids[0]}) == "Lock"

    with ThreadPoolExecutor(1) as pool, SessionLocal() as a, database.connect().execution_options(isolation_level="AUTOCOMMIT") as watch:
        engine.record_search(a, user.id, "from:bob")
        a.flush()  # the first search has its row, not committed yet
        other = pool.submit(second)
        deadline = time.monotonic() + 5
        while not waiting(watch) and time.monotonic() < deadline:
            time.sleep(0.02)
        blocked = waiting(watch)
        a.commit()
        asked = other.result(timeout=15)
        assert blocked  # the two did overlap
        [(query, created_at)] = watch.execute(select(SearchHistory.query, SearchHistory.created_at)).all()
    assert query == "from:bob" and started < asked <= created_at


def test_suggest(session, user, client, library):
    def rows(q, cursor=None):
        return suggest(session, user.id, q, cursor)

    keys = rows("fr")
    assert keys["replace_range"] == [0, 2] and keys["suggestions"][0]["insert"] == "from:" and keys["suggestions"][0]["kind"] == "key"
    authors = rows("from:")
    assert [(s["insert"], s["count"]) for s in authors["suggestions"]] == [("@bob", 2), ("@cy", 2), ("@ada", 1), ("@dee", 1)]
    # Counts are inside the current result, and only the value is replaced.
    scoped = rows("retrieval from:b")
    assert scoped["replace_range"] == [15, 16] and [(s["insert"], s["count"]) for s in scoped["suggestions"]] == [("@bob", 2)]
    second = rows("from:ada,c")
    assert second["replace_range"] == [9, 10] and second["suggestions"][0]["insert"] == "@cy"
    middle = rows("from:b is:starred", cursor=6)
    assert middle["replace_range"] == [5, 6] and [(s["insert"], s["count"]) for s in middle["suggestions"]] == [("@bob", 1)]

    named = {s["insert"]: s["count"] for s in rows("category:")["suggestions"]}
    assert named == {"AI": 2, "AI/RAG": 1}
    assert [(s["insert"], s["count"]) for s in rows("from:bob category:ra")["suggestions"]] == [("AI/RAG", 1)]
    assert [(s["insert"], s["count"]) for s in rows("facet:")["suggestions"]] == [("use/try", 2), ("use/read", 1), ("format/demo", 1)]
    assert [(s["insert"], s["count"]) for s in rows("from:ada facet:us")["suggestions"]] == [("use/try", 0), ("use/read", 1)]
    # Most items first, counted inside the current result; a later path segment matches too.
    run = taxonomy.get_run(session, user.id)
    zoo = taxonomy.create_category(session, run, "Zoo", "Animals.")
    taxonomy.label(session, taxonomy.load(session, run), [(library[name], str(zoo.stable_id), None, None) for name in ("pg", "rag", "video", "quoting")])
    session.commit()
    assert [s["insert"] for s in rows("category:")["suggestions"]][:2] == ["Zoo", "AI"]
    assert [s["insert"] for s in rows("from:dee category:")["suggestions"]][0] == "AI"
    assert [s["insert"] for s in rows("category:rag")["suggestions"]] == ["AI/RAG"]
    taxonomy.delete_category(session, run, zoo.id)
    session.commit()
    stands = {s["insert"]: s["count"] for s in rows("state:")["suggestions"]}
    assert stands == {"uncategorized": 2, "placed": 2, "facet_only": 1, "unplaced": 1, "unscored": 1, "skipped": 1}
    assert {s["insert"]: s["count"] for s in rows("domain:")["suggestions"]} == {"github.com": 1, "blog.example.com": 1}
    assert rows("folder:")["suggestions"][0] == {"insert": '"Coding with AI"', "label": "Coding with AI", "count": 1, "kind": "value"}
    states = {s["insert"]: s["count"] for s in rows("is:")["suggestions"]}
    assert states["starred"] == 1 and "moved" not in states and states["archived"] == 1
    assert {s["insert"]: s["count"] for s in rows("from:bob has:")["suggestions"]}["transcript"] == 1
    assert {s["insert"]: s["count"] for s in rows("type:v")["suggestions"]} == {"video": 1}
    assert {s["insert"]: s["count"] for s in rows("lang:")["suggestions"]} == {"en": 5, "de": 1}
    assert {s["insert"]: s["count"] for s in rows("-from:bob source:")["suggestions"]} == {"x": 4}
    assert rows("duration:")["suggestions"][1] == {"insert": "1m..5m", "label": "1m..5m", "count": 1, "kind": "value"}
    assert [s["insert"] for s in rows("frm:x")["suggestions"]][0] == "from:x"
    hints = rows("bo")["suggestions"]
    assert {"insert": "from:@bob", "label": "from:@bob", "count": 2, "kind": "author"} in hints

    # Empty bar: recent searches, then saved views.
    client.get("/api/items", params={"q": "from:bob"})
    client.post("/api/saved-views", json={"name": "Starred", "query": "is:starred"})
    session.expire_all()
    empty = client.get("/api/search/suggest", params={"q": ""}).json()
    assert [(s["kind"], s["insert"]) for s in empty["suggestions"]] == [("recent", "from:bob"), ("view", "is:starred")]


def test_parse_route_and_saved_views(client, library):
    parsed = client.post("/api/search/parse", json={"q": "pgvector from:@ada  -category:ai"}).json()
    assert parsed["ok"] and parsed["canonical"] == "pgvector from:@ada -category:ai" and parsed["has_text"]
    assert [(c["kind"], c["start"], c["end"]) for c in parsed["chips"]] == [("text", 0, 8), ("qualifier", 9, 18), ("qualifier", 20, 32)]
    broken = client.post("/api/search/parse", json={"q": "a category:nope"}).json()
    assert not broken["ok"] and broken["error"]["position"] == 11

    assert client.post("/api/saved-views", json={"name": "Bad", "query": "frm:x"}).status_code == 422
    view = client.post("/api/saved-views", json={"name": "Bob", "query": "from:bob   is:starred", "params": {"mode": "keyword"}}).json()
    assert view["query"] == "from:bob is:starred"  # stored in canonical form
    patched = client.patch(f"/api/saved-views/{view['id']}", json={"name": "Bob's"}).json()
    assert patched["name"] == "Bob's" and patched["params"] == {"mode": "keyword"}
    assert [v["name"] for v in client.get("/api/saved-views").json()] == ["Bob's"]
    assert client.delete(f"/api/saved-views/{view['id']}").status_code == 204
    assert client.get("/api/saved-views").json() == [] and client.delete(f"/api/saved-views/{view['id']}").status_code == 404


def test_lists(client, library):
    made = client.post("/api/lists", json={"name": "To read", "description": "soon"}).json()
    url = f"/api/lists/{made['id']}"
    added = client.post(f"{url}/items", json={"item_ids": [library["pg"], library["rag"], library["repo"], 99999, library["pg"]]}).json()
    assert added["count"] == 3
    order = lambda: [i["id"] for i in client.get(url).json()["items"]]  # noqa: E731
    assert order() == [library["pg"], library["rag"], library["repo"]]
    client.put(f"{url}/order", json={"item_ids": [library["repo"], library["pg"]]})
    assert order() == [library["repo"], library["pg"], library["rag"]]
    removed = client.request("DELETE", f"{url}/items", json={"item_ids": [library["pg"]]}).json()
    assert removed["count"] == 2 and order() == [library["repo"], library["rag"]]
    assert client.get("/api/lists").json()[0]["name"] == "To read" and client.get("/api/lists/999").status_code == 404


def test_summaries(session, user, library):
    counts = summarize(session, user.id)
    # the long post, the video with a transcript, and the short post with a link preview
    assert counts["rule"] == 3 and counts["no_text"] == 0
    assert session.get(Item, library["video"]).summary.endswith("Transcript: we cache the prompt prefix")
    short, long_post = session.get(Item, library["repo"]), session.get(Item, library["long"])
    # little text of its own: the linked page's title is added
    assert (short.summary, short.summary_method, short.summary_status) == ("A Postgres job queue\nLink: pgqueue: jobs in Postgres", METHOD_RULE, "done")
    assert long_post.summary_method == METHOD_RULE
    lead, meta = long_post.summary.split("\n")
    assert lead == "Retrievers explained. Retrievers explained. Retrievers explained."
    assert meta == "[Dee @dee · x · 1,319 chars · text]"
    short.summary, short.summary_method = "Written by hand", "human"
    reindex(session, [short.id])
    session.commit()
    assert summarize(session, user.id)["changed"] == 0 and session.get(Item, library["repo"]).summary == "Written by hand"
    # The summary is searchable.
    assert session.scalar(select(func.count()).select_from(Item).where(*compile_filter(session, user.id, parse("in:summary (hand)")))) == 1


def test_partial_matches_weak_cut_and_misspellings(session, user, library, monkeypatch):
    # Every item is far from the query vector, so only the keyword side can make a result strong.
    for name in ("pg", "rag", "repo"):
        session.add(ItemEmbedding(item_id=library[name], model=DOC_MODEL, content_hash="h", vector=axis(5)))
    session.commit()
    monkeypatch.setattr(engine, "query_vector", lambda session, user_id, text: axis(0))
    ids = lambda result: [i.id for i in result["items"]]  # noqa: E731

    # Three of four words make a strong keyword hit; the rest are weak and hidden until asked for.
    shown = search(session, user.id, "pgvector HNSW indexes zebra")
    assert ids(shown) == [library["pg"]] and shown["notice"] == "no_exact_matches" and shown["weak_hidden"] == 2
    everything = search(session, user.id, "pgvector HNSW indexes zebra", weak=True)
    assert set(ids(everything)) == {library["pg"], library["rag"], library["repo"]} and everything["weak_hidden"] == 0
    assert ids(everything)[0] == library["pg"]
    # Keyword mode stays AND.
    assert search(session, user.id, "pgvector HNSW indexes zebra", mode="keyword")["total"] == 0
    # engine.rank (what a pipeline stage calls) returns the weak ones too, also inside a narrow filter.
    assert len(engine.rank(session, user.id, parse("zebra from:cy"), "hybrid", [])[0]) == 1

    # A misspelled word falls back to the closest indexed word; an unfinished one to its prefix.
    typo = search(session, user.id, "pgvektor", mode="keyword")
    assert ids(typo) == [library["pg"]] and typo["notice"] == "fuzzy_match"
    assert ids(search(session, user.id, "pgvec", mode="keyword")) == [library["pg"]]
    # A stop word neither matches nor blocks.
    assert ids(search(session, user.id, "the pgvector", mode="keyword")) == [library["pg"]]


def test_rerank_reorders_the_head_and_falls_back(session, user, library, monkeypatch):
    monkeypatch.setattr(engine, "query_vector", lambda session, user_id, text: axis(0))
    ids = lambda result: [i.id for i in result["items"]]  # noqa: E731
    plain = ids(search(session, user.id, "retrieval"))
    calls = []

    def fake(session, user_id, text, item_ids, method):
        calls.append((text, method))
        return item_ids[::-1], {i: (0.9 if i == item_ids[-1] else 0.1) for i in item_ids}

    monkeypatch.setattr(engine, "rerank_ids", fake)
    reranked = search(session, user.id, "retrieval", rerank="jev")
    assert ids(reranked) == [plain[-1]] and reranked["weak_hidden"] == len(plain) - 1 and calls == [("retrieval", "jev")]
    assert ids(search(session, user.id, "retrieval", rerank="jev", weak=True)) == plain[::-1]

    # Nothing could be judged (no text to read): the rankers' own strong matches stay.
    monkeypatch.setattr(engine, "rerank_ids", lambda session, user_id, text, item_ids, method: (item_ids, {}))
    assert ids(search(session, user.id, "retrieval", rerank="voyage")) == plain

    def broken(*args):
        raise engine.RerankError("no key")

    monkeypatch.setattr(engine, "rerank_ids", broken)
    fallback = search(session, user.id, "retrieval", rerank="voyage")
    assert ids(fallback) == plain and fallback["notice"] == "rerank_unavailable"


def test_qualifier_additions(session, user, library):
    session.info["library"] = library
    assert found(session, user, "has:code") == {"repo"}  # a link to a code host
    session.get(Item, library["quoting"]).body = "run `pip install kosha` first"
    reindex(session, [library["quoting"]])
    session.add(ItemLink(item_id=library["video"], url="https://youtu.be/abc", domain="youtu.be"))
    session.commit()
    assert found(session, user, "has:code") == {"repo", "quoting"}
    assert found(session, user, "domain:youtube.com") == {"video"}  # the short host of the same site
    # from: without @ matches part of a handle or name, then a near spelling; @handle stays exact.
    assert found(session, user, "from:bo") == {"rag", "video"} and found(session, user, "from:@bo") == set()
    session.get(Item, library["long"]).author_name = "Dee Hamilton"
    session.commit()
    assert found(session, user, "from:hamilton") == {"long"} and found(session, user, "from:hamiltn") == {"long"}
    assert found(session, user, "-from:bob,cy") == {"pg", "long"}
    assert found(session, user, "from:nobody") == set()
    # Date words.
    session.get(Item, library["pg"]).posted_at = NOW
    session.commit()
    assert found(session, user, "posted:today") == {"pg"} and found(session, user, "posted:thisyear") >= {"pg"}
    assert found(session, user, "posted:lastyear..today") >= {"pg", "rag"} or NOW.month == 1
    assert "today" in [s["insert"] for s in suggest(session, user.id, "saved:")["suggestions"]]


def test_embedded_text_includes_media_extracts(session, user, library):
    from kosha.search import embeddings

    rows = {r.id: r for r in session.execute(embeddings.DOCS_SQL, {
        "user_id": user.id, "model": DOC_MODEL, "body_max": embeddings.BODY_MAX_CHARS, "media_max": embeddings.MEDIA_MAX_CHARS})}
    assert embeddings.document_text(rows[library["video"]]).endswith("Media: we cache the prompt prefix")
    assert "Media:" not in embeddings.document_text(rows[library["pg"]])
