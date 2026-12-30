"""weighted search over headings, Arabic text and original text

Revision ID: a51c2d7e9f30
Revises: f710cf066901
Create Date: 2026-12-30 23:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'a51c2d7e9f30'
down_revision: Union[str, Sequence[str], None] = 'f710cf066901'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

WEIGHTED = ("setweight(to_tsvector('simple', coalesce(search_head, '')), 'A') || "
            "setweight(to_tsvector('simple', coalesce(search_text, '')), 'B') || "
            "setweight(to_tsvector('simple', coalesce(search_body, '')), 'D')")


def _vector(expression: str) -> None:
    op.drop_index('ix_translations_search', table_name='translations')
    op.drop_column('translations', 'search_vector')
    op.add_column('translations', sa.Column('search_vector', postgresql.TSVECTOR(), sa.Computed(expression, persisted=True)))
    op.create_index('ix_translations_search', 'translations', ['search_vector'], postgresql_using='gin')


def upgrade() -> None:
    # search_text stays filled, so search works until `marsad reindex` fills the two new columns.
    op.add_column('translations', sa.Column('search_head', sa.Text(), server_default='', nullable=False))
    op.add_column('translations', sa.Column('search_body', sa.Text(), server_default='', nullable=False))
    _vector(WEIGHTED)


def downgrade() -> None:
    _vector("to_tsvector('simple', coalesce(search_text, ''))")
    op.drop_column('translations', 'search_body')
    op.drop_column('translations', 'search_head')
