"""The questions an organizing agent asks the owner (MCP `intent`), answered on
the web app's Organize page."""
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from kosha.auth import current_user
from kosha.config import LOCAL_SMRITI_PROFILE_PATH
from kosha.db import get_session
from kosha.models import IntentQuestion, Item, ResultSet, User
from kosha.schemas import AnswerIn
from kosha.serialize import serialize_items

router = APIRouter(prefix="/intent", tags=["intent"])
KINDS = ("single", "multi", "text")
STATUSES = ("open", "answered", "skipped")


def find(session: Session, user_id: int, question_id: int) -> IntentQuestion:
    row = session.get(IntentQuestion, question_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such question")
    return row


def answer(row: IntentQuestion, text: str | None, selected: list[str], rule: str | None = None,
           targets: list[str] | None = None) -> None:
    """A choice, a note, or both. An answered question can be answered again; the last answer holds."""
    text = (text or "").strip() or None
    labels = [o["label"] for o in row.options]
    if unknown := [s for s in selected if s not in labels]:
        raise ValueError(f"Not an option of this question: {', '.join(unknown)}")
    if row.kind == "single" and len(selected) > 1:
        raise ValueError("This question takes one option")
    if not text and not selected:
        raise ValueError("Pick an option or write an answer")
    row.answer_text, row.selected_options, row.applied_rule = text, selected, rule
    if targets is not None:
        row.targets = list(dict.fromkeys(targets)) or ["ade_steer"]
    row.status, row.answered_at = "answered", datetime.now(UTC)


def out(session: Session, user: User, rows: list[IntentQuestion]) -> list[dict]:
    wanted = {i for r in rows for i in r.sample_item_ids}
    items = session.scalars(select(Item).where(Item.user_id == user.id, Item.id.in_(wanted))).all()
    cards = {i["id"]: i for i in serialize_items(session, user.id, list(items))}
    parked = dict(session.execute(select(ResultSet.name, func.cardinality(ResultSet.item_ids)).where(
        ResultSet.user_id == user.id, ResultSet.name.in_([r.parked_set_name for r in rows if r.parked_set_name]))).all())
    return [{"id": r.id, "run_id": r.run_id, "question": r.question, "context_summary": r.context_summary, "kind": r.kind, "options": r.options,
             "sample_items": [cards[i] for i in r.sample_item_ids if i in cards], "parked_count": parked.get(r.parked_set_name, 0),
             "status": r.status, "answer_text": r.answer_text, "selected_options": r.selected_options,
             "targets": list(r.targets or ["ade_steer"]), "applied_rule": r.applied_rule,
             "created_at": r.created_at, "answered_at": r.answered_at} for r in rows]


@router.get("/questions")
def questions(status: Literal["open", "answered", "skipped", "all"] = "open", user: User = Depends(current_user),
              session: Session = Depends(get_session)) -> dict:
    """Open questions oldest first; answered and skipped ones latest first.
    `local_profile_path` is a file on the owner's own computer, named and never read here."""
    query = select(IntentQuestion).where(IntentQuestion.user_id == user.id)
    if status != "all":
        query = query.where(IntentQuestion.status == status)
    order = [IntentQuestion.id] if status in ("open", "all") else [IntentQuestion.answered_at.desc().nulls_last(), IntentQuestion.id.desc()]
    counts = dict(session.execute(select(IntentQuestion.status, func.count()).where(IntentQuestion.user_id == user.id).group_by(IntentQuestion.status)).all())
    return {"questions": out(session, user, list(session.scalars(query.order_by(*order)))),
            **{f"{s}_count": counts.get(s, 0) for s in STATUSES}, "local_profile_path": LOCAL_SMRITI_PROFILE_PATH}


@router.post("/questions/{question_id}/answer")
def answer_question(question_id: int, body: AnswerIn, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    row = find(session, user.id, question_id)
    try:
        answer(row, body.answer_text, body.selected_options, body.applied_rule, body.targets)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    session.commit()
    return out(session, user, [row])[0]


@router.post("/questions/{question_id}/skip")
def skip_question(question_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    row = find(session, user.id, question_id)
    row.status, row.answered_at = "skipped", datetime.now(UTC)
    session.commit()
    return out(session, user, [row])[0]


@router.post("/questions/{question_id}/reopen")
def reopen_question(question_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)) -> dict:
    """Put an answered or skipped question back in the queue. An answer already given stays filled in."""
    row = find(session, user.id, question_id)
    row.status, row.answered_at = "open", None
    session.commit()
    return out(session, user, [row])[0]
