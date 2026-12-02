"""add published_reference_ranges (dog/cat normal ranges from published veterinary sources)

Revision ID: a6d2e4f81c35
Revises: f3a9c1e8b742
Create Date: 2026-12-02

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a6d2e4f81c35"
down_revision: Union[str, None] = "f3a9c1e8b742"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "published_reference_ranges",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("parameter", sa.String(length=120), nullable=False),
        sa.Column("parameter_as_printed", sa.String(length=120), nullable=False),
        sa.Column("panel", sa.String(length=40), nullable=False),
        sa.Column("species", sa.String(length=60), nullable=False),
        sa.Column("low", sa.Float, nullable=True),
        sa.Column("high", sa.Float, nullable=True),
        sa.Column("range_as_printed", sa.String(length=200), nullable=False),
        sa.Column("unit", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("expected", sa.String(length=60), nullable=False, server_default=""),
        sa.Column("method", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("sample", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("source", sa.String(length=120), nullable=False),
        sa.Column("source_table", sa.String(length=200), nullable=False),
        sa.Column("source_url", sa.String(length=300), nullable=False),
        sa.UniqueConstraint(
            "source", "source_table", "parameter_as_printed", "species", "unit", name="uq_published_range"
        ),
    )
    op.create_index("ix_published_reference_ranges_parameter", "published_reference_ranges", ["parameter"])
    op.create_index("ix_published_reference_ranges_species", "published_reference_ranges", ["species"])


def downgrade() -> None:
    op.drop_index("ix_published_reference_ranges_species", table_name="published_reference_ranges")
    op.drop_index("ix_published_reference_ranges_parameter", table_name="published_reference_ranges")
    op.drop_table("published_reference_ranges")
