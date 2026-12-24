"""The questions an agent asks the owner, answered over REST (the Organize page)."""
import pytest
from tests.helpers import item_ids
from tests.test_api import seed

from kosha.models import IntentQuestion, ResultSet

OPTIONS = [{"label": "By subject", "description": "Databases, AI."}, {"label": "By use", "description": "To try, to read."}]


@pytest.fixture
def ask(client, session, user):
    def make(kind="single", **more) -> int:
        row = IntentQuestion(user_id=user.id, question="How do you look for these?", kind=kind, options=[] if kind == "text" else OPTIONS, **more)
        session.add(row)
        session.commit()
        return row.id
    return make


def queue(client, status="open") -> dict:
    return client.get("/api/intent/questions", params={"status": status}).json()


def test_questions_come_with_samples_and_counts(client, session, user, ask):
    seed(client, 3)
    ids = item_ids(client)[:2]
    session.add(ResultSet(user_id=user.id, name="waiting", query="all", item_ids=ids))
    first, second = ask(sample_item_ids=[*ids, 999_999], parked_set_name="waiting"), ask("text")
    shown = queue(client)
    assert [q["id"] for q in shown["questions"]] == [first, second] and shown["open_count"] == 2
    assert [i["id"] for i in shown["questions"][0]["sample_items"]] == ids and shown["questions"][0]["parked_count"] == 2  # a deleted sample is left out
    assert shown["questions"][0]["options"] == OPTIONS
    assert shown["local_profile_path"] == "~/.local/share/smriti-memory/profile.md"  # named, not expanded and not read


@pytest.mark.parametrize("kind, body, ok", [
    ("single", {"selected_options": ["By use"]}, True),
    ("single", {"selected_options": ["By use"], "answer_text": "mostly recipes"}, True),  # a choice and a note
    ("single", {"answer_text": "neither, by author"}, True),
    ("single", {"selected_options": ["By use", "By subject"]}, False),
    ("multi", {"selected_options": ["By use", "By subject"], "answer_text": "subject first"}, True),
    ("multi", {"selected_options": ["By colour"]}, False),
    ("text", {"answer_text": "whatever I tried"}, True),
    ("text", {"answer_text": "   "}, False),
    ("single", {}, False),
])
def test_answers(client, ask, kind, body, ok):
    question = ask(kind)
    answer = client.post(f"/api/intent/questions/{question}/answer", json=body)
    assert answer.status_code == (200 if ok else 422)
    counts = queue(client)
    assert (counts["open_count"], counts["answered_count"]) == ((0, 1) if ok else (1, 0))
    if ok:
        kept = queue(client, "answered")["questions"][0]
        assert kept["selected_options"] == body.get("selected_options", []) and kept["answer_text"] == body.get("answer_text") and kept["answered_at"]


def test_skip_reopen_and_answer_again(client, ask):
    question = ask()
    at = f"/api/intent/questions/{question}"
    assert client.post(f"{at}/skip").json()["status"] == "skipped" and queue(client)["questions"] == []
    assert client.post(f"{at}/reopen").json()["status"] == "open" and queue(client)["open_count"] == 1
    client.post(f"{at}/answer", json={"selected_options": ["By use"]})
    client.post(f"{at}/answer", json={"selected_options": ["By subject"], "answer_text": "changed my mind"})
    again = client.post(f"{at}/reopen").json()
    assert (again["status"], again["selected_options"], again["answer_text"]) == ("open", ["By subject"], "changed my mind")  # still filled in
    assert client.post("/api/intent/questions/999999/skip").status_code == 404
