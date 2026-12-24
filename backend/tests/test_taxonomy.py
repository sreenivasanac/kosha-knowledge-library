"""Categories, facets, the owner's rulings and organization runs, over REST and
at the database's own constraints."""
import uuid

import pytest
from hypothesis import HealthCheck, example, given
from hypothesis import settings as hyp
from hypothesis import strategies as st
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from kosha import runs
from kosha import taxonomy_service as taxonomy
from kosha.auth import new_user
from kosha.models import Category, HumanDecision, IntentQuestion, Item, ItemCategory, ItemFacet, OrganizationRun
from tests.helpers import category, decide, facet, filed, item_ids, tree
from tests.test_api import seed


@pytest.fixture
def items(client):
    seed(client, 4)
    return item_ids(client)


def loaded(session, user, run_id=None):
    session.expire_all()
    return taxonomy.load(session, taxonomy.get_run(session, user.id, run_id))


def agent_files(session, user, path, ids, role=None, run_id=None, confidence=None):
    """What an agent's `label` does."""
    into = loaded(session, user, run_id)
    counts = taxonomy.label(session, into, [(i, str(into.find(path).stable_id), role, confidence) for i in ids])
    session.commit()
    return counts


def switch(client, url):
    """Preview, then confirm with its token; both answers."""
    preview = client.post(url, json={})
    assert preview.status_code == 200, preview.text
    done = client.post(url, json={"confirm": preview.json()["confirm_token"]})
    assert done.status_code == 200, done.text
    return preview.json(), done.json()


# --- The tree --------------------------------------------------------------------
def test_tree_move_rename_keep_ids_and_counts(client, session, user, items):
    a, b, c, _ = items
    ai, cooking = category(client, "AI"), category(client, "Cooking")
    rag = category(client, "RAG", ai["id"])
    category(client, "Rerankers", rag["id"])  # no depth limit
    assert client.post("/api/taxonomy/categories", json={"name": "rag", "description": "x", "parent_id": ai["id"]}).status_code == 409
    assert client.post("/api/taxonomy/categories", json={"name": "Bare", "description": "  "}).status_code == 400

    decide(client, a, "AI"), decide(client, b, "AI/RAG"), decide(client, c, "AI/RAG/Rerankers")
    t = tree(client)
    assert (t["AI"]["count"], t["AI"]["own_count"], t["AI/RAG"]["count"], t["AI/RAG/Rerankers"]["count"]) == (3, 1, 2, 1)
    assert client.get("/api/items", params={"category_id": rag["id"]}).json()["total"] == 2  # the whole branch
    assert client.get("/api/items", params={"q": "state:uncategorized"}).json()["total"] == 1

    # A rename or a move keeps the stable id, and items follow because they point at the row.
    renamed = client.patch(f"/api/taxonomy/categories/{rag['id']}", json={"name": "Retrieval", "description": "RAG and search."}).json()
    assert renamed["stable_id"] == rag["stable_id"]
    moved = client.post(f"/api/taxonomy/categories/{rag['id']}/move", json={"parent_id": cooking["id"]}).json()
    assert moved["stable_id"] == rag["stable_id"]
    t = tree(client)
    assert (t["AI"]["count"], t["Cooking"]["count"]) == (1, 2)
    assert filed(client, c) == {"Cooking/Retrieval/Rerankers": ("primary", "human")}
    paths = {x.name: (str(x.path), x.depth) for x in session.scalars(select(Category))}
    assert paths["Rerankers"] == (f"{cooking['id']}.{rag['id']}.{t['Cooking/Retrieval/Rerankers']['id']}", 3)
    under_itself = client.post(f"/api/taxonomy/categories/{cooking['id']}/move", json={"parent_id": t["Cooking/Retrieval/Rerankers"]["id"]})
    assert under_itself.status_code == 400
    assert client.post(f"/api/taxonomy/categories/{rag['id']}/move", json={"parent_id": None}).status_code == 200
    assert "Retrieval/Rerankers" in tree(client)

    # Merge: items, children and pins go to the target.
    assert client.post(f"/api/taxonomy/categories/{rag['id']}/merge", json={"into_id": ai["id"]}).json()["stable_id"] == ai["stable_id"]
    t = tree(client)
    assert set(t) == {"AI", "AI/Rerankers", "Cooking"} and (t["AI"]["count"], t["AI"]["own_count"]) == (3, 2)
    assert filed(client, b) == {"AI": ("primary", "human")}


def test_delete_needs_somewhere_for_pinned_posts(client, session, user, items):
    ai, cooking = category(client, "AI"), category(client, "Cooking")
    category(client, "RAG", ai["id"])
    agent_files(session, user, "Cooking", items[2:], "primary")
    decide(client, items[0], "AI/RAG")
    refused = client.delete(f"/api/taxonomy/categories/{ai['id']}")
    assert refused.status_code == 409 and "pinned 1 post" in refused.json()["detail"]
    assert client.delete(f"/api/taxonomy/categories/{ai['id']}", params={"redirect_stable_id": cooking["stable_id"]}).json() == {
        "categories": 2, "items": 1}
    assert set(tree(client)) == {"Cooking"} and filed(client, items[0]) == {"Cooking": ("primary", "human")}
    # What an agent filed needs no redirect: it becomes uncategorized.
    decided = client.get(f"/api/items/{items[0]}").json()["human_decisions"][0]
    client.delete(f"/api/items/{items[0]}/decisions/{decided['id']}")
    assert client.delete(f"/api/taxonomy/categories/{cooking['id']}").status_code == 200
    assert client.get("/api/taxonomy").json()["uncategorized_count"] == 4


# --- Rulings ---------------------------------------------------------------------
def test_two_categories_at_most_and_one_value_in_a_single_facet(client, session, user, items):
    one = items[0]
    for name in ("X", "Y", "Z"):
        category(client, name)
    facet(client, "Format", ["Thread", "Video"], selection="single")
    facet(client, "Use", ["Try", "Keep"])
    decide(client, one, "X"), decide(client, one, "Y")
    assert filed(client, one) == {"X": ("primary", "human"), "Y": ("secondary", "human")}
    refused = client.post(f"/api/items/{one}/decisions", json={"path": ["Z"]})
    assert refused.status_code == 409 and "at most 2" in refused.json()["detail"]
    # A new main category takes the place of the old one, which steps down.
    decide(client, one, "Y", role="primary")
    assert filed(client, one) == {"Y": ("primary", "human"), "X": ("secondary", "human")}

    for path in ("format/thread", "format/video", "use/try", "use/keep"):
        decide(client, one, path, kind="facet_value")
    assert {f"{f['facet']}/{f['value']}" for f in client.get(f"/api/items/{one}").json()["facets"]} == {"format/video", "use/try", "use/keep"}

    # The limits hold for an agent too.
    now = loaded(session, user)
    for value in ("format/thread", "format/video"):
        taxonomy.label(session, now, [(items[1], str(now.facet_value(value).stable_id), None, None)])
    session.commit()
    assert [f["value"] for f in client.get(f"/api/items/{items[1]}").json()["facets"]] == ["video"]  # the later one
    assert agent_files(session, user, "Z", items)["over_limit"] == 1
    assert filed(client, one).keys() == {"X", "Y"} and filed(client, items[1]) == {"Z": ("primary", "agent")}
    assert client.get("/api/items", params={"q": "facet:format/video"}).json()["total"] == 2


def test_the_owners_word_beats_an_agent_and_can_be_taken_back(client, session, user, items):
    one = items[0]
    ai = category(client, "AI")
    category(client, "RAG", ai["id"]), category(client, "Cooking")
    agent_files(session, user, "AI/RAG", [one], "primary", confidence=0.8)

    # Reject: the label goes, and an agent cannot put it back.
    rejected = decide(client, one, "AI/RAG", "rejected")
    assert filed(client, one) == {}
    assert agent_files(session, user, "AI/RAG", [one])["rejected_by_you"] == 1 and filed(client, one) == {}
    # Un-reject: it is allowed again, but does not come back by itself.
    assert client.delete(f"/api/items/{one}/decisions/{rejected['id']}").status_code == 200
    assert client.get(f"/api/items/{one}").json()["human_decisions"] == []
    assert agent_files(session, user, "AI/RAG", [one], "primary", confidence=0.8)["new"] == 1

    # A rejected branch covers what is inside it, and not the pins that say otherwise.
    decide(client, one, "AI", "rejected_subtree")
    assert filed(client, one) == {} and agent_files(session, user, "AI/RAG", [one])["rejected_by_you"] == 1
    decide(client, one, "AI/RAG")
    assert filed(client, one) == {"AI/RAG": ("primary", "human")}

    # Unpinning gives the row back to whoever had filed it.
    two = items[1]
    agent_files(session, user, "Cooking", [two], "primary", confidence=0.7)
    pin = decide(client, two, "Cooking")
    assert filed(client, two) == {"Cooking": ("primary", "human")}
    client.delete(f"/api/items/{two}/decisions/{pin['id']}")
    row = client.get(f"/api/items/{two}").json()["categories"][0]
    assert (row["source"], row["confidence"]) == ("agent", 0.7)

    # Leaving it out on purpose holds against an agent; undo puts everything back.
    before = filed(client, two)
    skipped = decide(client, two, kind="state", pinned_state="skipped")
    assert client.get(f"/api/items/{two}").json()["eval_state"]["disposition"] == "skipped" and filed(client, two) == {}
    assert client.post(f"/api/undo/{skipped['undo_batch_id']}").status_code == 204
    assert filed(client, two) == before


def test_pinning_a_category_a_post_already_has_keeps_its_place(client, session, user, items):
    """"Yes, that is right" on either category must not swap the two."""
    category(client, "Main"), category(client, "Side")
    agent_files(session, user, "Main", items[:2], "primary"), agent_files(session, user, "Side", items[:2], "secondary")
    decide(client, items[0], "Main"), decide(client, items[1], "Side")
    assert filed(client, items[0]) == {"Main": ("primary", "human"), "Side": ("secondary", "agent")}
    assert filed(client, items[1]) == {"Main": ("primary", "agent"), "Side": ("secondary", "human")}


def test_undo_never_takes_a_later_ruling_with_it(client, session, user, items):
    """Undoing what an agent filed puts back labels, not rulings; undoing a ruling is refused once a later one is about the same post."""
    one, two = items[:2]
    category(client, "AI"), category(client, "Cooking"), category(client, "Food")
    agent_files(session, user, "Food", [one, two], "primary")
    now = loaded(session, user)
    before = taxonomy.snapshot(session, user.id, [one, two], [now.run.id])
    agent_files(session, user, "AI", [one, two], "primary")
    labelled = taxonomy.save_batch(session, user.id, before)
    session.commit()
    first = decide(client, one, "Cooking", role="primary")
    second = decide(client, one, "AI", "rejected")
    assert client.post(f"/api/undo/{labelled}").status_code == 204
    assert filed(client, one) == {"Cooking": ("primary", "human"), "Food": ("secondary", "agent")}
    assert filed(client, two) == {"Food": ("primary", "agent")}
    assert len(client.get(f"/api/items/{one}").json()["human_decisions"]) == 2

    refused = client.post(f"/api/undo/{first['undo_batch_id']}")
    assert refused.status_code == 409 and "ruled on" in refused.json()["detail"]
    for batch in (second, first):  # the latest first
        assert client.post(f"/api/undo/{batch['undo_batch_id']}").status_code == 204
    assert client.get(f"/api/items/{one}").json()["human_decisions"] == []


def agent_batch(session, user, path, ids, role="primary"):
    """An agent's `label` with its undo batch."""
    before = taxonomy.snapshot(session, user.id, ids, [taxonomy.active_run_id(session, user.id)])
    agent_files(session, user, path, ids, role)
    batch = taxonomy.save_batch(session, user.id, before)
    session.commit()
    return batch


def test_undoing_a_ruling_keeps_what_agents_filed_since(client, session, user, items):
    one, two = items[:2]
    for name in ("Food", "AI", "Cooking"):
        category(client, name)
    agent_files(session, user, "Food", [one, two], "primary")
    out = decide(client, one, "Food", "rejected")["undo_batch_id"]
    pin = decide(client, two, "Cooking", role="primary")["undo_batch_id"]
    agent_files(session, user, "AI", [one], "primary"), agent_files(session, user, "AI", [two], "secondary")
    assert client.post(f"/api/undo/{out}").status_code == client.post(f"/api/undo/{pin}").status_code == 204
    assert filed(client, one) == {"AI": ("primary", "agent"), "Food": ("secondary", "agent")}  # what the ruling took out is back, beside the new label
    assert "Cooking" not in filed(client, two) and filed(client, two)["AI"][1] == "agent"


@pytest.mark.parametrize("ruled_out", ["AI", "Food"])
def test_undoing_a_ruling_does_not_bring_back_an_undone_label(client, session, user, items, ruled_out):
    one = items[0]
    category(client, "Food"), category(client, "AI")
    agent_files(session, user, "Food", [one], "primary")
    labelled = agent_batch(session, user, "AI", [one])
    ruling = decide(client, one, ruled_out, "rejected")["undo_batch_id"]
    for batch in (labelled, ruling):
        assert client.post(f"/api/undo/{batch}").status_code == 204
    assert filed(client, one) == {"Food": ("primary", "agent")}


def test_undoing_a_ruling_reaches_a_trial_started_since(client, session, user, items):
    one = items[0]
    category(client, "Cooking")
    pin = decide(client, one, "Cooking")["undo_batch_id"]
    run_id = runs.start(session, user.id, "try", "embedding").id
    category(client, "AI", run=run_id)
    agent_files(session, user, "AI", [one], "secondary", run_id=run_id)
    assert in_run(client, run_id, one) == ["Cooking", "AI"]  # any filing there shows the pin
    assert client.post(f"/api/undo/{pin}").status_code == 204
    assert in_run(client, run_id, one) == ["AI"] and filed(client, one) == {}


@pytest.mark.parametrize("ruling", [False, True])
def test_undo_leaves_a_closed_trial_as_it_was(client, session, user, items, ruling):
    """A batch may name a trial that was put away since, or is no longer there."""
    one = items[0]
    category(client, "AI"), category(client, "Cooking")
    closed, gone = (runs.start(session, user.id, name, "embedding").id for name in ("closed", "gone"))
    active = taxonomy.active_run_id(session, user.id)
    if ruling:
        batch = decide(client, one, "AI")["undo_batch_id"]
    else:
        before = taxonomy.snapshot(session, user.id, [one], [active, closed, gone])
        for run_id in (active, closed, gone):
            agent_files(session, user, "AI", [one], "primary", run_id=run_id)
        batch = taxonomy.save_batch(session, user.id, before)
        session.commit()
        decide(client, one, "Cooking", "rejected")
    runs.close(session, user.id, taxonomy.get_run(session, user.id, closed), discard=True)
    session.execute(text("DELETE FROM organization_runs WHERE id = :i"), {"i": gone})
    session.commit()
    assert client.post(f"/api/undo/{batch}").status_code == 204
    assert filed(client, one) == {} and in_run(client, closed, one) == ["AI"]


def test_a_pin_can_be_undone_after_its_category_was_merged(client, session, user, items):
    one = items[0]
    old, into = category(client, "Food"), category(client, "Cooking")
    pin = decide(client, one, "Food")["undo_batch_id"]
    taxonomy.merge_category(session, taxonomy.get_run(session, user.id), old["id"], into["id"])
    session.commit()
    assert filed(client, one) == {"Cooking": ("primary", "human")}
    assert client.post(f"/api/undo/{pin}").status_code == 204
    assert filed(client, one) == {}


def test_filing_many_items_at_once(client, session, user, items):
    cats = {n: category(client, n)["id"] for n in ("X", "Y")}
    use = {v["name"]: v["id"] for v in facet(client, "Use", ["Try", "Keep"])["values"]}
    agent_files(session, user, "Y", items[:2], "primary")
    # Adding keeps what is there; replacing makes the picked ones the whole answer.
    client.post("/api/items/filing", json={"ids": [items[0]], "categories": [{"id": cats["X"], "role": "primary"}], "facets": [use["Try"]]})
    assert filed(client, items[0]) == {"X": ("primary", "human"), "Y": ("secondary", "agent")}
    done = client.post("/api/items/filing", json={"ids": items[:2], "categories": [{"id": cats["X"], "role": "primary"}], "facets": [], "replace": True}).json()
    assert done["updated"] == 2
    assert [filed(client, i) for i in items[:2]] == [{"X": ("primary", "human")}] * 2
    assert client.get(f"/api/items/{items[0]}").json()["facets"] == []
    assert client.post(f"/api/undo/{done['undo_batch_id']}").status_code == 204
    assert filed(client, items[1]) == {"Y": ("primary", "agent")}
    assert client.post("/api/items/filing", json={"ids": items, "categories": [{"id": 10**6}]}).status_code == 404
    # By stable id as well: a ruling is only ever about something this run has.
    decide(client, items[0], target_stable_id="00000000-0000-0000-0000-000000000000", status=404)


# --- Runs --------------------------------------------------------------------------
def test_promote_and_roll_back_keep_every_ruling(client, session, user, items):
    """The owner rules before, between and after: each ruling holds in whichever run is shown."""
    one, two, three, _ = items
    category(client, "AI"), category(client, "Cooking")
    agent_files(session, user, "Cooking", [two, three], "primary")
    pin = decide(client, one, "AI")
    main = client.get("/api/taxonomy").json()["run_id"]

    trial = runs.start(session, user.id, "try", "embedding").id
    assert tree(client, trial)["AI"]["stable_id"] == tree(client)["AI"]["stable_id"]  # the same category, another row
    assert tree(client, trial)["AI"]["id"] != tree(client)["AI"]["id"]
    agent_files(session, user, "AI", [two, three], "primary", run_id=trial)
    assert filed(client, two) == {"Cooking": ("primary", "agent")}  # a trial touches nothing on screen

    preview, done = switch(client, f"/api/runs/{trial}/promote")
    assert not preview["applied"] and done["applied"] and done["missing_targets"] == []
    assert {k: done[k] for k in ("moved", "newly_placed", "no_longer_placed")} == {"moved": 2, "newly_placed": 0, "no_longer_placed": 0}
    now = client.get("/api/taxonomy").json()
    assert (now["active_run_id"], now["previous_run_id"]) == (trial, main)
    assert filed(client, one) == {"AI": ("primary", "human")} and filed(client, two) == {"AI": ("primary", "agent")}

    # In the new run: the pin goes, and Cooking is ruled out for an item the old run has there.
    client.delete(f"/api/items/{one}/decisions/{pin['id']}")
    decide(client, two, "Cooking", "rejected")
    _, back = switch(client, "/api/runs/rollback")
    assert back["run"] == main and client.get("/api/taxonomy").json()["active_run_id"] == main
    assert filed(client, one) == {}                                       # the cleared pin does not come back
    assert filed(client, two) == {}                                       # the rejection holds
    assert filed(client, three) == {"Cooking": ("primary", "agent")}      # the rest is as it was
    _, again = switch(client, "/api/runs/rollback")  # rolling back again returns
    assert again["run"] == trial and filed(client, two) == {"AI": ("primary", "agent")}


@pytest.mark.parametrize("change", ["ruling", "filing", "library", "tree", "pointer"])
def test_a_promotion_applies_only_what_was_shown(client, session, user, items, change):
    category(client, "AI"), category(client, "Cooking")
    trial, other = (runs.start(session, user.id, n, "embedding").id for n in ("a", "b"))
    token = client.post(f"/api/runs/{trial}/promote", json={}).json()["confirm_token"]
    if change == "ruling":
        decide(client, items[0], "AI", "rejected")  # nothing is filed there, so only the ruling itself is new
    elif change == "filing":
        agent_files(session, user, "AI", items[:1], run_id=trial)
    elif change == "library":  # the counts shown compare the run with what the library holds
        agent_files(session, user, "AI", items[:1])
    elif change == "tree":
        category(client, "New", run=trial)
    else:
        switch(client, f"/api/runs/{other}/promote")
    stale = client.post(f"/api/runs/{trial}/promote", json={"confirm": token})
    assert stale.status_code == 409 and "changed since the preview" in stale.json()["detail"]
    assert client.get("/api/taxonomy").json()["active_run_id"] != trial
    # A token is for one run only.
    fresh = client.post(f"/api/runs/{trial}/promote", json={}).json()["confirm_token"]
    if change != "pointer":
        assert client.post(f"/api/runs/{other}/promote", json={"confirm": fresh}).status_code == 409


def test_pins_follow_renames_moves_and_merges_in_a_trial(client, session, user, items):
    ai, cooking, food = (category(client, n) for n in ("AI", "Cooking", "Food"))
    decide(client, items[0], "Cooking"), decide(client, items[1], "AI")
    trial = runs.start(session, user.id, "reshape", "manual").id
    t = tree(client, trial)
    at = {"run_id": trial}
    client.patch(f"/api/taxonomy/categories/{t['AI']['id']}", params=at, json={"name": "Machine learning", "parent_id": t["Food"]["id"]})
    client.post(f"/api/taxonomy/categories/{t['Cooking']['id']}/merge", params=at, json={"into_id": t["Food"]["id"]})
    assert set(tree(client)) == {"AI", "Cooking", "Food"}  # the library is untouched
    _, done = switch(client, f"/api/runs/{trial}/promote")
    assert done["missing_targets"] == []
    assert filed(client, items[0]) == {"Food": ("primary", "human")}
    assert filed(client, items[1]) == {"Food/Machine learning": ("primary", "human")}
    assert tree(client)["Food/Machine learning"]["stable_id"] == ai["stable_id"]
    switch(client, "/api/runs/rollback")  # the merge was the trial's: the pin is on Cooking here
    assert filed(client, items[0]) == {"Cooking": ("primary", "human")}


def test_a_run_without_the_pinned_category_says_so(client, session, user, items):
    category(client, "AI")
    decide(client, items[0], "AI")
    trial = runs.start(session, user.id, "fresh", "manual", empty=True).id
    category(client, "Other", run=trial)
    preview, _ = switch(client, f"/api/runs/{trial}/promote")
    assert preview["missing_targets"] == ["AI"] and filed(client, items[0]) == {}
    switch(client, "/api/runs/rollback")
    assert filed(client, items[0]) == {"AI": ("primary", "human")}  # and the ruling itself was not lost


def test_undo_is_refused_once_another_run_is_active(client, session, user, items):
    category(client, "AI")
    pinned = decide(client, items[0], "AI")
    trial = runs.start(session, user.id, "next", "manual").id
    switch(client, f"/api/runs/{trial}/promote")
    refused = client.post(f"/api/undo/{pinned['undo_batch_id']}")
    assert refused.status_code == 409 and "no longer active" in refused.json()["detail"]
    assert filed(client, items[0]) == {"AI": ("primary", "human")}


def test_nothing_is_written_to_a_run_that_was_put_away(client, session, user, items):
    category(client, "AI")
    gone = runs.start(session, user.id, "gone", "manual")
    runs.close(session, user.id, gone, discard=True)
    decide(client, items[0], "AI", run=gone.id, status=409)
    assert client.get(f"/api/items/{items[0]}").json()["human_decisions"] == []


@pytest.mark.parametrize("action", [
    lambda session, user_id, run, category_id: runs.review(session, user_id, run, category_id, "approved"),
    lambda session, user_id, run, category_id: runs.close(session, user_id, run),
    lambda session, user_id, run, category_id: runs.promote(session, user_id, run)], ids=["review", "close", "promote"])
def test_a_trial_is_checked_again_once_the_lock_is_held(client, session, user, items, action):
    """Another request promoted the run after this one had read it as an open trial."""
    category(client, "AI")
    trial = runs.start(session, user.id, "try", "manual")
    held, category_id = taxonomy.get_run(session, user.id, trial.id), tree(client, trial.id)["AI"]["id"]
    assert held.status == "running"
    switch(client, f"/api/runs/{trial.id}/promote")
    with pytest.raises(taxonomy.TaxonomyError, match="not an open trial"):
        action(session, user.id, held, category_id)
    session.rollback()
    assert session.scalar(select(OrganizationRun.status).where(OrganizationRun.id == trial.id)) == "promoted"


def test_runs_belong_to_one_account(client, session, user, items):
    stranger = new_user(session, "other@example.test", "a-long-password", "Other")
    session.commit()
    theirs = taxonomy.active_run_id(session, stranger.id)
    assert client.get("/api/taxonomy", params={"run_id": theirs}).status_code == 404
    assert client.get(f"/api/runs/{theirs}").status_code == 404
    assert client.post(f"/api/runs/{theirs}/promote", json={}).status_code == 404
    assert client.get("/api/items", params={"run_id": theirs}).status_code == 404


# --- Reviewing a trial ---------------------------------------------------------------
@pytest.fixture
def trial(client, session, user, items):
    """The library files 0, 1, 2 under Cooking and nothing for 3; the trial files all four under AI."""
    category(client, "AI"), category(client, "Cooking")
    agent_files(session, user, "Cooking", items[:3], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "AI", items, "primary", run_id=run_id)
    return run_id


def in_run(client, run_id, item_id):
    page = client.get("/api/items", params={"run_id": run_id, "page_size": 100}).json()["items"]
    return ["/".join(c["path"]) for i in page if i["id"] == item_id for c in i["categories"]]


def test_approve_a_category_except_a_few(client, items, trial):
    ai = tree(client, trial)["AI"]
    assert (ai["gained"], ai["lost"], ai["review"]) == (4, 0, None)
    done = client.post(f"/api/runs/{trial}/review", json={"category_id": ai["id"], "verdict": "approved", "exceptions": [
        {"item_id": items[0], "to": "previous"}, {"item_id": items[1], "to": "uncategorized"}]}).json()
    assert (done["moved_back"], done["uncategorized"]) == (1, 1)
    assert [in_run(client, trial, i) for i in items] == [["Cooking"], [], ["AI"], ["AI"]]
    assert tree(client, trial)["AI"]["review"] == "approved"
    # An exception is the owner's ruling: a new scoring round cannot put it back.
    assert {(d["decision"], *d["path"]) for d in client.get(f"/api/items/{items[0]}").json()["human_decisions"]} == {
        ("rejected", "AI"), ("pinned", "Cooking")}
    assert client.post(f"/api/undo/{done['undo_batch_id']}").status_code == 204
    assert [in_run(client, trial, i) for i in items] == [["AI"]] * 4 and tree(client, trial)["AI"]["review"] is None
    # An exception that is not in the category any more means the page was out of date.
    gone = client.post(f"/api/runs/{trial}/review", json={"category_id": tree(client, trial)["Cooking"]["id"], "verdict": "approved",
                                                           "exceptions": [{"item_id": items[0]}]})
    assert gone.status_code == 409


@pytest.mark.parametrize(("to", "where"), [("previous", [["Cooking"], ["Cooking"], ["Cooking"], []]), ("uncategorized", [[], [], [], []])])
def test_reject_a_category(client, items, trial, to, where):
    ai = tree(client, trial)["AI"]["id"]
    client.post(f"/api/runs/{trial}/review", json={"category_id": ai, "verdict": "rejected", "to": to})
    assert [in_run(client, trial, i) for i in items] == where
    assert client.get(f"/api/items/{items[0]}").json()["human_decisions"] == []  # it says nothing about later runs


@pytest.mark.parametrize("to", ["previous", "uncategorized"])
def test_rejecting_a_category_the_library_has_leaves_its_own_posts(client, session, user, items, to):
    category(client, "Cooking")
    agent_files(session, user, "Cooking", items[:3], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "Cooking", items, "primary", run_id=run_id)
    client.post(f"/api/runs/{run_id}/review", json={"category_id": tree(client, run_id)["Cooking"]["id"], "verdict": "rejected", "to": to})
    assert [in_run(client, run_id, i) for i in items] == [["Cooking"]] * 3 + [[]]  # only what the run put there leaves


@pytest.mark.parametrize("body", [{"verdict": "rejected"}, {"verdict": "approved", "exceptions": True}])
def test_a_post_moved_deeper_goes_back_up(client, session, user, items, body):
    ai = category(client, "AI")["id"]
    agent_files(session, user, "AI", items[:1], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    category(client, "RAG", parent=tree(client, run_id)["AI"]["id"], run=run_id)
    agent_files(session, user, "AI/RAG", items[:1], "primary", run_id=run_id)
    assert in_run(client, run_id, items[0]) == ["AI/RAG"] and ai
    done = client.post(f"/api/runs/{run_id}/review", json={"category_id": tree(client, run_id)["AI"]["id"], **body, **(
        {"exceptions": [{"item_id": items[0]}]} if "exceptions" in body else {})}).json()
    assert in_run(client, run_id, items[0]) == ["AI"] and (done["moved_back"], done["uncategorized"]) == (1, 0)


def test_a_trials_categories_say_how_many_doubtful_posts_they_hold(client, session, user, items):
    unsure, unsure_twice, sure, agents = items
    ai = category(client, "AI")["id"]
    category(client, "RAG", ai), category(client, "Agents", ai), category(client, "Cooking")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "AI/RAG", [unsure, unsure_twice], "primary", run_id=run_id, confidence=0.7)
    agent_files(session, user, "AI/Agents", [unsure_twice], "secondary", run_id=run_id, confidence=0.6)
    agent_files(session, user, "Cooking", [sure], "primary", run_id=run_id, confidence=0.95)
    session.execute(update(ItemCategory).where(ItemCategory.run_id == run_id).values(source="classifier"))
    session.commit()
    agent_files(session, user, "Cooking", [agents], "primary", run_id=run_id, confidence=0.5)  # not the classifier's doubt

    t = tree(client, run_id)
    assert {p: t[p]["doubtful"] for p in t} == {"AI": 2, "AI/Agents": 1, "AI/RAG": 2, "Cooking": 0}
    for path in t:  # the number is that of the posts the Doubtful view lists for the category
        found = client.get("/api/items", params={"run_id": run_id, "q": f"category:{path} origin:classifier conf:<0.9"}).json()
        assert found["total"] == t[path]["doubtful"], path


def test_a_second_category_counts_as_a_change(client, session, user, items):
    """One post gains a second category, one loses its second, one only moves inside the branch, one stays as it is."""
    gains, loses, deeper, same = items
    ai = category(client, "AI")["id"]
    category(client, "RAG", ai), category(client, "Agents", ai), category(client, "Cooking")
    agent_files(session, user, "Cooking", [gains, loses, same], "primary"), agent_files(session, user, "AI/RAG", [loses], "secondary")
    agent_files(session, user, "AI/RAG", [deeper], "primary")
    active = taxonomy.active_run_id(session, user.id)
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "Cooking", [gains, loses, same], "primary", run_id=run_id)
    agent_files(session, user, "AI/Agents", [gains], "secondary", run_id=run_id), agent_files(session, user, "AI/Agents", [deeper], "primary", run_id=run_id)

    listed = lambda **more: {i["id"]: i["diff"] for i in client.get("/api/items", params={  # noqa: E731
        "run_id": run_id, "diff_against": active, "page_size": 100, **more}).json()["items"]}
    moved = listed(q="is:moved")
    assert {i: d["status"] for i, d in moved.items()} == {gains: "second", loses: "second", deeper: "moved"}
    assert (moved[gains]["previous"], moved[gains]["previous_stable_id"]) == (["Cooking"], tree(client)["Cooking"]["stable_id"])
    trial = next(r for r in client.get("/api/runs").json() if r["id"] == run_id)
    preview = client.post(f"/api/runs/{run_id}/promote", json={}).json()
    assert trial["moved"] == 3 and (preview["moved"], preview["second_changed"]) == (1, 2)

    # The number on a category is the number of posts listed for it, and of posts a verdict on it is about.
    t = tree(client, run_id)
    assert {p: (t[p]["gained"], t[p]["lost"]) for p in t} == {"AI": (2, 2), "AI/Agents": (2, 0), "AI/RAG": (0, 2), "Cooking": (0, 0)}
    for path in t:
        assert len(listed(arrived_in=t[path]["id"])) == t[path]["gained"], path
    assert listed(arrived_in=t["AI"]["id"]).keys() == {gains, deeper}
    assert client.get("/api/items", params={"run_id": run_id, "arrived_in": t["AI"]["id"]}).status_code == 422  # compared with what?

    # Unticked, the post that only gained a category loses that one and stays where it was.
    client.post(f"/api/runs/{run_id}/review", json={"category_id": t["AI"]["id"], "verdict": "approved", "exceptions": [{"item_id": gains}, {"item_id": deeper}]})
    assert in_run(client, run_id, gains) == ["Cooking"] and in_run(client, run_id, deeper) == ["AI/RAG"]


def test_an_exception_takes_out_what_arrived_and_not_what_was_there(client, session, user, items):
    ai = category(client, "AI")["id"]
    category(client, "RAG", ai), category(client, "Agents", ai)
    agent_files(session, user, "AI/RAG", items[:2], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "AI/RAG", items[:2], "primary", run_id=run_id), agent_files(session, user, "AI/Agents", items[:2], "secondary", run_id=run_id)
    client.post(f"/api/runs/{run_id}/review", json={"category_id": tree(client, run_id)["AI"]["id"], "verdict": "approved", "exceptions": [
        {"item_id": items[0], "to": "previous"}, {"item_id": items[1], "to": "uncategorized"}]})
    assert [in_run(client, run_id, i) for i in items[:2]] == [["AI/RAG"], []]


def test_an_exception_where_nothing_arrived_keeps_what_the_library_has(client, session, user, items):
    """The run only added a category elsewhere, so "back where it was" has nothing to take out of this branch."""
    ai = category(client, "AI")["id"]
    category(client, "RAG", ai), category(client, "Cooking")
    agent_files(session, user, "AI/RAG", items[:1], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "AI/RAG", items[:1], "primary", run_id=run_id), agent_files(session, user, "Cooking", items[:1], "secondary", run_id=run_id)
    done = client.post(f"/api/runs/{run_id}/review", json={"category_id": tree(client, run_id)["AI"]["id"], "verdict": "approved",
                                                           "exceptions": [{"item_id": items[0], "to": "previous"}]}).json()
    assert (done["moved_back"], done["uncategorized"]) == (1, 0)
    assert in_run(client, run_id, items[0]) == ["AI/RAG", "Cooking"] and list(filed(client, items[0])) == ["AI/RAG"]
    assert all(d["decision"] == "pinned" for d in client.get(f"/api/items/{items[0]}").json()["human_decisions"])


def test_a_renamed_category_is_the_same_one_in_a_comparison(client, session, user, items):
    ai = category(client, "AI")["id"]
    category(client, "RAG", ai), category(client, "Cooking")
    agent_files(session, user, "AI/RAG", items[:1], "primary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    client.patch(f"/api/taxonomy/categories/{tree(client, run_id)['AI/RAG']['id']}", params={"run_id": run_id}, json={"name": "Retrieval"})
    agent_files(session, user, "AI/Retrieval", items[:1], "primary", run_id=run_id), agent_files(session, user, "Cooking", items[:1], "secondary", run_id=run_id)
    page = client.get("/api/items", params={"run_id": run_id, "diff_against": taxonomy.active_run_id(session, user.id), "page_size": 100}).json()
    found = next(i for i in page["items"] if i["id"] == items[0])
    assert (found["diff"]["status"], found["diff"]["previous"]) == ("second", ["AI", "RAG"])
    assert found["diff"]["previous_stable_id"] == found["categories"][0]["stable_id"]  # by name it would look like a move


def test_undoing_a_rejection_in_a_trial_leaves_the_library_alone(client, session, user, items, trial):
    """The rejection changed the trial only, so its undo may not put old labels back anywhere else."""
    done = client.post(f"/api/runs/{trial}/review", json={"category_id": tree(client, trial)["AI"]["id"], "verdict": "rejected"}).json()
    agent_files(session, user, "Cooking", items[3:], "primary")
    assert client.post(f"/api/undo/{done['undo_batch_id']}").status_code == 204
    assert filed(client, items[3]) == {"Cooking": ("primary", "agent")} and in_run(client, trial, items[3]) == ["AI"]


def test_a_category_made_again_at_the_same_path_can_be_gone_back_to(client, session, user, items):
    category(client, "Cooking")
    agent_files(session, user, "Cooking", items[:1], "primary")
    run_id = runs.start(session, user.id, "fresh", "manual", empty=True).id
    category(client, "cooking", run=run_id), category(client, "AI", run=run_id)
    agent_files(session, user, "AI", items[:1], "primary", run_id=run_id)
    page = client.get("/api/items", params={"run_id": run_id, "diff_against": taxonomy.active_run_id(session, user.id), "page_size": 100}).json()
    found = next(i["diff"] for i in page["items"] if i["id"] == items[0])
    assert (found["status"], found["previous"]) == ("moved", ["Cooking"])
    # The id is the run's own, so that keeping the post there works in the run and after its promotion.
    here = tree(client, run_id)["cooking"]["stable_id"]
    assert found["previous_stable_id"] == here != tree(client)["Cooking"]["stable_id"]
    decide(client, items[0], run=run_id, target_stable_id=here, role="primary")
    assert in_run(client, run_id, items[0]) == ["cooking", "AI"]
    assert switch(client, f"/api/runs/{run_id}/promote")[0]["missing_targets"] == []
    assert filed(client, items[0])["cooking"] == ("primary", "human")


def test_changed_posts_that_arrived_nowhere_can_be_listed(client, session, user, items):
    """They lost a second category, or another of theirs became the main one, so no category's arrivals show them."""
    loses, swaps, gains, _ = items  # the last is filed nowhere in the run
    category(client, "AI"), category(client, "Cooking"), category(client, "New")
    agent_files(session, user, "AI", items, "primary"), agent_files(session, user, "Cooking", [loses, swaps], "secondary")
    run_id = runs.start(session, user.id, "try", "embedding").id
    agent_files(session, user, "AI", [loses, gains], "primary", run_id=run_id), agent_files(session, user, "New", [gains], "secondary", run_id=run_id)
    agent_files(session, user, "AI", [swaps], "secondary", run_id=run_id), agent_files(session, user, "Cooking", [swaps], "primary", run_id=run_id)
    against = {"run_id": run_id, "diff_against": taxonomy.active_run_id(session, user.id), "page_size": 100}
    found = {i["id"]: i["diff"] for i in client.get("/api/items", params={**against, "no_arrival": True}).json()["items"]}
    assert found.keys() == {loses, swaps}
    assert found[loses]["lost"] == [{"path": ["Cooking"], "stable_id": tree(client)["Cooking"]["stable_id"]}] and found[swaps]["lost"] == []
    assert client.get("/api/items", params={"run_id": run_id, "no_arrival": True}).status_code == 422


def test_a_rejected_new_category_stays_out_of_the_library(client, session, user, items, trial):
    new = category(client, "Invented", run=trial)
    agent_files(session, user, "Invented", items[:2], "primary", run_id=trial)
    client.post(f"/api/runs/{trial}/review", json={"category_id": new["id"], "verdict": "rejected"})
    switch(client, f"/api/runs/{trial}/promote")
    assert set(tree(client)) == {"AI", "Cooking"}


# --- What the database itself refuses ---------------------------------------------------
def test_constraints(client, session, user, items):
    x, y = category(client, "X"), category(client, "Y")
    run = taxonomy.active_run_id(session, user.id)
    other = new_user(session, "other@example.test", "a-long-password", "Other")
    theirs = taxonomy.active_run_id(session, other.id)  # a new account starts with an active run
    session.commit()
    row = {"item_id": items[0], "user_id": user.id, "run_id": run, "category_id": x["id"], "role": "primary", "source": "agent"}
    session.execute(insert(ItemCategory).values(row))
    session.commit()
    for broken in ({**row, "category_id": y["id"]},                                          # a second main category
                   {**row, "role": "other", "category_id": y["id"], "run_id": theirs},       # a run of someone else
                   {**row, "role": "other", "category_id": y["id"], "user_id": other.id}):   # an item of someone else
        with pytest.raises(IntegrityError):
            session.execute(insert(ItemCategory).values(broken))
        session.rollback()
    with pytest.raises(IntegrityError):
        session.execute(insert(Category).values(user_id=user.id, run_id=run, stable_id=uuid.uuid4(), path="1", depth=1, slug="z", name="Z", description=" "))
    session.rollback()

    trial = runs.start(session, user.id, "gone", "manual")
    question = IntentQuestion(user_id=user.id, run_id=trial.id, question="Why?")
    session.add(question)
    session.commit()
    session.execute(text("DELETE FROM organization_runs WHERE id = :i"), {"i": trial.id})
    session.commit()
    session.expire_all()
    assert (question.run_id, question.user_id) == (None, user.id)  # the question outlives its run
    assert session.scalar(select(OrganizationRun.name).where(OrganizationRun.id == run)) == "main-initial"


# --- A rule for all inputs ----------------------------------------------------------------
moves = st.lists(st.tuples(st.sampled_from(["pin", "reject", "agent", "clear"]), st.integers(0, 2), st.sampled_from("XYZ"),
                           st.sampled_from([None, "primary", "secondary"])), max_size=12)


@hyp(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(moves)
def test_limits_and_rulings_hold_whatever_the_order(client, session, user, items, steps):
    run = taxonomy.get_run(session, user.id)
    now = taxonomy.load(session, run)
    for name in "XYZ":
        if now.find(name) is None:
            taxonomy.create_category(session, run, name, f"About {name}.")
    session.execute(text("DELETE FROM human_decisions")), session.execute(text("DELETE FROM item_categories"))
    now = taxonomy.load(session, run)
    for what, which, name, role in steps:
        item_id, sid = items[which], str(now.find(name).stable_id)
        try:
            if what == "agent":
                taxonomy.label(session, now, [(item_id, sid, role, None)])
            elif what == "clear":
                taxonomy.clear(session, user.id, session.scalars(select(HumanDecision.id).where(HumanDecision.item_id == item_id)).all())
                taxonomy.apply_rulings(session, user.id, [item_id])
            else:
                taxonomy.decide(session, user.id, [item_id], now, kind="category", stable_id=sid, role=role if what == "pin" else None,
                                decision="pinned" if what == "pin" else "rejected")
                taxonomy.apply_rulings(session, user.id, [item_id])
        except taxonomy.TaxonomyError as exc:
            assert exc.status == 409 and what == "pin"  # only a third pin is refused
        for i in items[:3]:
            rows = session.execute(select(ItemCategory.role, ItemCategory.source, Category.stable_id).join(
                Category, Category.id == ItemCategory.category_id).where(ItemCategory.item_id == i)).all()
            rulings = {str(d.target_stable_id): d.decision for d in session.scalars(select(HumanDecision).where(HumanDecision.item_id == i))}
            held = {str(r.stable_id): r.source for r in rows}
            assert len(rows) <= 2 and sum(r.role == "primary" for r in rows) == (1 if rows else 0)
            assert {s for s, d in rulings.items() if d == "pinned"} == {s for s, source in held.items() if source == "human"}
            assert not held.keys() & {s for s, d in rulings.items() if d == "rejected"}


writes = st.tuples(st.sampled_from(["agent", "pin", "reject"]), st.sets(st.integers(0, 3), min_size=1, max_size=3), st.sampled_from("XYZ"), st.booleans())
undoable = writes | st.tuples(st.sampled_from(["review", "except"]), st.sets(st.integers(0, 3), min_size=1, max_size=3), st.just("X"), st.just(True))


@hyp(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(writes, max_size=3), undoable, st.lists(writes, min_size=1, max_size=4))
# A trial's change and then the library's own, about the same posts, and the other way round.
@example([], ("review", {0}, "X", True), [("agent", {0}, "Y", False)])
@example([], ("agent", {0}, "Y", False), [("agent", {0}, "Z", True)])
@example([("pin", {0}, "X", False)], ("pin", {0}, "Y", False), [("pin", {0}, "Z", False)])
def test_undo_changes_nothing_its_write_did_not_touch(client, session, user, items, earlier, first, later):
    """Whatever was filed before and after it, in the library or in a trial."""
    if "X" not in tree(client):
        for name in "XYZ":
            category(client, name)
        runs.start(session, user.id, "try", "embedding")
    session.execute(text("DELETE FROM human_decisions")), session.execute(text("DELETE FROM item_categories"))
    session.commit()
    library = taxonomy.active_run_id(session, user.id)
    trial = session.scalar(select(OrganizationRun.id).where(OrganizationRun.id != library, OrganizationRun.user_id == user.id))
    session.commit()

    def filing() -> dict:
        """What each post is filed under in each run, and what the owner ruled about it."""
        shown = {run: client.get("/api/items", params={"run_id": run, "page_size": 100}).json()["items"] for run in (library, trial)}
        return {(run, i["id"]): [(c["path"], c["role"], c["source"]) for c in i["categories"]] for run, rows in shown.items() for i in rows} | {
            ("rulings", i["id"]): sorted((d["decision"], d["path"], d["role"] or "") for d in i["human_decisions"]) for i in shown[library]}

    def write(step) -> tuple[int | None, set]:
        """Do it; its undo batch, and all it may touch."""
        what, which, name, in_trial = step
        ids, run = [items[n] for n in sorted(which)], trial if in_trial else library
        if what == "agent":
            done = client.post("/api/query", json={"q": f'where id:{",".join(map(str, ids))} | label "{name}"', "run": trial if in_trial else None})
            assert done.status_code == 200, done.text
            return done.json()["batch_id"], {(run, i) for i in ids}
        if what in ("pin", "reject"):  # a ruling holds in every run
            done = client.post(f"/api/items/{ids[0]}/decisions", params={"run_id": run}, json={"path": [name], "decision": "pinned" if what == "pin" else "rejected"})
            if done.status_code != 201:  # only a third pin is refused
                pinned = [path for decision, path, _ in filing()["rulings", ids[0]] if decision == "pinned"]
                assert (what, done.status_code, len(pinned)) == ("pin", 409, 2) and [name] not in pinned, done.text
            return done.json().get("undo_batch_id"), {(where, ids[0]) for where in (library, trial, "rulings")}
        inside = [i for i in items if [name] in [path for path, _, _ in filing()[trial, i]]]
        body = {"category_id": tree(client, trial)[name]["id"], "verdict": "rejected"}
        touched = {(trial, i) for i in inside}
        if what == "except":  # approved, but for some posts: a ruling about each of those
            out = [i for i in ids if i in inside]
            body |= {"verdict": "approved", "exceptions": [{"item_id": i, "to": "uncategorized"} for i in out]}
            touched = {(where, i) for i in out for where in (library, trial, "rulings")}
        done = client.post(f"/api/runs/{trial}/review", json=body)
        assert done.status_code == 200, done.text
        return done.json()["undo_batch_id"], touched

    for step in [("agent", {0, 1, 2, 3}, "X", True), *earlier]:  # the trial has something to review
        write(step)
    batch, touched = write(first)
    after_first = filing()
    for step in later:
        write(step)
    if batch is None:
        return
    before = filing()
    rulings_changed = any(before[k] != after_first[k] for k in touched if k[0] == "rulings")
    answer = client.post(f"/api/undo/{batch}")
    assert answer.status_code == (409 if rulings_changed else 204), answer.text
    after = filing()
    assert {k: v for k, v in after.items() if k not in touched} == {k: v for k, v in before.items() if k not in touched}
    assert answer.status_code == 204 or after == before


def test_a_value_is_deleted_only_through_its_own_facet(client):
    one, two = (client.post("/api/taxonomy/facets", json={"name": n, "description": n, "values": [{"name": "x", "description": "x"}]}).json()
                for n in ("One", "Two"))
    value = two["values"][0]["id"]
    assert client.delete(f"/api/taxonomy/facets/{one['id']}/values/{value}").status_code == 404
    assert client.delete(f"/api/taxonomy/facets/{two['id']}/values/{value}").json()["values"] == []


def test_facet_values_can_swap_names_and_lose_one(client, session, user, items):
    use = facet(client, "Use", ["Try", "Keep", "Read"])
    ids = {v["name"]: v["id"] for v in use["values"]}
    decide(client, items[0], "use/try", kind="facet_value")
    url = f"/api/taxonomy/facets/{use['id']}"
    swapped = client.patch(url, json={"values": [{"id": ids["Try"], "name": "Keep", "description": "a"}, {"id": ids["Keep"], "name": "Try", "description": "b"}]})
    assert swapped.status_code == 200, swapped.text
    assert [(v["id"], v["slug"]) for v in swapped.json()["values"]] == [(ids["Try"], "keep"), (ids["Keep"], "try")]
    assert client.get(f"/api/items/{items[0]}").json()["facets"][0]["name"] == "Keep"
    refused = client.patch(url, json={"values": [{"id": ids["Keep"], "name": "Try", "description": "b"}]})
    assert refused.status_code == 409 and "yourself" in refused.json()["detail"]
    assert client.delete(url).status_code == 409
    assert session.scalar(select(func.count()).select_from(ItemFacet)) == 1 and session.scalar(select(func.count()).select_from(Item)) == 4
