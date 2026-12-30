"""Kosha's MCP server (SEARCH_DESIGN.md H.2): seven tools over streamable HTTP
at /mcp, in the same process as the API and with the same bearer tokens.

The tool descriptions are the agent's only manual, so `query` carries the
whole pipeline grammar. Tools return plain text sized for a model to read.
"""
import base64
import contextvars
import json
import threading
from datetime import UTC, datetime

import anyio
from constella.core import lint
from fastapi import HTTPException
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import func, select, text
from starlette.responses import JSONResponse

from kosha import runs as organization_runs
from kosha import taxonomy_service as taxonomy
from kosha.add_item import add_item as add_one
from kosha.api import intent as intent_api
from kosha.api import taxonomy as taxonomy_api
from kosha.api.items import undo_batch
from kosha.auth import bearer_user
from kosha.config import APP_NAME, CONFIRM_TTL_S, LOCAL_SMRITI_PROFILE_PATH, MCP_PATH, PIPELINE_MAX_CHARS
from kosha.confirm import confirm_ok, confirm_token, digest_of
from kosha.db import RequestSession, SessionLocal, lock_tree
from kosha.models import IntentQuestion, Item, OrganizationRun, ResultSet, SyncState, User
from kosha.pipeline import GRAMMAR, run_query
from kosha.search.embeddings import DOC_MODEL, embed_items
from kosha.search.index import reindex
from kosha.search.query import QueryError
from kosha.summaries import summarize
from kosha.sync.x_api import sync_bookmarks

TREE_MAX_LINES = 400  # about 10 tokens a category
LINT_MAX_LINES = 30
AGENT = "agent"
SAMPLES_MAX = 6  # posts shown beside a question
QUESTIONS_MAX = 50  # in one list
METHOD_AGENT = "agent"  # items.summary_method for a summary an agent wrote; `kosha summarize` leaves it alone

mcp = MCPServer(APP_NAME.lower(), log_level="WARNING", instructions=(  # WARNING: the SDK installs a root log handler at this level
    "Kosha is a library of saved posts and pages. Use `query` for everything that reads, judges or bulk-writes items: "
    "it runs a pipeline on the server and returns counts and only the fields you ask for. Item text stays on the server; "
    "read counts, terms and short samples rather than whole items."))

_user_id: contextvars.ContextVar[int] = contextvars.ContextVar("kosha_mcp_user")


def _call(fn):
    """Run a tool's database work in a worker thread with its own session, as
    the user the bearer token belongs to. Expected errors come back as text
    the agent can act on."""
    user_id = _user_id.get()

    def work():
        with RequestSession() as session:
            try:
                return fn(session, session.get(User, user_id))
            except QueryError as exc:
                session.rollback()
                return f"ERROR at character {exc.position}: {exc.message}"
            except HTTPException as exc:
                session.rollback()
                return f"ERROR: {exc.detail}"
            except ValueError as exc:
                session.rollback()
                return f"ERROR: {exc}"

    return anyio.to_thread.run_sync(work)


def _fmt(values: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in values.items() if v is not None)


# --- query ------------------------------------------------------------------
@mcp.tool(structured_output=False, description="Run a pipeline over the library: filter, search, rerank, judge with Jev, count, show, and bulk-write with "
                      "preview. One call does a whole chain on the server.\n\n" + GRAMMAR +
                      "\nReplies start with `n=<items> spent=$<this call>` and one line of `stage in→out` per stage, with the dollars "
                      "of each paid stage (`jev`, `rerank`, `score_labels`). "
                      "A write over 25 items returns PREVIEW and a confirm token: repeat the same pipeline with `confirm`. "
                      f"A pipeline is at most {PIPELINE_MAX_CHARS} characters. "
                      "`run` is a trial run's id (see `runs`): categories and facets are then read and written there, not in the library. Give a short "
                      "`reason` with it: each stage is kept as a step of the run's trace, which the owner can read. "
                      "Errors give the character position in your pipeline.")
async def query(pipeline: str, confirm: str | None = None, run: int | None = None, reason: str | None = None):
    def work(session, user):
        result = run_query(session, user.id, pipeline, confirm, run, reason=reason)
        if result.get("image"):  # `groups ... viz`
            return [result["text"], Image(data=base64.b64decode(result["image"]), format="png")]
        return result["text"]

    return await _call(work)


# --- taxonomy ---------------------------------------------------------------
def _undo_hint(batch_id: int) -> str:
    return f"batch={batch_id} (undo: runs undo {batch_id})"


def _outline(session, user: User, loaded: taxonomy.Loaded) -> str:
    """The run's categories and facets with counts, then what is wrong with their descriptions."""
    lines: list[str] = []

    def walk(node: dict, depth: int) -> None:
        marks = "".join(f" [{m}]" for m in (node["status"] if node["status"] != "approved" else "", "" if node["scorable"] else "container") if m)
        lines.append(f"{'  ' * depth}{node['name']}  {node['count']}{marks} — {node['description']}")
        for child in node["children"]:
            walk(child, depth + 1)

    for root in taxonomy_api.category_tree(session, user.id, loaded):
        walk(root, 0)
    where = f"run {loaded.run.id} ({loaded.run.name})"
    out = [f"categories in {where} (name  posts incl. inside  [status] — description):", *lines[:TREE_MAX_LINES]] if lines else [f"No categories in {where}."]
    if len(lines) > TREE_MAX_LINES:
        out.append(f"... {len(lines) - TREE_MAX_LINES} more categories")
    for f in taxonomy_api.facet_list(session, user.id, loaded):
        out.append(f"facet {f['slug']} ({f['selection']}) — {f['description']}")
        out += [f"  {f['slug']}/{v['slug']}  {v['count']}{'' if v['scorable'] else ' [not scored]'} — {v['description']}" for v in f["values"]]
    warnings = lint(loaded.core)
    out += [f"lint {w.path_or_slug}: {w.message}" for w in warnings[:LINT_MAX_LINES]]
    if len(warnings) > LINT_MAX_LINES:
        out.append(f"... {len(warnings) - LINT_MAX_LINES} more lint messages")
    return "\n".join(out)


def _touches(session, user: User, loaded: taxonomy.Loaded, stable_ids: set[str]) -> dict[str, int]:
    """What of the owner's an operation on these categories, facets or facet values would reach."""
    rows = [n for s in stable_ids if (n := loaded.categories.get(s) or loaded.facets.get(s) or loaded.values.get(s))]
    # An agent's own, once approved, is the owner's. A facet has no origin: only an agent makes one that is not approved.
    mine = [r for r in rows if r.status != "approved" and getattr(r, "origin", AGENT) == AGENT]
    return {"nodes": len(rows), "owners": len(rows) - len(mine), "pinned_posts": len(taxonomy.pinned_to(session, loaded, stable_ids))}


def _taxonomy_op(session, user: User, run_id: int | None, op: dict) -> str:
    """One change to the categories or facets. Paths are full paths of names ("AI/RAG").

    What an agent makes is `proposed`. In a trial run it may change anything: the
    owner sees the trial before it counts. In the active run, a change to what
    the owner made, approved or pinned posts to is shown first and applied with
    a confirm token bound to this operation and to the taxonomy as it is."""
    kind = str(op.get("op", "")).lower()
    if kind not in TAXONOMY_OPS:
        raise ValueError(f'Unknown op "{kind}". Use one of: {", ".join(TAXONOMY_OPS)}')
    if missing := [f for f in TAXONOMY_OPS[kind] if not op.get(f) and op.get(f) is not False]:
        raise ValueError(f"{kind} needs {' and '.join(missing)}")
    lock_tree(session, user.id)  # before the tree is read: see lock_tree
    run = taxonomy_api.editable(session, user, run_id)
    loaded = taxonomy.load(session, run)
    text_of = lambda key: str(op.get(key) or "").strip()  # noqa: E731

    def category(key: str):
        found = loaded.find(text_of(key))
        if found is None:
            raise ValueError(f'No category at "{text_of(key)}" in run {run.id}')
        return found

    def facet():
        found = next((f for f in loaded.facets.values() if text_of("facet").casefold() in (f.slug, f.name.casefold())), None)
        if found is None:
            raise ValueError(f'No facet "{text_of("facet")}" in run {run.id}')
        return found

    def value(key: str = "value"):
        found = loaded.facet_value(text_of(key))
        if found is None:
            raise ValueError(f'No facet value "{text_of(key)}" in run {run.id}')
        return found

    # What it touches, what it says when done, and the change itself.
    touched: set[str] = set()
    if kind == "create":
        if loaded.find(text_of("path")) is not None:
            return f"exists {text_of('path')}"

        def change():
            row = taxonomy.ensure_path(session, run, text_of("path"), text_of("description"), status="proposed", origin=AGENT)
            if op.get("scorable") is False:
                taxonomy.update_category(session, run, row.id, {"scorable": False})
        name = text_of("path")
    elif kind in ("rename", "describe", "move", "set_scorable", "merge", "delete"):
        row, name = category("path"), text_of("path")
        own = str(row.stable_id)
        touched = set(loaded.branch(own)) if kind in ("move", "delete", "merge") else {own}
        if kind == "merge":
            into = category("into")
            touched.add(str(into.stable_id))
            change = lambda: taxonomy.merge_category(session, run, row.id, into.id)  # noqa: E731
            name = f"{name} into {text_of('into')}"
        elif kind == "delete":
            redirect = str(category("redirect").stable_id) if text_of("redirect") else None
            change = lambda: taxonomy.delete_category(session, run, row.id, redirect)  # noqa: E731
        else:
            changes = {"rename": lambda: {"name": text_of("name")}, "describe": lambda: {"description": text_of("description")},
                       "set_scorable": lambda: {"scorable": bool(op["scorable"])},
                       "move": lambda: {"parent_id": category("parent").id if text_of("parent") else None}}[kind]()
            change = lambda: taxonomy.update_category(session, run, row.id, changes)  # noqa: E731
    elif kind == "create_facet":
        name = text_of("name")
        change = lambda: taxonomy.save_facet(session, run, {k: op.get(k) for k in ("name", "description", "selection", "values")}, None, AGENT, "proposed")  # noqa: E731
    elif kind in ("update_facet", "delete_facet"):
        row, name = facet(), text_of("facet")
        touched = {str(row.stable_id), *(s for s, v in loaded.values.items() if v.facet_id == row.id)}
        change = (lambda: taxonomy.delete_facet(session, run, row.id)) if kind == "delete_facet" else (
            lambda: taxonomy.save_facet(session, run, {k: op[k] for k in ("name", "description", "selection") if op.get(k)}, row.id, AGENT, "proposed"))
    elif kind == "add_value":
        row, name = facet(), f"{text_of('facet')}/{text_of('name')}"
        change = lambda: taxonomy.save_value(session, run, row.id, {"name": op["name"], "description": op["description"]}, AGENT, "proposed")  # noqa: E731
    else:
        row, name = value(), text_of("value")
        touched = {str(row.stable_id)}
        if kind == "delete_value":
            redirect = str(value("redirect").stable_id) if text_of("redirect") else None
            change = lambda: taxonomy.delete_values(session, run, [row.id], redirect)  # noqa: E731
        else:
            given = {"id": row.id, "name": text_of("name") or row.name, "description": text_of("description") or row.description,
                     "scorable": op.get("scorable", row.scorable)}
            change = lambda: taxonomy.save_value(session, run, row.facet_id, given, AGENT, "proposed")  # noqa: E731

    reach = _touches(session, user, loaded, touched)
    if run.status not in taxonomy.TRIAL_STATUSES and (reach["owners"] or reach["pinned_posts"]):
        digest = digest_of("taxonomy", json.dumps({k: v for k, v in op.items() if k != "confirm"}, sort_keys=True, default=str),
                           run.id, repr(loaded.core), taxonomy.decisions_version(session, user.id))
        if not confirm_ok(user.id, digest, op.get("confirm")):
            return (f"PREVIEW {kind} {name}: nothing changed, later operations not run. It touches {reach['nodes']} categories, facets or values in the "
                    f"owner's library, {reach['owners']} of them made or approved by the owner, and {reach['pinned_posts']} posts the owner pinned there. "
                    f'To apply, send this operation again with "confirm": "{confirm_token(user.id, digest)}" (valid {CONFIRM_TTL_S // 60} min). '
                    "A trial run (`runs` start) shows the owner the change first.")
    change()
    session.commit()
    return f"{kind} {name}: ok"


# op -> the fields it cannot do without
TAXONOMY_OPS = {
    "create": ("path", "description"), "rename": ("path", "name"), "describe": ("path", "description"), "move": ("path",),
    "merge": ("path", "into"), "delete": ("path",), "set_scorable": ("path", "scorable"),
    "create_facet": ("name", "description", "values"), "update_facet": ("facet",), "delete_facet": ("facet",),
    "add_value": ("facet", "name", "description"), "update_value": ("value",), "delete_value": ("value",)}


@mcp.tool(name="taxonomy", structured_output=False, description="Read or change the categories and facets. With no `operations`: the tree with "
                      "counts, status and descriptions, the facets with their values, and lint messages about descriptions that will score badly. "
                      "`operations` is a list applied in order, then the result is returned:\n"
                      '  {"op":"create","path":"AI/RAG","description":"Retrieval-augmented generation: ..."}  (missing parents are made too)\n'
                      '  {"op":"rename","path":"AI/RAG","name":"Retrieval"}   {"op":"describe","path":"AI/RAG","description":"..."}\n'
                      '  {"op":"move","path":"AI/RAG","parent":"ML"}  (parent "" = top level)   {"op":"merge","path":"AI/Rag2","into":"AI/RAG"}\n'
                      '  {"op":"delete","path":"AI/RAG","redirect":"AI"}  (with everything inside; redirect is where its posts go, optional)\n'
                      '  {"op":"set_scorable","path":"AI","scorable":false}  (false: a container that only groups; nothing is scored into it)\n'
                      '  {"op":"create_facet","name":"Format","description":"What kind of thing it is","selection":"single",'
                      '"values":[{"name":"Tutorial","description":"Teaches step by step"}]}\n'
                      '  {"op":"update_facet","facet":"format","selection":"multi"}   {"op":"delete_facet","facet":"format"}\n'
                      '  {"op":"add_value","facet":"format","name":"Paper","description":"..."}   {"op":"update_value","value":"format/paper",'
                      '"description":"..."}   {"op":"delete_value","value":"format/paper","redirect":"format/article"}\n'
                      "A category says what a post is about (a tree; a post has at most two). A facet says something else about it (its format, its "
                      "use) and works across all categories. Every one needs a one-line description that a yes/no question can be answered from: "
                      "it is what `score_labels` asks. What you create is proposed until the owner approves it. Work in a trial (`run`, see `runs`) "
                      "to reshape the tree: there every operation applies at once. In the owner's library, an operation on what the owner made, "
                      'approved or pinned posts to returns PREVIEW and a token: send it again with "confirm":"c_...". Changes to the tree have no undo. '
                      "File posts with `query` (... | label \"AI/RAG\", ... | facet \"format/paper\").")
async def taxonomy_tool(operations: list[dict] | None = None, run: int | None = None) -> str:
    def work(session, user):
        done = []
        for op in operations or []:
            try:
                done.append(_taxonomy_op(session, user, run, op))
                if done[-1].startswith("PREVIEW"):
                    session.rollback()
                    break
            except (ValueError, HTTPException) as exc:
                session.rollback()
                done.append(f"FAILED {op.get('op')} {op.get('path') or op.get('value') or op.get('facet') or ''}: "
                            f"{getattr(exc, 'detail', None) or exc} (later operations not run)")
                break
        return "\n".join([*done, _outline(session, user, taxonomy.load(session, taxonomy.get_run(session, user.id, run)))])

    return await _call(work)


# --- intent -----------------------------------------------------------------
def _question_line(q: IntentQuestion) -> str:
    answer = " / ".join(filter(None, [", ".join(q.selected_options), q.answer_text]))
    options = " options: " + "; ".join(o["label"] for o in q.options) if q.options else ""
    return (f"question={q.id} [{q.status}] {q.question}{options}" + (f"\n  answer: {answer}" if answer else "")
            + (f"\n  rule: {q.applied_rule}" if q.applied_rule else "") + (f"\n  parked: @{q.parked_set_name}" if q.parked_set_name else ""))


@mcp.tool(name="intent", structured_output=False, description="What the owner wants, asked and remembered. Ask only what the posts cannot tell you and what "
                      "changes where many of them go. The owner answers in the web app under Organize, in their own time: go on with the rest. "
                      "`action`:\n"
                      '  ask_user        `question`; `kind` single, multi or text; `options` [{"label","description"}] for single and multi; `context` one line on '
                      "why it matters; `samples` up to 6 item ids; `set` the name of a saved @set whose posts wait for the answer; `run`\n"
                      "  list_questions  `status` open, answered, skipped or all: read answered ones before you label\n"
                      "  answer          `id` with `selected` (option labels) and/or `text`, when the owner told you the answer in this conversation; `rule`: "
                      "the rule you made of it\n"
                      "  skip            `id`\n"
                      "Replies name the owner's profile file on their own computer. This server cannot read it: read it yourself if you run there.")
async def intent_tool(action: str = "list_questions", question: str | None = None, kind: str = "single", options: list[dict] | None = None,
                      context: str | None = None, samples: list[int] | None = None, set: str | None = None, run: int | None = None,
                      id: int | None = None, text: str | None = None, selected: list[str] | None = None, rule: str | None = None,
                      status: str = "open") -> str:
    def work(session, user):
        if action == "ask_user":
            made = _ask_owner(session, user, question, kind, options or [], context, samples or [], (set or "").removeprefix("@") or None, run)
            session.commit()
            lines = [_question_line(made)]
        elif action == "list_questions":
            if status not in (*intent_api.STATUSES, "all"):
                raise ValueError(f"status is one of: {', '.join(intent_api.STATUSES)}, all")
            rows = session.scalars(select(IntentQuestion).where(IntentQuestion.user_id == user.id, *([IntentQuestion.status == status] if status != "all" else []))
                                   .order_by(IntentQuestion.id.desc()).limit(QUESTIONS_MAX)).all()
            lines = [_question_line(q) for q in rows] or [f"no {status} questions" if status != "all" else "no questions"]
        elif action in ("answer", "skip"):
            if id is None:
                raise ValueError(f"{action} needs id")
            row = intent_api.find(session, user.id, id)
            if action == "answer":
                intent_api.answer(row, text, selected or [], rule)
            else:
                row.status, row.answered_at = "skipped", datetime.now(UTC)
            session.commit()
            lines = [_question_line(row)]
        else:
            raise ValueError("action is one of: ask_user, list_questions, answer, skip")
        return "\n".join([*lines, f"owner's profile (on their computer, not on this server): {LOCAL_SMRITI_PROFILE_PATH}"])

    return await _call(work)


def _ask_owner(session, user: User, question: str | None, kind: str, options: list[dict], context: str | None, samples: list[int],
               parked: str | None, run_id: int | None) -> IntentQuestion:
    if not (question or "").strip():
        raise ValueError("ask_user needs question")
    if kind not in intent_api.KINDS:
        raise ValueError(f"kind is one of: {', '.join(intent_api.KINDS)}")
    choices = [{"label": str(o.get("label") or "").strip(), "description": str(o.get("description") or "").strip()} for o in options]
    labels = [c["label"] for c in choices]
    if kind == "text" and choices:
        raise ValueError("a text question has no options")
    if kind != "text" and (len(choices) < 2 or not all(labels) or len({*labels}) < len(labels)):
        raise ValueError(f"a {kind} question needs at least two options, each with its own label")
    held = set(session.scalars(select(Item.id).where(Item.user_id == user.id, Item.id == func.any(samples))))
    if missing := [i for i in samples if i not in held]:
        raise ValueError(f"No item {missing[0]}")
    if parked and session.scalar(select(ResultSet.id).where(ResultSet.user_id == user.id, ResultSet.name == parked)) is None:
        raise ValueError(f"No saved set @{parked}")
    run = taxonomy.get_run(session, user.id, run_id) if run_id is not None else None
    row = IntentQuestion(user_id=user.id, run_id=run.id if run else None, question=question.strip(), context_summary=(context or "").strip(), kind=kind,
                         options=choices, sample_item_ids=samples[:SAMPLES_MAX], parked_set_name=parked)
    session.add(row)
    session.flush()
    session.refresh(row)
    return row


# --- edit_item --------------------------------------------------------------
@mcp.tool(structured_output=False, description="Change one item (id from `query ... | show id`). Any of: `note` (your note; \"\" clears it), `summary` "
                      "(replaces the stored summary; kept as agent-written), `starred`, `read`, `archived` (true/false), "
                      "`primary_category` / `secondary_category` (a category path: files it there in that role). The reply ends with `batch=<id>`: "
                      "`runs` undo with it puts back the note, summary, state and categories this call replaced. For many items use `query` "
                      "with a write stage. To read an item: query `where id:<id> | explore`.")
async def edit_item(id: int, note: str | None = None, summary: str | None = None, starred: bool | None = None,
                    read: bool | None = None, archived: bool | None = None, primary_category: str | None = None,
                    secondary_category: str | None = None) -> str:
    def work(session, user):
        item = session.get(Item, id)
        if item is None or item.user_id != user.id:
            raise ValueError(f"No item {id}")
        now, changed = datetime.now(UTC), []
        # What this call may replace, kept as one undo batch: the item's state, note and summary, and where it is filed.
        before = {"items": [{"id": item.id, "starred": item.starred, "note": item.note,
                             "read_at": item.read_at.isoformat() if item.read_at else None,
                             "archived_at": item.archived_at.isoformat() if item.archived_at else None,
                             "summary": item.summary, "summary_method": item.summary_method, "summary_status": item.summary_status}]}
        if note is not None:
            item.note = note or None
            changed.append("note")
        if summary is not None:
            item.summary, item.summary_method, item.summary_status = summary.strip() or None, METHOD_AGENT, "done"
            changed.append("summary")
        if starred is not None:
            item.starred = starred
            changed.append("starred")
        if read is not None:
            item.read_at = (item.read_at or now) if read else None
            changed.append("read")
        if archived is not None:
            item.archived_at = (item.archived_at or now) if archived else None
            changed.append("archived")
        wanted = [(role, path) for role, path in (("primary", primary_category), ("secondary", secondary_category)) if path]
        if wanted:
            taxonomy.lock_tree(session, user.id)
            loaded = taxonomy.load(session, taxonomy.get_run(session, user.id))
            before |= taxonomy.snapshot(session, user.id, [item.id], [loaded.run.id])
            for role, path in wanted:
                found = loaded.find(path)
                if found is None:
                    raise ValueError(f'No category at "{path}". Create it with the taxonomy tool first.')
                counts = taxonomy.label(session, loaded, [(item.id, str(found.stable_id), role, None)])
                refused = {"by_hand": "the owner filed it there already", "rejected_by_you": "the owner ruled it out",
                           "over_limit": "the owner's own categories fill the limit"}
                changed.append(f"{role}_category" + "".join(f" (skipped: {why})" for k, why in refused.items() if counts[k]))
        if "note" in changed or "summary" in changed:
            reindex(session, [item.id])  # both are searchable
        if not changed:
            return f"item {id}: nothing to change"
        batch_id = taxonomy.save_batch(session, user.id, before)
        session.commit()
        return f"item {id}: changed {', '.join(changed)} {_undo_hint(batch_id)}"

    return await _call(work)


# --- add_item ---------------------------------------------------------------
@mcp.tool(structured_output=False, description="Save a new item: a `url` (Kosha reads the page's title and description itself; https pages only) "
                      "or a piece of `text`, with an optional `title`, `note` and `categories` (paths that exist, the main one "
                      "first; `taxonomy` creates new ones). The same URL twice is one item. Returns the item id. "
                      "The item is searchable by keyword at once and by meaning after `jobs` embed.")
async def add_item(url: str | None = None, text: str | None = None, title: str | None = None, note: str | None = None,
                   categories: list[str] | None = None) -> str:
    def work(session, user):
        loaded = taxonomy.load(session, taxonomy.get_run(session, user.id))
        wanted = {path: loaded.find(path) for path in categories or []}
        if missing := [path for path, found in wanted.items() if found is None]:
            raise ValueError(f'No category at "{missing[0]}". Create it with the taxonomy tool first. Nothing was added.')
        item, is_new = add_one(session, user.id, url=url, text=text, title=title, note=note)
        if wanted:
            taxonomy.lock_tree(session, user.id)
            taxonomy.label(session, loaded, [(item.id, str(found.stable_id), role, None) for found, role in
                                             zip(wanted.values(), ("primary", "secondary", *["other"] * len(wanted)))])
        session.commit()
        return f"{'added' if is_new else 'already held'} item {item.id}: {(item.title or item.body or item.url or '')[:80]}"

    return await _call(work)


# --- jobs -------------------------------------------------------------------
_embed_jobs: dict[int, dict] = {}  # user id -> {"running", "last"}: one embed job per user, and nobody sees another's


def _embed_in_background(user_id: int) -> None:
    _embed_job = _embed_jobs.setdefault(user_id, {"running": False, "last": None})

    def work():
        try:
            with SessionLocal() as session:
                _embed_job["last"] = _fmt(embed_items(session, user_id))
        except Exception as exc:  # reported by `jobs status`; the next start resumes where this stopped
            _embed_job["last"] = f"failed: {exc}"
        finally:
            _embed_job["running"] = False

    _embed_job["running"] = True
    threading.Thread(target=work, name="kosha-embed", daemon=True).start()


@mcp.tool(structured_output=False, description="Background work. `action`:\n"
                      "  status     counts of saved items, items without a summary or an embedding, items archived and waiting "
                      "to be removed at the source, the last sync per source, and whether an embed job is running\n"
                      "  summarize  write rule-built summaries for new or changed items (free)\n"
                      "  embed      embed new or changed items so `semantic`, `hybrid`, `similar` and `groups` see them "
                      "(Voyage, about $0.02 per 1,000 items; runs in the background, check with status)\n"
                      "  sync       run the official X API bookmark sync once (does nothing unless the user turned it on)")
async def jobs(action: str = "status") -> str:
    def work(session, user):
        _embed_job = _embed_jobs.setdefault(user.id, {"running": False, "last": None})
        if action == "summarize":
            return "summarize: " + _fmt(summarize(session, user.id))
        if action == "embed":
            if _embed_job["running"]:
                return "embed: already running"
            _embed_in_background(user.id)
            return "embed: started; check with action=status"
        if action == "sync":
            return "sync: " + _fmt(sync_bookmarks(session, user.id))
        if action != "status":
            raise ValueError("action is one of: status, summarize, embed, sync")
        row = session.execute(text("""
            SELECT count(*) FILTER (WHERE archived_at IS NULL) AS saved,
              count(*) FILTER (WHERE archived_at IS NULL AND summary IS NULL) AS no_summary,
              count(*) FILTER (WHERE archived_at IS NULL AND NOT EXISTS (
                  SELECT 1 FROM item_embeddings e WHERE e.item_id = items.id AND e.model = :model)) AS no_embedding,
              count(*) FILTER (WHERE archived_at IS NOT NULL) AS removal_pending
            FROM items WHERE user_id = :u AND is_saved"""), {"u": user.id, "model": DOC_MODEL}).one()
        lines = ["items: " + _fmt(row._asdict()),
                 f"embed job: {'running' if _embed_job['running'] else 'idle'}" + (f"; last: {_embed_job['last']}" if _embed_job["last"] else "")]
        for state in session.scalars(select(SyncState).where(SyncState.user_id == user.id)):
            lines.append(f"sync {state.source}: updated={state.updated_at:%Y-%m-%d %H:%M} " + _fmt({k: v for k, v in (state.state or {}).items() if not isinstance(v, (dict, list))}))
        last = session.scalar(text("SELECT max(received_at) FROM captures WHERE user_id = :u"), {"u": user.id})
        lines.append(f"last capture from the extension: {last:%Y-%m-%d %H:%M}" if last else "no captures yet")
        return "\n".join(lines)

    return await _call(work)


# --- runs -------------------------------------------------------------------
@mcp.tool(structured_output=False, description="Organization runs. The library the owner sees is one run, the active one. A trial is a copy of its "
                      "categories and facets that you reshape and fill without touching the library; the owner reviews it in the web app. `action`:\n"
                      "  start        needs `name`, `strategy`; optional `empty`, `budget_usd`, `gated` (true enforces server-side Gate 1-4 approvals & web-only promote)\n"
                      "  status       `run` (default: active): coverage, counts, spend, budget, control_state, active_gate, and queued owner_feedback\n"
                      "  open_gate    `run`, `gate` (gate_1|gate_2|gate_3a|gate_3b|gate_4), `summary`: transitions control_state -> awaiting_gate\n"
                      "  milestone    `run`, `phase`, `summary`, optional `metrics`: appends Executive Narrative milestone & touches last_agent_seen_at\n"
                      "  ack_feedback `run`, `ids` [int, ...], optional `receipts`: marks queued owner_feedback IDs acknowledged with per-destination receipts\n"
                      "  close        `run`: you are done and the owner can review it; `discard`: throw it away\n"
                      "  compare      `runs` [a, b, ...]: the same measures side by side\n"
                      "  promote      `run`: preview/confirm (refused on gated=true runs; owner promotes in Kosha /proposed)\n"
                      "  rollback     back to the library as it was before the last promote; preview and `confirm` as well\n"
                      "  undo         `batch`: reverse one write\n"
                      "  list         the active run, the one before it and the open trials; `all`: every run")
async def runs(action: str, run: int | None = None, name: str | None = None, strategy: str | None = None,
               budget_usd: float | None = None, empty: bool = False, gated: bool = False,
               gate: str | None = None, phase: str | None = None, summary: str | None = None,
               metrics: dict | None = None, ids: list[int] | None = None, receipts: dict | None = None,
               runs: list[int] | None = None, batch: int | None = None,
               confirm: str | None = None, discard: bool = False, all: bool = False) -> str:
    def switched(done: str, result: dict) -> str:
        token = result.pop("confirm_token", None)
        return f"{done}: {_fmt(result)}" if result["applied"] else f'PREVIEW (nothing changed): {_fmt(result)}\nTo apply, call again with confirm="{token}".'

    def work(session, user):
        if action == "start":
            if not name or not strategy:
                raise ValueError("start needs name and strategy")
            started = organization_runs.start(session, user.id, name, strategy, budget_usd, empty, gated=gated)
            return f"run={started.id} budget_usd={started.params['budget_usd']} gated={started.gated}. Pass run={started.id} to query and taxonomy."
        if action == "list":
            rows = organization_runs.listed(session, user.id) if not all else session.scalars(
                select(OrganizationRun).where(OrganizationRun.user_id == user.id).order_by(OrganizationRun.id.desc())).all()
            return "\n".join(_fmt({k: v for k, v in organization_runs.status(session, user.id, r).items()
                                   if k in ("run", "name", "strategy", "status", "control_state", "active_gate", "coverage", "spend_usd")}) for r in rows)
        if action == "compare":
            if not runs or len(runs) < 2:
                raise ValueError("compare needs runs=[a, b]")
            return organization_runs.compare(session, user.id, runs)
        if action == "undo":
            if batch is None:
                raise ValueError("undo needs batch")
            undo_batch(session, user.id, batch)
            return f"undone batch {batch}"
        if action == "rollback":
            return switched("rolled back", organization_runs.rollback(session, user.id, confirm))
        if action not in ("status", "close", "promote", "open_gate", "milestone", "ack_feedback"):
            raise ValueError("action is one of: start, status, open_gate, milestone, ack_feedback, close, compare, promote, rollback, undo, list")
        if run is None and action != "status":
            raise ValueError(f"{action} needs run")
        target = taxonomy.get_run(session, user.id, run)
        if action == "status":
            st = organization_runs.status(session, user.id, target)
            lines = [_fmt(st)]
            queued = organization_runs.pending_feedback(session, user.id, target.id)
            if queued:
                lines.append(f"queued_owner_feedback ({len(queued)}):")
                for fb in queued:
                    ctx_str = f" context={json.dumps(fb['context_ref'])}" if fb.get("context_ref") else ""
                    lines.append(f"  id={fb['id']} targets={','.join(fb['targets'])}{ctx_str} body={fb['body']!r}")
            return "\n".join(lines)
        if action == "open_gate":
            if not gate or not summary:
                raise ValueError("open_gate needs gate and summary")
            res = organization_runs.open_gate(session, user.id, target, gate, summary)
            return f"CONTROL: AWAITING_GATE {_fmt(res)}"
        if action == "milestone":
            if not phase or not summary:
                raise ValueError("milestone needs phase and summary")
            entry = organization_runs.record_milestone(session, user.id, target, phase, summary, metrics=metrics)
            return f"milestone recorded: {entry['phase']} — {entry['summary']}"
        if action == "ack_feedback":
            if not ids:
                raise ValueError("ack_feedback needs ids")
            updated = organization_runs.ack_feedback(session, user.id, target, ids, receipts=receipts)
            acked = [r["id"] for r in updated if r["status"] == "acknowledged"]
            pending = [r["id"] for r in updated if r["status"] != "acknowledged"]
            return f"acknowledged {len(acked)} feedback row(s): ids={acked}" + (f" (still queued pending receipts: {pending})" if pending else "")
        if action == "close":
            return ("discarded: " if discard else "closed: ") + _fmt(organization_runs.close(session, user.id, target, discard))
        if target.gated:
            raise ValueError("Gated runs can only be promoted from an authenticated web session in Kosha /proposed (never via agent bearer token)")
        return switched("promoted", organization_runs.promote(session, user.id, target, confirm))

    return await _call(work)


# --- HTTP -------------------------------------------------------------------
class McpEndpoint:
    """The ASGI endpoint mounted at /mcp: checks the bearer token against
    `api_tokens`, remembers whose call this is, then hands over to the SDK."""

    def __init__(self):
        # Stateless JSON responses: every call stands alone, so there is no session to resume or expire.
        mcp.streamable_http_app(
            streamable_http_path=MCP_PATH,
            json_response=True,
            stateless_http=True,
            # The SDK's Host-header check guards unauthenticated local servers against DNS rebinding.
            # Every call here needs a bearer token, which a rebinding page cannot supply, and the
            # check would reject any public hostname, so it is turned off.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        self.session_manager = mcp.session_manager
        self.app = StreamableHTTPASGIApp(self.session_manager)

    async def __call__(self, scope, receive, send):
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")

        def authenticate() -> int | None:
            with RequestSession() as session:
                user = bearer_user(session, header)
                session.commit()  # last_used_at
                return user.id if user else None

        user_id = await anyio.to_thread.run_sync(authenticate)
        if user_id is None:
            response = JSONResponse({"detail": "Send Authorization: Bearer <KOSHA_API_TOKEN>"}, 401,
                                    headers={"WWW-Authenticate": "Bearer"})
            return await response(scope, receive, send)
        _user_id.set(user_id)
        await self.app(scope, receive, send)

