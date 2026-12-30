"""Phase 2B.1 (Design Plan v15.2) backend, control-plane, spatial MVP, and PLAYBOOK.md parser smoke tests."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest
from constella.providers import Answer
from sqlalchemy import select

from kosha import jev, runs, taxonomy_service as taxonomy
from kosha.config import DEFAULT_DECIDER, DEFAULT_SETTINGS, REPO_ROOT
from kosha.models import Item, ItemEmbedding, MapCoord, OwnerFeedback, ResultSet
from kosha.pipeline.executor import GROUPS_MAX_K, SHORTLIST_LABELS, STAGES, run_query
from kosha.pipeline.parser import split
from kosha.search.embeddings import DOC_MODEL
from kosha.search.query import QueryError, parse

from .test_pipeline import FakeJev, fake, filed, lib, q  # noqa: F401


def test_config_v15_2_defaults():
    assert DEFAULT_DECIDER == "typesafe"
    assert DEFAULT_SETTINGS["jev_run_budget_usd"] >= 5.0
    assert DEFAULT_SETTINGS["jev_run_max_budget_usd"] >= 15.0
    assert DEFAULT_SETTINGS["jev_monthly_budget_usd"] >= 25.0
    assert GROUPS_MAX_K == 200
    assert SHORTLIST_LABELS >= 16


def test_where_rejects_bare_set_stage_keywords():
    for bad in ("union", "intersect", "except"):
        with pytest.raises(QueryError, match="pipeline stage"):
            parse(f"source:x {bad} @foo")
    # Quoted literal word still parses fine
    parsed = parse('source:x "union"')
    assert parsed.filter is not None


def test_playbook_examples_parser_smoke():
    """CI smoke test: every backtick pipeline example in docs/PLAYBOOK.md must parse cleanly with valid stages."""
    playbook = (REPO_ROOT / "docs" / "PLAYBOOK.md").read_text(encoding="utf-8")
    # Extract backtick code spans that look like pipelines
    spans = re.findall(r"`([^`\n]+)`", playbook)
    valid_sources = {"where", "@", "all", "group_cards", "map_region", "map_overlay"}
    checked = 0
    for span in spans:
        s = span.strip()
        if not any(s.startswith(prefix) for prefix in ("all |", "where ", "@", "group_cards ", "map_region ", "map_overlay ")):
            continue
        # Skip single-token references like `@needs_new_folder` or `@set` or `where (...)`
        if " " not in s and "|" not in s:
            continue
        if "..." in s or "<" in s or "…" in s:
            # Substitute concrete placeholder values so we still validate the grammar & stage names
            s = (
                s.replace("...", "")
                .replace("<map_id>", "m_1_abc_g")
                .replace("<x1> <y1> <x2> <y2>", "0 0 1 1")
                .replace("<cx> <cy> <r>", "0 0 1")
                .replace("<x1,y1;x2,y2;...>", "0,0;1,0;1,1")
                .replace("<k>", "20")
                .replace("<path>", "AI")
                .replace("<question>", "Is this about AI?")
                .replace("<cutoff>", "0.8")
                .replace("<slug>", "topic")
                .replace("<id>", "1")
            )
            s = re.sub(r"\s+", " ", s).strip()
        if s.startswith("where (") and ")" in s and s.endswith(")"):
            continue  # prose shorthand like `where (...)`
        stages = split(s)
        assert stages[0].name in valid_sources, f"Invalid source in PLAYBOOK example: {span!r}"
        for st in stages[1:]:
            assert st.name in STAGES, f"Unknown stage {st.name!r} in PLAYBOOK example: {span!r}"
        if stages[0].name == "where":
            parse(stages[0].arg)
        checked += 1
    assert checked >= 10, f"Expected >= 10 pipeline examples in PLAYBOOK.md, found {checked}"


def test_mcp_md_stripped_from_line_141_and_keeps_promote_rollback():
    mcp_doc = (REPO_ROOT / "docs" / "MCP.md").read_text(encoding="utf-8")
    assert "### Promoting a trial (`runs`)" in mcp_doc
    assert "`promote`" in mcp_doc and "`rollback`" in mcp_doc
    assert "## Playbook for a labeling agent" not in mcp_doc
    assert "docs/PLAYBOOK.md" in mcp_doc


def test_needs_you_set_exempt_from_7_day_expiry(session, user, lib):
    q(session, user, "all | head 3 | as @needs_you_agents | count")
    row = session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "needs_you_agents"))
    assert row is not None and row.expires_at is None

    q(session, user, "all | head 3 | as @regular_set | count")
    reg = session.scalar(select(ResultSet).where(ResultSet.user_id == user.id, ResultSet.name == "regular_set"))
    assert reg is not None and reg.expires_at is not None


def test_score_labels_preview_and_choice_secondary_decoupled(session, user, lib, fake, filed):
    trial = runs.start(session, user.id, "preview-test", "v15.2")
    # 1. Preview costs $0 and writes prompt preview artifact
    prev = q(session, user, "all | head 2 | score_labels kind choice targets categories preview", run_id=trial.id)
    assert prev["spent_usd"] == 0.0
    assert "prompt_preview ($0.00):" in prev["text"]
    session.refresh(trial)
    assert (trial.params or {}).get("latest_prompt_hash")

    # 2. Choice secondary decoupled from 0.85 (primary 0.55, secondary 0.30 both placed!)
    item_id = lib["rag"][0]

    def dual_choice(question, words: str) -> Answer:
        if question.kind == "choice":
            # Pick first two real category IDs
            cats = [k for k in question.options if not k.startswith("__")]
            probs = {k: 0.01 for k in question.options}
            probs[cats[0]] = 0.55
            probs[cats[1]] = 0.30
            return Answer(0.55, cats[0], 0.55, probs)
        return Answer(0.1)

    fake.answer = dual_choice
    res = q(session, user, f"where id:{item_id} | score_labels kind choice targets categories", run_id=trial.id)
    assert "placed 1 of 1, in more than one 1" in res["text"]


def test_gated_run_control_plane_feedback_and_web_session_only(client, session, user, lib, fake, filed):
    # Start a gated=true trial run
    trial = runs.start(session, user.id, "run4-gated", "v15.2", gated=True)

    # 1. Bulk apply refused before Gate 3a/3b approval
    with pytest.raises(QueryError, match="gated=true"):
        q(session, user, "all | head 2 | score_labels kind choice targets categories apply", run_id=trial.id)

    # 2. Open Gate 3a -> query halts cleanly with CONTROL: AWAITING_GATE
    runs.open_gate(session, user.id, trial, "gate_3a", "Ready for prompt & cap approval")
    halted = q(session, user, "all | count", run_id=trial.id)
    assert "CONTROL: AWAITING_GATE" in halted["text"]

    # 3. Bearer token is rejected (403) on web-session-only gate decision; web session cookie succeeds (200)
    r_bearer = client.post(
        f"/api/runs/{trial.id}/gates/gate_3a/decide",
        json={"decision": "approve", "body": "Keep AI Agents separate", "targets": ["ade_steer", "smriti_memory"]},
    )
    assert r_bearer.status_code == 403

    from fastapi.testclient import TestClient
    from kosha.app import create_app
    from kosha.auth import hash_password

    user.password_hash = hash_password("test-password-123")
    session.commit()
    web = TestClient(create_app())
    login = web.post("/api/auth/login", json={"email": user.email, "password": "test-password-123"})
    assert login.status_code == 200
    csrf = {"X-Requested-With": "kosha"}

    r = web.post(
        f"/api/runs/{trial.id}/gates/gate_3a/decide",
        json={"decision": "approve", "body": "Keep AI Agents separate", "targets": ["ade_steer", "smriti_memory"]},
        headers=csrf,
    )
    assert r.status_code == 200
    fb_id = r.json()["feedback_id"]
    assert fb_id is not None

    # 4. Queued feedback is returned WITHOUT mutating status until explicit ack_feedback
    out1 = q(session, user, "all | head 1 | count", run_id=trial.id)
    assert f"id={fb_id}" in out1["text"] and "Keep AI Agents separate" in out1["text"]
    assert len(runs.pending_feedback(session, user.id, trial.id)) == 1

    runs.ack_feedback(session, user.id, trial, [fb_id], receipts={"ade_steer": "applied", "smriti_memory": "diff_proposed"})
    assert len(runs.pending_feedback(session, user.id, trial.id)) == 0

    # 5. Pause -> next query transitions to paused and halts
    r_pause = web.post(f"/api/runs/{trial.id}/control", json={"action": "pause"}, headers=csrf)
    assert r_pause.status_code == 200
    paused_out = q(session, user, "all | count", run_id=trial.id)
    assert "CONTROL: PAUSED" in paused_out["text"]

    # 6. Resume -> query works again
    r_res = web.post(f"/api/runs/{trial.id}/control", json={"action": "resume"}, headers=csrf)
    assert r_res.status_code == 200
    ok_out = q(session, user, "all | head 1 | count", run_id=trial.id)
    assert "count: 1" in ok_out["text"]

    # 7. Gated promote rejected over bearer token (403)
    r_prom_bearer = client.post(f"/api/runs/{trial.id}/promote", json={})
    assert r_prom_bearer.status_code == 403

    # 8. Live cockpit endpoint returns full state
    live = web.get(f"/api/runs/{trial.id}/live")
    assert live.status_code == 200
    body = live.json()
    assert body["gated"] is True
    assert body["control_state"] == "running"
    assert len(body["feedback"]) == 1
    assert body["feedback"][0]["receipts"]["smriti_memory"] == "diff_proposed"


def test_spatial_map_region_overlay_group_cards_neighbors_outliers(session, user, lib, filed):
    # Ensure items have synthetic 1024-d embeddings
    all_ids = list(session.scalars(select(Item.id).where(Item.user_id == user.id)))
    rng = np.random.default_rng(123)
    existing = set(session.scalars(select(ItemEmbedding.item_id).where(ItemEmbedding.model == DOC_MODEL)))
    for item_id in all_ids:
        if item_id not in existing:
            v = rng.standard_normal(1024).astype(np.float32)
            v /= np.linalg.norm(v)
            session.add(ItemEmbedding(item_id=item_id, model=DOC_MODEL, content_hash=f"h{item_id}", vector=v.tolist()))
    session.commit()

    # 1. groups + viz persists MapCoord + PNG + HTML
    res = q(session, user, "all | groups 3 as g viz")
    m = re.search(r"map_id=(m_\S+)", res["text"])
    assert m is not None
    map_id = m.group(1)
    assert session.get(MapCoord, map_id) is not None

    # 2. group_cards paging
    cards_res = q(session, user, "group_cards @g 1..2")
    assert "Showing groups @g1..@g2" in cards_res["text"]

    # 3. map_region box & circle
    reg_res = q(session, user, f"map_region {map_id} box -100 -100 100 100 | as @all_box | count")
    assert reg_res["n"] == len(all_ids)
    circ_res = q(session, user, f"map_region {map_id} circle 0 0 100 | count")
    assert circ_res["n"] > 0

    # 4. map_overlay ($0, zero UMAP recompute)
    ov_res = q(session, user, f"map_overlay {map_id} @g1 state:uncategorized")
    assert ov_res["image"] is not None
    assert "map_overlay" in ov_res["text"]

    # 5. Exact 1024-d neighbors & outliers
    q(session, user, 'all | head 3 | label "AI"')
    out_res = q(session, user, "all | outliers top 5")
    assert out_res["n"] == 5 and "outliers (lowest cosine to centroid" in out_res["text"]
    nb_res = q(session, user, "all | skip 3 | head 5 | neighbors k=3")
    assert "neighbors (exact 1024-d cosine" in nb_res["text"]
