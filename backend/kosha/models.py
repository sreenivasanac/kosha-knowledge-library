"""SQLAlchemy models for every table in DESIGN.md section 4, with the taxonomy
tables of migration 0006 (Option 2B: runs, categories, facets, decisions).

Owned tables carry `user_id`. Child tables (media, links, relations, ...)
inherit ownership from their item and do not repeat it. The run-scoped taxonomy
tables repeat `user_id` and `run_id` in composite foreign keys, so a row can
never join two accounts or two runs; the CHECKs live in the migration only.
"""
import uuid
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Sequence,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from kosha.config import DEFAULT_MAX_CATEGORIES, EMBEDDING_DIM


class Ltree(UserDefinedType):
    """Postgres `ltree`; values travel as dotted strings ("12.88.340")."""

    cache_ok = True

    def get_col_spec(self, **kw):
        return "LTREE"


class Base(DeclarativeBase):
    pass


TZ = DateTime(timezone=True)
NOW = func.now()


def _pk() -> Mapped[int]:
    return mapped_column(BigInteger, primary_key=True, autoincrement=True)


def _user(index: bool = True) -> Mapped[int]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=index)


def _item(pk: bool = False) -> Mapped[int]:
    return mapped_column(ForeignKey("items.id", ondelete="CASCADE"), primary_key=pk, index=not pk)


# --- Accounts ---------------------------------------------------------------
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = _pk()
    email: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, server_default="user")  # admin, user
    disabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    last_login_at: Mapped[datetime | None] = mapped_column(TZ)
    onboarding_completed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    onboarding: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))  # step -> done | skipped


class AuthLink(Base):
    """Single-use links an admin hands out: an invite to sign up, or a
    password reset for one user. Only the SHA-256 of the token is stored."""

    __tablename__ = "auth_links"
    id: Mapped[int] = _pk()
    kind: Mapped[str] = mapped_column(Text)  # invite, reset
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    # reset: whose password; invite: who signed up with it (set when used)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    expires_at: Mapped[datetime] = mapped_column(TZ)
    used_at: Mapped[datetime | None] = mapped_column(TZ)


class InstanceSetting(Base):
    """Settings of the whole instance, set by an admin: `signups`, `landing`,
    `caps`, and the API keys (`key:<name>`, encrypted; kosha/keys.py)."""

    __tablename__ = "instance_settings"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)


class DemoQueryVector(Base):
    """Demo mode only: the vectors of the suggested searches, computed when the
    bundle was built, so a demo never calls the embedding API."""

    __tablename__ = "demo_query_vectors"
    query: Mapped[str] = mapped_column(Text, primary_key=True)  # trimmed, lower case
    model: Mapped[str] = mapped_column(Text, primary_key=True)
    vector: Mapped[list[float]] = mapped_column(HALFVEC(EMBEDDING_DIM))


class ApiToken(Base):
    """Bearer tokens for the extension and MCP. Only the SHA-256 is stored."""

    __tablename__ = "api_tokens"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    name: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    last_used_at: Mapped[datetime | None] = mapped_column(TZ)


class Setting(Base):
    __tablename__ = "settings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)


class Keybinding(Base):
    __tablename__ = "keybindings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    action: Mapped[str] = mapped_column(Text, primary_key=True)
    keys: Mapped[str] = mapped_column(Text)


# --- Items ------------------------------------------------------------------
items_seq = Sequence("items_seq")

class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    # Stable number for pagination; never changes after insert.
    seq: Mapped[int] = mapped_column(BigInteger, items_seq, server_default=items_seq.next_value(), unique=True)
    source: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(Text)
    is_saved: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # X: the raw bookmark-timeline sortIndex. Larger means saved later.
    saved_order: Mapped[int | None] = mapped_column(BigInteger)
    saved_at: Mapped[datetime | None] = mapped_column(TZ)
    saved_at_est: Mapped[datetime | None] = mapped_column(TZ)
    captured_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    content_types: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    author_name: Mapped[str | None] = mapped_column(Text)
    author_handle: Mapped[str | None] = mapped_column(Text)
    author_avatar: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[datetime | None] = mapped_column(TZ)
    lang: Mapped[str | None] = mapped_column(Text)
    # The body in English, for an item in another language, and where it came from: "x" (the
    # translation X sent with the post) or the id of the model that wrote it. "none" in
    # `translation_source` alone means it was checked and needs none.
    body_en: Mapped[str | None] = mapped_column(Text)
    translation_source: Mapped[str | None] = mapped_column(Text)
    likes: Mapped[int | None] = mapped_column(BigInteger)
    reposts: Mapped[int | None] = mapped_column(BigInteger)
    replies: Mapped[int | None] = mapped_column(BigInteger)
    views: Mapped[int | None] = mapped_column(BigInteger)
    duration_s: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[str | None] = mapped_column(Text)
    summary_method: Mapped[str | None] = mapped_column(Text)
    summary_status: Mapped[str] = mapped_column(Text, server_default="none")
    starred: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    note: Mapped[str | None] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(TZ)
    archived_at: Mapped[datetime | None] = mapped_column(TZ)
    content_hash: Mapped[str | None] = mapped_column(Text)
    # Set when the source says the post is deleted, private or withheld; the
    # row is kept (with `raw`) so a bookmark is never dropped silently.
    unavailable_reason: Mapped[str | None] = mapped_column(Text)
    # Written by agents, read by the scorer (kosha.jev.items): a short note, and evidence lines by
    # source ({"describe": [...]}). The owner's own `note` is private and never scored.
    agent_note: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Original payloads, one key per capture format ("graphql", "api", ...).
    # Deferred: large, and list queries never need it.
    raw: Mapped[dict | None] = mapped_column(JSONB, deferred=True)
    # Search columns, written by `kosha.search.index.reindex` (they draw on
    # quoted posts, links and media extracts, so Postgres cannot generate them).
    # Weights: tsv = A title+author, B body, C quoted text+links, D summary;
    # tsv_extra = A note, B transcripts, C image descriptions and alt text.
    search_text: Mapped[str | None] = mapped_column(Text)
    tsv: Mapped[str | None] = mapped_column(TSVECTOR)
    tsv_extra: Mapped[str | None] = mapped_column(TSVECTOR)

    __table_args__ = (
        UniqueConstraint("user_id", "source", "source_id"),
        UniqueConstraint("id", "user_id", name="uq_items_id_user"),  # what the taxonomy tables' composite keys point at
        Index("ix_items_tsv", "tsv", postgresql_using="gin"),
        Index("ix_items_tsv_extra", "tsv_extra", postgresql_using="gin"),
        Index("ix_items_search_text_trgm", "search_text", postgresql_using="gin",
              postgresql_ops={"search_text": "gin_trgm_ops"}),
        Index("ix_items_order", "user_id", text("saved_order DESC NULLS FIRST"), text("seq DESC")),
    )


class ItemMedia(Base):
    __tablename__ = "item_media"
    id: Mapped[int] = _pk()
    item_id: Mapped[int] = _item()
    # The source's own key for the file (X media_key, else the URL); lets two
    # captures of the same post merge into one row.
    source_key: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)  # photo, video, animated_gif, audio, document
    mime_type: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    original_url: Mapped[str | None] = mapped_column(Text)
    preview_url: Mapped[str | None] = mapped_column(Text)
    variants: Mapped[list | None] = mapped_column(JSONB)
    local_path: Mapped[str | None] = mapped_column(Text)
    local_preview_path: Mapped[str | None] = mapped_column(Text)
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    alt_text: Mapped[str | None] = mapped_column(Text)
    extract_text: Mapped[str | None] = mapped_column(Text)
    # What the media is about, in a few sentences; set beside a transcript (a description is its own summary).
    extract_summary: Mapped[str | None] = mapped_column(Text)
    extract_kind: Mapped[str | None] = mapped_column(Text)  # transcript, description, ocr
    extract_format: Mapped[str | None] = mapped_column(Text)  # plain, timestamped
    extract_status: Mapped[str] = mapped_column(Text, server_default="none")
    extract_model: Mapped[str | None] = mapped_column(Text)
    extract_lang: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("item_id", "source_key"),)


class ItemRelation(Base):
    __tablename__ = "item_relations"
    id: Mapped[int] = _pk()
    from_item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    relation: Mapped[str] = mapped_column(Text)  # quotes, replies_to, thread_member
    to_item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"), index=True)
    to_source_id: Mapped[str] = mapped_column(Text, index=True)
    position: Mapped[int | None] = mapped_column(Integer)
    target_state: Mapped[str] = mapped_column(Text, server_default="missing")  # held, missing, unavailable

    __table_args__ = (UniqueConstraint("from_item_id", "relation", "to_source_id"),)


class ItemLink(Base):
    __tablename__ = "item_links"
    id: Mapped[int] = _pk()
    item_id: Mapped[int] = _item()
    url: Mapped[str] = mapped_column(Text)  # expanded
    domain: Mapped[str | None] = mapped_column(Text, index=True)
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime | None] = mapped_column(TZ)  # when the page was read for its title (kosha.link_previews)
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (UniqueConstraint("item_id", "url"),)


# --- Taxonomy (Option 2B) ---------------------------------------------------
def _run_fk() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["run_id", "user_id"], ["organization_runs.id", "organization_runs.user_id"], ondelete="CASCADE")


def _item_fk() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["item_id", "user_id"], ["items.id", "items.user_id"], ondelete="CASCADE")


def _big() -> Mapped[int]:
    return mapped_column(BigInteger)


class OrganizationRun(Base):
    """One organization of the library: a taxonomy with its assignments. The
    active one is what the app shows; the others are trials or history."""

    __tablename__ = "organization_runs"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)  # draft, running, review, promoted, archived, discarded
    strategy: Mapped[str] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    max_categories: Mapped[int] = mapped_column(SmallInteger, server_default=text(str(DEFAULT_MAX_CATEGORIES)))
    profile_hash: Mapped[str | None] = mapped_column(Text)
    corpus_rev: Mapped[str | None] = mapped_column(Text)
    spend_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    params: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    control_state: Mapped[str] = mapped_column(Text, server_default="running")  # running, pause_requested, pausing, paused, stop_requested, stopped, awaiting_gate
    active_gate: Mapped[str | None] = mapped_column(Text)  # gate_1, gate_2, gate_3a, gate_3b, gate_4
    gated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    last_agent_seen_at: Mapped[datetime | None] = mapped_column(TZ)
    approved_digests: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    phase_summary: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    promoted_at: Mapped[datetime | None] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)

    __table_args__ = (UniqueConstraint("id", "user_id"),)


class OwnerFeedback(Base):
    """Append-only owner steer notes, gate feedback, and inline item/folder comments (v15.2).

    Single source of truth (no duplicate steer_note column). Returned to MCP agents while ``queued``
    and marked ``acknowledged`` only when the agent explicitly acks by ID with per-destination receipts.
    """

    __tablename__ = "owner_feedback"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user(index=False)
    run_id: Mapped[int] = _big()
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    body: Mapped[str] = mapped_column(Text)
    targets: Mapped[list] = mapped_column(JSONB, server_default=text("""'["ade_steer"]'::jsonb"""))
    context_ref: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default="queued")  # queued, acknowledged
    receipts: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    acknowledged_at: Mapped[datetime | None] = mapped_column(TZ)

    __table_args__ = (
        ForeignKeyConstraint(["run_id", "user_id"], ["organization_runs.id", "organization_runs.user_id"], ondelete="CASCADE"),
        Index("ix_owner_feedback_run_status", "run_id", "status", "id"),
    )


class MapCoord(Base):
    """Cached 2-D UMAP coordinates & projection metadata per embedding version (v15.2)."""

    __tablename__ = "map_coords"
    map_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = _user()
    run_id: Mapped[int | None] = mapped_column(BigInteger)
    embedding_rev: Mapped[str] = mapped_column(Text)
    params: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    coords: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))  # [[item_id, x, y, gid], ...]
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (
        Index("ix_map_coords_user_rev", "user_id", "embedding_rev"),
    )


class UserActiveRun(Base):
    """Which run an account sees, and the one before it. Promote and roll back swap these pointers."""

    __tablename__ = "user_active_runs"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    active_run_id: Mapped[int] = _big()
    previous_run_id: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW, onupdate=NOW)

    __table_args__ = (
        ForeignKeyConstraint(["active_run_id", "user_id"], ["organization_runs.id", "organization_runs.user_id"]),
        ForeignKeyConstraint(["previous_run_id", "user_id"], ["organization_runs.id", "organization_runs.user_id"]),
    )


categories_id_seq = Sequence("categories_id_seq")


class Category(Base):
    __tablename__ = "categories"
    # The id comes from an explicit sequence so `path` can contain it at insert.
    id: Mapped[int] = mapped_column(BigInteger, categories_id_seq, server_default=categories_id_seq.next_value(), primary_key=True)
    user_id: Mapped[int] = _big()
    run_id: Mapped[int] = _big()
    # The same category in every run: it survives rename, move, forking and promotion.
    stable_id: Mapped[uuid.UUID] = mapped_column(UUID, default=uuid.uuid4)
    parent_id: Mapped[int | None] = mapped_column(BigInteger)
    # Dotted category ids from the root to this one. Rename changes no path; move rewrites the subtree's.
    path: Mapped[str] = mapped_column(Ltree)
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)  # one line; the scorer files posts by it
    scorable: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    depth: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(Text, server_default="approved")  # proposed, approved, rejected
    origin: Mapped[str] = mapped_column(Text, server_default="agent")  # human, agent, classifier, import
    color: Mapped[str | None] = mapped_column(Text)
    sort: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (
        _run_fk(),
        UniqueConstraint("id", "user_id", "run_id"),
        ForeignKeyConstraint(["parent_id", "user_id", "run_id"], ["categories.id", "categories.user_id", "categories.run_id"],
                             ondelete="CASCADE"),
        # Sibling names are unique; top-level categories (NULL parent) count as siblings.
        UniqueConstraint("user_id", "run_id", "parent_id", "slug", postgresql_nulls_not_distinct=True),
        UniqueConstraint("user_id", "run_id", "stable_id"),
        Index("idx_categories_path_gist", "path", postgresql_using="gist"),
    )


class Facet(Base):
    """A flat dimension beside the tree ("Format", "Use"): one or several of its values per item."""

    __tablename__ = "facets"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _big()
    run_id: Mapped[int] = _big()
    stable_id: Mapped[uuid.UUID] = mapped_column(UUID, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    selection: Mapped[str] = mapped_column(Text, server_default="multi")  # single, multi
    status: Mapped[str] = mapped_column(Text, server_default="approved")
    color: Mapped[str | None] = mapped_column(Text)
    sort: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (
        _run_fk(),
        UniqueConstraint("id", "user_id", "run_id"),
        UniqueConstraint("user_id", "run_id", "slug"),
        UniqueConstraint("user_id", "run_id", "stable_id"),
    )


class FacetValue(Base):
    __tablename__ = "facet_values"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _big()
    run_id: Mapped[int] = _big()
    facet_id: Mapped[int] = _big()
    stable_id: Mapped[uuid.UUID] = mapped_column(UUID, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    scorable: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    status: Mapped[str] = mapped_column(Text, server_default="approved")
    origin: Mapped[str] = mapped_column(Text, server_default="agent")
    sort: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        ForeignKeyConstraint(["facet_id", "user_id", "run_id"], ["facets.id", "facets.user_id", "facets.run_id"], ondelete="CASCADE"),
        UniqueConstraint("id", "facet_id", "user_id", "run_id"),
        UniqueConstraint("facet_id", "slug"),
        UniqueConstraint("facet_id", "stable_id"),
    )


class HumanDecision(Base):
    """What the owner ruled about one item, by stable id: it outlives runs and
    is applied again to whichever run becomes active (kosha.taxonomy_service)."""

    __tablename__ = "human_decisions"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _big()
    item_id: Mapped[int] = _big()
    target_kind: Mapped[str] = mapped_column(Text)  # category, facet_value, state
    target_stable_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    facet_stable_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    decision: Mapped[str] = mapped_column(Text)  # pinned, rejected, rejected_subtree
    role: Mapped[str | None] = mapped_column(Text)  # of a pinned category
    pinned_state: Mapped[str | None] = mapped_column(Text)  # unplaced, skipped
    # The wall clock, not the transaction's start: a confirm token is bound to the latest one.
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=func.clock_timestamp())

    __table_args__ = (
        _item_fk(),
        Index("uq_hd_target", "user_id", "item_id", "target_kind", "target_stable_id", unique=True,
              postgresql_where=text("target_stable_id IS NOT NULL")),
        Index("uq_hd_state", "user_id", "item_id", unique=True, postgresql_where=text("target_kind = 'state'")),
        Index("uq_hd_primary", "user_id", "item_id", unique=True,
              postgresql_where=text("target_kind = 'category' AND decision = 'pinned' AND role = 'primary'")),
        Index("idx_human_decisions_item", "user_id", "item_id"),
    )


class ItemEvalState(Base):
    """What the scorer found for one item in one run. The disposition (placed,
    facet_only, unplaced, unscored, skipped) is derived, never stored."""

    __tablename__ = "item_eval_state"
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = _big()
    evaluated_hash: Mapped[str | None] = mapped_column(Text)  # of the text that was scored; None: never scored
    skipped: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    doubtful: Mapped[list] = mapped_column("doubtful_json", JSONB, server_default=text("'[]'::jsonb"))
    near_misses: Mapped[list] = mapped_column("near_misses_json", JSONB, server_default=text("'[]'::jsonb"))  # [[stable id, score], ...]
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (_item_fk(), _run_fk())


class ItemCategory(Base):
    __tablename__ = "item_categories"
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    category_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = _big()
    role: Mapped[str] = mapped_column(Text)  # primary, secondary, other
    confidence: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(Text, server_default="classifier")  # human, agent, classifier, import
    # On a human row: what had filed the item here before the owner pinned it. Unpinning gives the row back to it.
    replaced_source: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (
        _item_fk(),
        ForeignKeyConstraint(["category_id", "user_id", "run_id"], ["categories.id", "categories.user_id", "categories.run_id"],
                             ondelete="CASCADE"),
        Index("uq_kosha_ic_primary", "item_id", "run_id", unique=True, postgresql_where=text("role = 'primary'")),
        Index("uq_kosha_ic_secondary", "item_id", "run_id", unique=True, postgresql_where=text("role = 'secondary'")),
        Index("idx_kosha_ic_cat", "run_id", "category_id"),
    )


class ItemFacet(Base):
    __tablename__ = "item_facets"
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    facet_value_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = _big()
    facet_id: Mapped[int] = _big()
    confidence: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(Text, server_default="classifier")
    replaced_source: Mapped[str | None] = mapped_column(Text)  # see ItemCategory
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (
        _item_fk(),
        ForeignKeyConstraint(["facet_value_id", "facet_id", "user_id", "run_id"],
                             ["facet_values.id", "facet_values.facet_id", "facet_values.user_id", "facet_values.run_id"],
                             ondelete="CASCADE"),
        Index("idx_kosha_if_val", "run_id", "facet_value_id"),
    )


class IntentQuestion(Base):
    """A question an organizing agent asked the owner, answered on /organize."""

    __tablename__ = "intent_questions"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user(index=False)  # the (user_id, status) index covers it
    run_id: Mapped[int | None] = mapped_column(BigInteger)
    question: Mapped[str] = mapped_column(Text)
    context_summary: Mapped[str] = mapped_column(Text, server_default="")
    kind: Mapped[str] = mapped_column(Text, server_default="single")  # single, multi, text
    options: Mapped[list] = mapped_column("options_json", JSONB, server_default=text("'[]'::jsonb"))  # [{label, description}]
    sample_item_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default=text("'{}'"))
    parked_set_name: Mapped[str | None] = mapped_column(Text)  # the @set of posts that wait for the answer
    status: Mapped[str] = mapped_column(Text, server_default="open")  # open, answered, skipped
    answer_text: Mapped[str | None] = mapped_column(Text)
    selected_options: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))  # labels
    targets: Mapped[list] = mapped_column(JSONB, server_default=text("""'["ade_steer"]'::jsonb"""))
    applied_rule: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    answered_at: Mapped[datetime | None] = mapped_column(TZ)

    __table_args__ = (
        ForeignKeyConstraint(["run_id", "user_id"], ["organization_runs.id", "organization_runs.user_id"],
                             ondelete="SET NULL (run_id)"),
        Index("ix_intent_questions_user_status", "user_id", "status"),
    )


# --- Source folders ---------------------------------------------------------
class Collection(Base):
    __tablename__ = "collections"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    source: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)  # x_folder, youtube_playlist, linkedin, dewey_folder, browser_folder
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (UniqueConstraint("user_id", "source", "source_id"),)


class ItemCollection(Base):
    __tablename__ = "item_collections"
    item_id: Mapped[int] = _item(pk=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True, index=True)
    position: Mapped[int | None] = mapped_column(BigInteger)  # the folder timeline's own sortIndex


# --- Search / pipeline support (filled by later work) ------------------------
class ItemEmbedding(Base):
    __tablename__ = "item_embeddings"
    item_id: Mapped[int] = _item(pk=True)
    model: Mapped[str] = mapped_column(Text, primary_key=True)
    content_hash: Mapped[str] = mapped_column(Text)
    vector: Mapped[list[float]] = mapped_column(HALFVEC(EMBEDDING_DIM))


class ResultSet(Base):
    __tablename__ = "result_sets"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    run_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(Text)
    query: Mapped[str | None] = mapped_column(Text)
    item_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default=text("'{}'"))
    # Ranking score per id, same order; NULL for sets that carry no ranking.
    scores: Mapped[list[float] | None] = mapped_column(ARRAY(Float))
    # Jev answers attached by pipeline stages: {alias: {item id: value 0..1}}.
    answers: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    expires_at: Mapped[datetime | None] = mapped_column(TZ)

    __table_args__ = (UniqueConstraint("user_id", "name"),)


class ScoreCacheRow(Base):
    """A paid answer under Constella's opaque key (provider, model, layout,
    question and text are all in it), so nothing is ever paid for twice."""

    __tablename__ = "score_cache"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    cache_key: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    layout: Mapped[str] = mapped_column(Text)
    value: Mapped[float | None] = mapped_column(Float)
    selected: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    probabilities: Mapped[dict | list | None] = mapped_column("probabilities_json", JSONB)  # by option, or a list by level
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class EnrichCacheRow(Base):
    """A description line already paid for (constella.enrich's line cache)."""

    __tablename__ = "enrich_cache"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    cache_key: Mapped[str] = mapped_column(Text, primary_key=True)
    line: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class SpendLedger(Base):
    """Every paid call (X, Voyage, Jev, LLM, speech-to-text)."""

    __tablename__ = "spend_ledger"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    provider: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(Text)
    units: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    meta: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class List(Base):
    __tablename__ = "lists"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class ListItem(Base):
    __tablename__ = "list_items"
    list_id: Mapped[int] = mapped_column(ForeignKey("lists.id", ondelete="CASCADE"), primary_key=True)
    item_id: Mapped[int] = _item(pk=True)
    position: Mapped[int | None] = mapped_column(Integer)
    added_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class SavedView(Base):
    __tablename__ = "saved_views"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    name: Mapped[str] = mapped_column(Text)
    query: Mapped[str] = mapped_column(Text, server_default="")
    params: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)


class SearchHistory(Base):
    """Recent searches for the empty search bar; one row per distinct query."""

    __tablename__ = "search_history"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    query: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (UniqueConstraint("user_id", "query"),)


# --- Sync and capture -------------------------------------------------------
class SyncState(Base):
    __tablename__ = "sync_state"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[dict | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW, onupdate=NOW)


class Capture(Base):
    """A raw envelope exactly as received (docs/CAPTURE_CONTRACT.md)."""

    __tablename__ = "captures"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    source: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict | None] = mapped_column(JSONB)
    payload: Mapped[dict | list | None] = mapped_column(JSONB)
    # Hash of source + kind + payload: posting the same batch twice reuses the row.
    payload_hash: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    parsed_at: Mapped[datetime | None] = mapped_column(TZ)
    parse_error: Mapped[str | None] = mapped_column(Text)
    items_new: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    items_updated: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    items_unchanged: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (UniqueConstraint("user_id", "payload_hash"),)


class DeletedItem(Base):
    """Hard-deleted items, so a later sync does not bring them back."""

    __tablename__ = "deleted_items"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    source: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(Text)
    deleted_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)

    __table_args__ = (UniqueConstraint("user_id", "source", "source_id"),)


class UndoBatch(Base):
    """Prior state of the rows one bulk action touched (not in DESIGN.md's list;
    needed for `POST /api/undo/{batch_id}`)."""

    __tablename__ = "undo_batches"
    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user()
    before: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TZ, server_default=NOW)
    undone_at: Mapped[datetime | None] = mapped_column(TZ)
