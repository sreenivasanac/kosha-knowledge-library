"""Design Plan v15.2: run control plane, append-only owner_feedback, map_coords, run-scoped result_sets.

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE organization_runs
            ADD COLUMN control_state TEXT NOT NULL DEFAULT 'running'
                CHECK (control_state IN ('running','pause_requested','pausing','paused','stop_requested','stopped','awaiting_gate')),
            ADD COLUMN active_gate TEXT,
            ADD COLUMN gated BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN last_agent_seen_at TIMESTAMPTZ,
            ADD COLUMN approved_digests JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN phase_summary JSONB NOT NULL DEFAULT '[]'::jsonb
    """)
    op.execute("""
        ALTER TABLE intent_questions
            ADD COLUMN targets JSONB NOT NULL DEFAULT '["ade_steer"]'::jsonb
    """)
    op.execute("""
        ALTER TABLE result_sets
            ADD COLUMN run_id BIGINT
    """)
    op.execute("CREATE INDEX ix_result_sets_run_id ON result_sets (run_id)")
    op.execute("""
        CREATE TABLE owner_feedback (
            id              BIGSERIAL PRIMARY KEY,
            user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id          BIGINT NOT NULL,
            revision        INTEGER NOT NULL DEFAULT 1,
            body            TEXT NOT NULL,
            targets         JSONB NOT NULL DEFAULT '["ade_steer"]'::jsonb,
            context_ref     JSONB,
            status          TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','acknowledged')),
            receipts        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            acknowledged_at TIMESTAMPTZ,
            FOREIGN KEY (run_id, user_id) REFERENCES organization_runs(id, user_id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX ix_owner_feedback_run_status ON owner_feedback (run_id, status, id)")
    op.execute("""
        CREATE TABLE map_coords (
            map_id        TEXT PRIMARY KEY,
            user_id       BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id        BIGINT,
            embedding_rev TEXT NOT NULL,
            params        JSONB NOT NULL DEFAULT '{}'::jsonb,
            coords        JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX ix_map_coords_user_rev ON map_coords (user_id, embedding_rev)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS map_coords")
    op.execute("DROP TABLE IF EXISTS owner_feedback")
    op.execute("DROP INDEX IF EXISTS ix_result_sets_run_id")
    op.execute("ALTER TABLE result_sets DROP COLUMN IF EXISTS run_id")
    op.execute("ALTER TABLE intent_questions DROP COLUMN IF EXISTS targets")
    op.execute("""
        ALTER TABLE organization_runs
            DROP COLUMN IF EXISTS phase_summary,
            DROP COLUMN IF EXISTS approved_digests,
            DROP COLUMN IF EXISTS last_agent_seen_at,
            DROP COLUMN IF EXISTS gated,
            DROP COLUMN IF EXISTS active_gate,
            DROP COLUMN IF EXISTS control_state
    """)
