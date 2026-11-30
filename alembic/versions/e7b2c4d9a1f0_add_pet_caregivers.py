"""add pet_caregivers (people invited to help care for a pet)

Revision ID: e7b2c4d9a1f0
Revises: d1f0a7c3e925
Create Date: 2026-11-30

"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7b2c4d9a1f0"
down_revision: Union[str, None] = "d1f0a7c3e925"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pet_caregivers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "pet_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("pets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "invited_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("access", sa.String(length=20), nullable=False, server_default="view"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column(
            "caregiver_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("pet_id", "email", name="uq_pet_caregiver_email"),
    )
    op.create_index("ix_pet_caregivers_pet_id", "pet_caregivers", ["pet_id"])
    op.create_index("ix_pet_caregivers_email", "pet_caregivers", ["email"])
    op.create_index("ix_pet_caregivers_caregiver_id", "pet_caregivers", ["caregiver_id"])


def downgrade() -> None:
    op.drop_index("ix_pet_caregivers_caregiver_id", table_name="pet_caregivers")
    op.drop_index("ix_pet_caregivers_email", table_name="pet_caregivers")
    op.drop_index("ix_pet_caregivers_pet_id", table_name="pet_caregivers")
    op.drop_table("pet_caregivers")
