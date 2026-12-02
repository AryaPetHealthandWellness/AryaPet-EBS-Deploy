from sqlalchemy import Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PublishedReferenceRange(Base):
    """A dog or cat normal range from a published reference (Cornell AHDC, Merck Veterinary
    Manual, IDEXX, Texas A&M GI Lab, University of Guelph AHL), or for a positive/negative
    test, the result a healthy animal gives.

    Filled from app/data/published_reference_ranges.csv on every container start (see
    app/services/published_ranges.py), so edit the CSV, not the table. These are the
    fallback when a report prints no range of its own; a lab's printed range always wins.
    Unlike species_reference_ranges (learned from users' reports), nothing writes here
    at runtime.
    """

    __tablename__ = "published_reference_ranges"
    __table_args__ = (
        UniqueConstraint(
            "source", "source_table", "parameter_as_printed", "species", "unit", name="uq_published_range"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Lower wins when several rows fit: the CSV lists Cornell first, then Merck.
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    # The analyte gazetteer's canonical name ("Haemoglobin"), the same key
    # species_reference_ranges uses.
    parameter: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    parameter_as_printed: Mapped[str] = mapped_column(String(120), nullable=False)
    panel: Mapped[str] = mapped_column(String(40), nullable=False)
    species: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    # Empty for a one-sided range such as "< 80".
    low: Mapped[float | None] = mapped_column(Float, nullable=True)
    high: Mapped[float | None] = mapped_column(Float, nullable=True)
    range_as_printed: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    # For a positive/negative test: the healthy result(s), "|"-separated ("negative",
    # "negative|trace"). Empty for a numeric range.
    expected: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    method: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    sample: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    source_table: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str] = mapped_column(String(300), nullable=False)
