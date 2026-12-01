"""media summaries, English translations, link previews

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('item_media', sa.Column('extract_summary', sa.Text(), nullable=True))
    op.add_column('items', sa.Column('body_en', sa.Text(), nullable=True))
    op.add_column('items', sa.Column('translation_source', sa.Text(), nullable=True))
    op.add_column('item_links', sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('item_links', 'fetched_at')
    op.drop_column('items', 'translation_source')
    op.drop_column('items', 'body_en')
    op.drop_column('item_media', 'extract_summary')
