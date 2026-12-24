"""Link previews, translations, and the item text built from them and from media summaries."""
import hashlib
import json
from types import SimpleNamespace

from sqlalchemy import select
from tests.xfix import tweet

from kosha import enrich, link_previews, llm, translate
from kosha.ingest import content_hash_of
from kosha.jev import item_texts
from kosha.models import Item, ItemLink, ItemMedia
from kosha.parsers.x_graphql import parse_tweet
from kosha.pipeline import run_query
from kosha.search.index import reindex


def _item(session, user, source_id, body, **fields):
    item = Item(user_id=user.id, source="x", source_id=source_id, body=body, content_types=["text"], **fields)
    session.add(item)
    session.flush()
    item.content_hash = content_hash_of(session, item)
    reindex(session, [item.id])
    session.commit()
    return item


def test_link_previews_fill_what_is_missing_once(session, user, monkeypatch):
    item = _item(session, user, "1", "worth a look")
    before = item.content_hash
    session.add_all([
        ItemLink(item_id=item.id, url="https://example.org/post", domain="example.org", position=0),
        ItemLink(item_id=item.id, url="https://youtu.be/abc", domain="youtu.be", position=1),
        ItemLink(item_id=item.id, url="https://x.com/a/status/1", domain="x.com", position=2),  # cannot be read: skipped
        ItemLink(item_id=item.id, url="https://card.example/a", domain="card.example", title="Card", description="From X", position=3),
        ItemLink(item_id=item.id, url="https://down.example/a", domain="down.example", position=4)])
    session.commit()
    pages = {"https://example.org/post": {"title": "Queues in Postgres", "description": "SKIP LOCKED explained", "image": "https://example.org/a.png"}}
    asked = []
    monkeypatch.setattr(link_previews, "fetch_page_meta", lambda url, client: asked.append(url) or pages.get(url, {}))
    monkeypatch.setattr(link_previews.httpx.Client, "get", lambda self, url: SimpleNamespace(
        status_code=200, json=lambda: {"title": "A talk", "author_name": "Ada", "thumbnail_url": "https://i.ytimg.com/a.jpg"}))
    monkeypatch.setattr(link_previews, "DOMAIN_GAP_S", 0)
    assert link_previews.fill(session, user.id) == {"tried": 3, "filled": 2, "failed": 1}
    assert asked == ["https://example.org/post", "https://down.example/a"]  # YouTube goes through oEmbed
    links = {l.domain: l for l in session.scalars(select(ItemLink))}
    assert (links["example.org"].title, links["example.org"].image_url) == ("Queues in Postgres", "https://example.org/a.png")
    assert (links["youtu.be"].title, links["youtu.be"].description) == ("A talk", "YouTube video by Ada")
    assert links["x.com"].fetched_at is None and links["down.example"].fetched_at is not None and links["down.example"].title is None
    session.refresh(item)
    # hash, summary and search text follow; a second run has nothing left to try
    assert item.content_hash != before and "Link: Queues in Postgres — SKIP LOCKED explained" in item.summary
    assert "SKIP LOCKED explained" in item.search_text
    assert link_previews.fill(session, user.id)["tried"] == 0


def test_translate_candidates_and_the_model_call(session, user, monkeypatch):
    tamil = _item(session, user, "1", "இது ஒரு நல்ல நூல், அனைவரும் படிக்க வேண்டும்", lang="ta")
    english = _item(session, user, "2", "This is the best guide to the topic that you can find")  # no lang, reads as English: never sent
    spanish = _item(session, user, "3", "Una guía completa sobre bases de datos vectoriales para principiantes")
    mislabelled = _item(session, user, "4", "Postgres tips nobody talks about, thread below", lang="fr")
    _item(session, user, "5", "🔥🔥🔥 https://example.org", lang="zxx")
    by_x = _item(session, user, "6", "மொழிபெயர்ப்பு ஏற்கனவே உள்ளது, மீண்டும் தேவையில்லை", lang="ta", body_en="Already translated", translation_source="x")
    assert [i.id for i in translate.candidates(session, user.id)] == [tamil.id, spanish.id, mislabelled.id]
    session.refresh(english)
    assert english.lang == "en"
    sent = []

    def complete(session_, user_id, operation, model, messages, **kwargs):
        sent.append(messages)
        return SimpleNamespace(cost_usd=0.002, choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"items": [
            {"id": tamil.id, "lang": "ta", "text_en": "This is a good book, everyone should read it"},
            {"id": spanish.id, "lang": "es", "text_en": "A complete guide to vector databases for beginners"},
            {"id": mislabelled.id, "lang": "en", "text_en": None}, {"id": by_x.id, "lang": "ta", "text_en": "never asked for"}]})))])

    monkeypatch.setattr(llm, "complete", complete)
    assert translate.translate(session, user.id) == {"candidates": 3, "translated": 2, "english": 1, "spent_usd": 0.002}
    assert "untrusted" in sent[0][0]["content"] and sent[0][1]["content"].startswith("<items>")
    for row in (tamil, spanish, mislabelled, by_x):
        session.refresh(row)
    assert (tamil.body_en, tamil.translation_source) == ("This is a good book, everyone should read it", "openai/gpt-6-luna")
    assert (spanish.lang, spanish.body_en[:10]) == ("es", "A complete") and by_x.body_en == "Already translated"
    assert (mislabelled.body_en, mislabelled.translation_source, mislabelled.lang) == (None, "none", "fr")
    assert translate.candidates(session, user.id) == []
    # The translation is searched (stemmed as English), read by Jev first, and shown on request.
    assert run_query(session, user.id, "where books has:translation | count")["n"] == 1
    assert item_texts(session, user.id, [tamil.id])[tamil.id].startswith("This is a good book")
    assert "A complete guide" in run_query(session, user.id, f"where id:{spanish.id} | show body_en:200")["text"]
    # The monthly cap stops the run and says so.
    _item(session, user, "7", "Ein vollständiger Leitfaden für Vektordatenbanken und ihre Indizes", lang="de")
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(llm.BudgetError("cap reached")))
    assert translate.translate(session, user.id)["stopped"] == "cap reached"


def test_x_translation_is_kept_by_the_parser():
    out = {}
    plain = parse_tweet(tweet("1", "hello"), out, True)
    assert "body_en" not in plain.fields
    data = {"translation": "Tom &amp; Jerry is a good show", "source_language": "ta", "destination_language": "en"}
    item = parse_tweet(tweet("2", "டாம் அண்ட் ஜெர்ரி", grok_translated_post_with_availability={"data": data}), out, True)
    assert (item.fields["body_en"], item.fields["translation_source"]) == ("Tom & Jerry is a good show", "x")


def test_media_summary_is_part_of_the_item_text(session, user):
    item = _item(session, user, "1", "watch this")
    before = item.content_hash
    session.add_all([
        ItemMedia(item_id=item.id, source_key="v", type="video", position=0, extract_kind="transcript", extract_status="done",
                  extract_text="[00:00] so today we look at write ahead logging " * 40, extract_summary="A talk on how Postgres WAL works."),
        ItemMedia(item_id=item.id, source_key="p", type="photo", position=1, extract_kind="description", extract_status="done",
                  extract_text="A diagram of checkpointing."),
        ItemLink(item_id=item.id, url="https://example.org", domain="example.org", title="Late link", position=0)])
    session.flush()
    reindex(session, [item.id])
    session.commit()
    session.refresh(item)
    assert content_hash_of(session, item) != before
    # search_text (fuzzy, regex, snippets) holds the gists, not the whole transcript
    assert "A talk on how Postgres WAL works." in item.search_text and "A diagram of checkpointing." in item.search_text
    assert "write ahead logging" not in item.search_text
    count = lambda q: run_query(session, user.id, f"where {q} | count")["n"]  # noqa: E731
    assert count("in:transcript logging") == 1 and count("in:image checkpointing") == 1 and count("in:image WAL") == 1
    # Jev reads the gists before the links
    read = item_texts(session, user.id, [item.id])[item.id]
    assert read.index("A talk on how Postgres WAL") < read.index("A diagram") < read.index("Late link")
    assert "A talk on how Postgres WAL" in run_query(session, user.id, f"where id:{item.id} | show media:300")["text"]
    # an item with none of these extras keeps the hash it had before they existed
    plain = _item(session, user, "2", "plain")
    assert plain.content_hash == hashlib.sha256("\x1fplain".encode()).hexdigest()


def test_a_long_post_leaves_room_for_what_was_learned_elsewhere(session, user):
    """The one 2,000-character cut comes after media, links, described lines and the agent's note are added."""
    item = _item(session, user, "1", "Long post. " + "opinion " * 311, evidence={"describe": ["A walkthrough of index tuning."]},
                 agent_note="Kept for the HNSW parameters.", note="my private remark")
    assert len(item.body) == 2499
    session.add_all([
        ItemMedia(item_id=item.id, source_key="p", type="photo", position=0, alt_text="Slide one", extract_kind="description",
                  extract_status="done", extract_text="A chart of recall against latency."),
        ItemLink(item_id=item.id, url="https://example.org", domain="example.org", title="Tuning guide", description="How to pick m.", position=0)])
    session.commit()
    read = item_texts(session, user.id, [item.id])[item.id]
    assert len(read) <= 2000 and read.startswith("Long post.")
    for learned in ("Slide one", "A chart of recall against latency.", "Tuning guide", "How to pick m.", "A walkthrough of index tuning.",
                    "Kept for the HNSW parameters."):
        assert learned in read, learned
    assert "my private remark" not in read


def test_new_items_get_previews_and_translations_on_their_settings(session, user, monkeypatch):
    calls = []
    monkeypatch.setattr(link_previews, "fill", lambda session, user_id, ids: calls.append(("links", ids)) or {})
    monkeypatch.setattr(translate, "translate", lambda session, user_id, ids: 1 / 0)  # a failure is logged, not raised
    monkeypatch.setattr(llm, "has_key", lambda model: True)
    enrich.run(session, user.id, [1, 2])
    assert calls == [("links", [1, 2])]


def test_original_languages_setting(client):
    assert client.get("/api/settings").json()["original_languages"] == ["ta"]
    assert client.patch("/api/settings", json={"original_languages": ["ta", "hi"]}).json()["original_languages"] == ["ta", "hi"]
    for bad in (["Tamil"], [1], "ta", ["ta"] * 31):
        assert client.patch("/api/settings", json={"original_languages": bad}).status_code == 422
