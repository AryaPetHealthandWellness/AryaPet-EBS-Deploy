"""add venom_* tables (VeNom veterinary nomenclature codes, one per workbook sheet)

Revision ID: f3a9c1e8b742
Revises: e7b2c4d9a1f0
Create Date: 2026-12-02

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3a9c1e8b742"
down_revision: Union[str, None] = "e7b2c4d9a1f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _term_fk(column: str, **kwargs) -> sa.Column:
    return sa.Column(column, sa.Integer, sa.ForeignKey("venom_terms.id", ondelete="CASCADE"), **kwargs)


def upgrade() -> None:
    op.create_table(
        "venom_releases",
        sa.Column("version", sa.String(length=8), primary_key=True),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
    )

    op.create_table(
        "venom_terms",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column(
            "first_released_in",
            sa.String(length=8),
            sa.ForeignKey("venom_releases.version"),
            nullable=False,
        ),
        *(
            sa.Column(flag, sa.Boolean, nullable=False, server_default=sa.false())
            for flag in (
                "large_animal",
                "small_animal",
                "farm",
                "exotics",
                "equine",
                "avian",
                "lab_diagnostic",
            )
        ),
    )
    op.create_index("ix_venom_terms_active", "venom_terms", ["active"])

    op.create_table(
        "venom_subsets",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(length=120), nullable=False, unique=True),
    )

    op.create_table(
        "venom_term_subsets",
        _term_fk("term_id", primary_key=True),
        sa.Column(
            "subset_id",
            sa.Integer,
            sa.ForeignKey("venom_subsets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index("ix_venom_term_subsets_subset_id", "venom_term_subsets", ["subset_id"])

    op.create_table(
        "venom_breed_species",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        _term_fk("species_term_id", nullable=False),
        _term_fk("breed_term_id", nullable=True, unique=True),
        sa.UniqueConstraint("species_term_id", "breed_term_id", name="uq_venom_species_breed"),
    )
    op.create_index("ix_venom_breed_species_species_term_id", "venom_breed_species", ["species_term_id"])

    op.create_table(
        "venom_term_labels",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        _term_fk("term_id", nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("label_type", sa.String(length=20), nullable=False),
        sa.Column("culture", sa.String(length=10), nullable=False),
        sa.Column("naming_convention", sa.String(length=60), nullable=False, server_default=""),
        sa.Column("reference_naming_convention", sa.String(length=60), nullable=False, server_default=""),
        sa.UniqueConstraint("term_id", "label", "label_type", "culture", name="uq_venom_term_label"),
    )
    op.create_index("ix_venom_term_labels_term_id", "venom_term_labels", ["term_id"])

    op.create_table(
        "venom_relationships",
        _term_fk("from_term_id", primary_key=True),
        sa.Column("relationship_type", sa.String(length=60), primary_key=True),
        # No foreign key: many targets are grouping concepts the Terms sheet doesn't list.
        sa.Column("to_term_id", sa.Integer, primary_key=True),
        sa.Column("to_term_name", sa.String(length=255), nullable=False),
    )
    op.create_index("ix_venom_relationships_to_term_id", "venom_relationships", ["to_term_id"])


def downgrade() -> None:
    op.drop_index("ix_venom_relationships_to_term_id", table_name="venom_relationships")
    op.drop_table("venom_relationships")
    op.drop_index("ix_venom_term_labels_term_id", table_name="venom_term_labels")
    op.drop_table("venom_term_labels")
    op.drop_index("ix_venom_breed_species_species_term_id", table_name="venom_breed_species")
    op.drop_table("venom_breed_species")
    op.drop_index("ix_venom_term_subsets_subset_id", table_name="venom_term_subsets")
    op.drop_table("venom_term_subsets")
    op.drop_table("venom_subsets")
    op.drop_index("ix_venom_terms_active", table_name="venom_terms")
    op.drop_table("venom_terms")
    op.drop_table("venom_releases")
