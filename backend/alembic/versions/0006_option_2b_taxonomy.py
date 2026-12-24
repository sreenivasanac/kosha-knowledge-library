"""Option 2B: organization runs, categories, facets, human decisions, evaluation facts,
intent questions, and the score and enrich caches; the tag tables go

Tags are not converted: they were backed up outside the database, and the new
library starts from an empty `main-initial` run per account.

Revision ID: 0006
Revises: 0005
"""
import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

OLD_TABLES = ('item_tags', 'tags', 'label_runs', 'jev_answers', 'jev_questions')

# In order: a table comes after the ones its foreign keys name. Every run-scoped
# table repeats (user_id, run_id) in its foreign keys, so a row can never join
# two accounts or two runs.
TABLES = (
    """
    CREATE TABLE organization_runs (
        id             BIGSERIAL PRIMARY KEY,
        user_id        BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name           TEXT NOT NULL,
        status         TEXT NOT NULL CHECK (status IN ('draft','running','review','promoted','archived','discarded')),
        strategy       TEXT NOT NULL,
        provider       TEXT,
        model          TEXT,
        max_categories SMALLINT NOT NULL DEFAULT 2 CHECK (max_categories >= 1),
        profile_hash   TEXT,
        corpus_rev     TEXT,
        spend_usd      NUMERIC(12,6) NOT NULL DEFAULT 0,
        params         JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
        promoted_at    TIMESTAMPTZ,
        finished_at    TIMESTAMPTZ,
        UNIQUE (id, user_id)
    )""",
    "CREATE INDEX ix_organization_runs_user_id ON organization_runs (user_id)",
    """
    CREATE TABLE user_active_runs (
        user_id         BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        active_run_id   BIGINT NOT NULL,
        previous_run_id BIGINT,
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (active_run_id, user_id) REFERENCES organization_runs(id, user_id),
        FOREIGN KEY (previous_run_id, user_id) REFERENCES organization_runs(id, user_id)
    )""",
    "CREATE SEQUENCE categories_id_seq",
    """
    CREATE TABLE categories (
        id          BIGINT PRIMARY KEY DEFAULT nextval('categories_id_seq'),
        user_id     BIGINT NOT NULL,
        run_id      BIGINT NOT NULL,
        stable_id   UUID NOT NULL,
        parent_id   BIGINT,
        path        LTREE NOT NULL,
        slug        TEXT NOT NULL,
        name        TEXT NOT NULL,
        description TEXT NOT NULL CHECK (btrim(description) <> ''),
        scorable    BOOLEAN NOT NULL DEFAULT true,
        depth       SMALLINT NOT NULL CHECK (depth >= 1),
        status      TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('proposed','approved','rejected')),
        origin      TEXT NOT NULL DEFAULT 'agent' CHECK (origin IN ('human','agent','classifier','import')),
        color       TEXT,
        sort        INT NOT NULL DEFAULT 0,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (run_id, user_id) REFERENCES organization_runs(id, user_id) ON DELETE CASCADE,
        UNIQUE (id, user_id, run_id),
        FOREIGN KEY (parent_id, user_id, run_id) REFERENCES categories(id, user_id, run_id) ON DELETE CASCADE,
        UNIQUE NULLS NOT DISTINCT (user_id, run_id, parent_id, slug),
        UNIQUE (user_id, run_id, stable_id)
    )""",
    "ALTER SEQUENCE categories_id_seq OWNED BY categories.id",
    "CREATE INDEX idx_categories_path_gist ON categories USING GIST (path)",
    """
    CREATE TABLE facets (
        id          BIGSERIAL PRIMARY KEY,
        user_id     BIGINT NOT NULL,
        run_id      BIGINT NOT NULL,
        stable_id   UUID NOT NULL,
        slug        TEXT NOT NULL,
        name        TEXT NOT NULL,
        description TEXT NOT NULL CHECK (btrim(description) <> ''),
        selection   TEXT NOT NULL DEFAULT 'multi' CHECK (selection IN ('single','multi')),
        status      TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('proposed','approved','rejected')),
        color       TEXT,
        sort        INT NOT NULL DEFAULT 0,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (run_id, user_id) REFERENCES organization_runs(id, user_id) ON DELETE CASCADE,
        UNIQUE (id, user_id, run_id),
        UNIQUE (user_id, run_id, slug),
        UNIQUE (user_id, run_id, stable_id)
    )""",
    """
    CREATE TABLE facet_values (
        id          BIGSERIAL PRIMARY KEY,
        user_id     BIGINT NOT NULL,
        run_id      BIGINT NOT NULL,
        facet_id    BIGINT NOT NULL,
        stable_id   UUID NOT NULL,
        slug        TEXT NOT NULL,
        name        TEXT NOT NULL,
        description TEXT NOT NULL CHECK (btrim(description) <> ''),
        scorable    BOOLEAN NOT NULL DEFAULT true,
        status      TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('proposed','approved','rejected')),
        origin      TEXT NOT NULL DEFAULT 'agent' CHECK (origin IN ('human','agent','classifier','import')),
        sort        INT NOT NULL DEFAULT 0,
        FOREIGN KEY (facet_id, user_id, run_id) REFERENCES facets(id, user_id, run_id) ON DELETE CASCADE,
        UNIQUE (id, facet_id, user_id, run_id),
        UNIQUE (facet_id, slug),
        UNIQUE (facet_id, stable_id)
    )""",
    """
    CREATE TABLE human_decisions (
        id               BIGSERIAL PRIMARY KEY,
        user_id          BIGINT NOT NULL,
        item_id          BIGINT NOT NULL,
        target_kind      TEXT NOT NULL CHECK (target_kind IN ('category','facet_value','state')),
        target_stable_id UUID,
        facet_stable_id  UUID,
        decision         TEXT NOT NULL CHECK (decision IN ('pinned','rejected','rejected_subtree')),
        role             TEXT CHECK (role IN ('primary','secondary','other')),
        pinned_state     TEXT CHECK (pinned_state IN ('unplaced','skipped')),
        updated_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        CHECK ((target_kind = 'state') = (target_stable_id IS NULL)),
        FOREIGN KEY (item_id, user_id) REFERENCES items(id, user_id) ON DELETE CASCADE
    )""",
    """CREATE UNIQUE INDEX uq_hd_target ON human_decisions (user_id, item_id, target_kind, target_stable_id)
       WHERE target_stable_id IS NOT NULL""",
    "CREATE UNIQUE INDEX uq_hd_state ON human_decisions (user_id, item_id) WHERE target_kind = 'state'",
    """CREATE UNIQUE INDEX uq_hd_primary ON human_decisions (user_id, item_id)
       WHERE target_kind = 'category' AND decision = 'pinned' AND role = 'primary'""",
    "CREATE INDEX idx_human_decisions_item ON human_decisions (user_id, item_id)",
    """
    CREATE TABLE item_eval_state (
        item_id          BIGINT NOT NULL,
        user_id          BIGINT NOT NULL,
        run_id           BIGINT NOT NULL,
        evaluated_hash   TEXT,
        skipped          BOOLEAN NOT NULL DEFAULT false,
        doubtful_json    JSONB NOT NULL DEFAULT '[]'::jsonb,
        near_misses_json JSONB NOT NULL DEFAULT '[]'::jsonb,
        updated_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (item_id, run_id),
        FOREIGN KEY (item_id, user_id) REFERENCES items(id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (run_id, user_id) REFERENCES organization_runs(id, user_id) ON DELETE CASCADE
    )""",
    """
    CREATE TABLE item_categories (
        item_id     BIGINT NOT NULL,
        user_id     BIGINT NOT NULL,
        run_id      BIGINT NOT NULL,
        category_id BIGINT NOT NULL,
        role        TEXT NOT NULL CHECK (role IN ('primary','secondary','other')),
        confidence  DOUBLE PRECISION,
        source      TEXT NOT NULL DEFAULT 'classifier' CHECK (source IN ('human','agent','classifier','import')),
        replaced_source TEXT CHECK (replaced_source IN ('agent','classifier','import')),
        updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (item_id, category_id, run_id),
        FOREIGN KEY (item_id, user_id) REFERENCES items(id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (category_id, user_id, run_id) REFERENCES categories(id, user_id, run_id) ON DELETE CASCADE
    )""",
    "CREATE UNIQUE INDEX uq_kosha_ic_primary ON item_categories (item_id, run_id) WHERE role = 'primary'",
    "CREATE UNIQUE INDEX uq_kosha_ic_secondary ON item_categories (item_id, run_id) WHERE role = 'secondary'",
    "CREATE INDEX idx_kosha_ic_cat ON item_categories (run_id, category_id)",
    """
    CREATE TABLE item_facets (
        item_id        BIGINT NOT NULL,
        user_id        BIGINT NOT NULL,
        run_id         BIGINT NOT NULL,
        facet_id       BIGINT NOT NULL,
        facet_value_id BIGINT NOT NULL,
        confidence     DOUBLE PRECISION,
        source         TEXT NOT NULL DEFAULT 'classifier' CHECK (source IN ('human','agent','classifier','import')),
        replaced_source TEXT CHECK (replaced_source IN ('agent','classifier','import')),
        updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (item_id, facet_value_id, run_id),
        FOREIGN KEY (item_id, user_id) REFERENCES items(id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (facet_value_id, facet_id, user_id, run_id)
            REFERENCES facet_values(id, facet_id, user_id, run_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX idx_kosha_if_val ON item_facets (run_id, facet_value_id)",
    # Postgres 15+: only `run_id` is nulled when a run goes, the question keeps its owner.
    """
    CREATE TABLE intent_questions (
        id               BIGSERIAL PRIMARY KEY,
        user_id          BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        run_id           BIGINT,
        question         TEXT NOT NULL CHECK (btrim(question) <> ''),
        context_summary  TEXT NOT NULL DEFAULT '',
        kind             TEXT NOT NULL DEFAULT 'single' CHECK (kind IN ('single','multi','text')),
        options_json     JSONB NOT NULL DEFAULT '[]'::jsonb,
        sample_item_ids  BIGINT[] NOT NULL DEFAULT '{}',
        parked_set_name  TEXT,
        status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','skipped')),
        answer_text      TEXT,
        selected_options JSONB NOT NULL DEFAULT '[]'::jsonb,
        applied_rule     TEXT,
        created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        answered_at      TIMESTAMPTZ,
        FOREIGN KEY (run_id, user_id) REFERENCES organization_runs(id, user_id) ON DELETE SET NULL (run_id)
    )""",
    "CREATE INDEX ix_intent_questions_user_status ON intent_questions (user_id, status)",
    # Constella's opaque cache keys already cover provider, model, layout, question and text.
    """
    CREATE TABLE score_cache (
        user_id            BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        cache_key          TEXT NOT NULL,
        provider           TEXT NOT NULL,
        model              TEXT NOT NULL,
        layout             TEXT NOT NULL,
        value              DOUBLE PRECISION,
        selected           TEXT,
        confidence         DOUBLE PRECISION,
        probabilities_json JSONB,
        created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, cache_key)
    )""",
    """
    CREATE TABLE enrich_cache (
        user_id    BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        cache_key  TEXT NOT NULL,
        line       TEXT NOT NULL,
        model      TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, cache_key)
    )""",
)

# A stored search keeps working: each old tag term becomes the closest new one.
START = r'(?<![^\s(-])'  # a term begins at the start, or after a space, a bracket or a minus
TAG = r'("[^"]*"|[^\s()]+)'


def _category(prefix: str):
    """`#a/*` (only below a) has no equivalent and becomes a's whole subtree."""
    def replace(match: re.Match) -> str:
        path = match.group(1).strip('"').removesuffix('/*')
        return f'{prefix}"{path}"' if re.search(r'[\s(),]', path) else prefix + path  # as search.query quotes one
    return replace


REWRITES = (
    (START + r'(?:is:untagged|tags:0)(?![^\s)])', 'state:uncategorized'),
    (START + r'tagged-by:ai(?![^\s)])', 'origin:classifier'),
    (START + r'tagged-by:(human|import)(?![^\s)])', r'origin:\1'),
    (START + r'#=' + TAG, _category('=category:')),
    (START + r'(?:primary:|secondary:)?#' + TAG, _category('category:')),
    (r'(?<![^\s(])-?(?:tags|tag-status):[^\s()]+', ''),  # nothing to map these to
)


# What the owner wrote as text to find: a "phrase", a key:"quoted value", a /regex/. Not #"a tag".
LITERAL = re.compile(r'((?<![^\s(-])(?:[^\s()"#]*"[^"]*"|/(?:\\.|[^/\\])+/(?![^\s)])))')


def new_query(query: str) -> str:
    parts = LITERAL.split(query)  # every second one is a literal
    for at in range(0, len(parts), 2):
        for pattern, replacement in REWRITES:
            parts[at] = re.sub(pattern, replacement, parts[at])
        parts[at] = re.sub(r'\s+', ' ', parts[at])
    return ''.join(parts).strip()


def upgrade() -> None:
    for table in OLD_TABLES:
        op.drop_table(table)
    op.execute("DROP SEQUENCE IF EXISTS tags_id_seq")
    op.create_unique_constraint('uq_items_id_user', 'items', ['id', 'user_id'])
    op.add_column('items', sa.Column('agent_note', sa.Text(), nullable=True))
    op.add_column('items', sa.Column('evidence', postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False))
    for statement in TABLES:
        op.execute(statement)

    # Every account has an active run from its first moment (new ones get theirs in kosha.auth).
    op.execute("INSERT INTO organization_runs (user_id, name, status, strategy, promoted_at) "
               "SELECT id, 'main-initial', 'promoted', 'manual', now() FROM users")
    op.execute("INSERT INTO user_active_runs (user_id, active_run_id) SELECT user_id, id FROM organization_runs")
    # Old undo batches hold rows of the tables that just went.
    op.execute("UPDATE undo_batches SET undone_at = now() WHERE undone_at IS NULL")

    connection = op.get_bind()
    for table in ('saved_views', 'search_history'):
        for row_id, user_id, query in connection.execute(sa.text(f"SELECT id, user_id, query FROM {table}")).all():
            changed = new_query(query)
            if changed == query:
                continue
            values = {"id": row_id, "user": user_id, "query": changed}
            # Recent searches are unique per account: the rewritten one may already be there.
            if table == 'search_history' and (not changed or connection.scalar(sa.text(
                    "SELECT 1 FROM search_history WHERE user_id = :user AND query = :query"), values)):
                connection.execute(sa.text("DELETE FROM search_history WHERE id = :id"), values)
            else:
                connection.execute(sa.text(f"UPDATE {table} SET query = :query WHERE id = :id"), values)


def downgrade() -> None:
    raise NotImplementedError("The tag tables cannot be rebuilt; restore the database backup taken before 0006")
