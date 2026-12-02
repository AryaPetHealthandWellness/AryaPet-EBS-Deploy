"""VeNom (Veterinary Nomenclature) codes, one table per sheet of the release workbook.

The tables mirror the VeNom Coding Group's release spreadsheet (release h, Feb 2026) and
are filled by scripts/load_venom.py, which only reads the workbook. Ids are VeNom's own
"Data Dictionary Id" values, so they stay stable across releases. A term name repeated
on another sheet is stored once, on venom_terms.

Sheet                     -> table
Release history           -> venom_releases
Terms                     -> venom_terms
TermSubset                -> venom_subsets + venom_term_subsets
TermBreedSpecies          -> venom_breed_species
TranslationsAndSynonyms   -> venom_term_labels
Relationship              -> venom_relationships
"""

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VenomRelease(Base):
    """A VeNom release: version letter ("a" ... "h") and what it added."""

    __tablename__ = "venom_releases"

    version: Mapped[str] = mapped_column(String(8), primary_key=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class VenomTerm(Base):
    """One coded term: a diagnosis, procedure, presenting complaint, species, breed, etc.
    Which kind it is lives in venom_term_subsets. Inactive terms are kept because old
    records may still carry their codes."""

    __tablename__ = "venom_terms"

    # VeNom's "Data Dictionary Id".
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    first_released_in: Mapped[str] = mapped_column(
        String(8), ForeignKey("venom_releases.version"), nullable=False
    )
    # The workbook's animal-group flags: which areas of practice the term is meant for.
    large_animal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    small_animal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    farm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    exotics: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    equine: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    avian: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lab_diagnostic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class VenomSubset(Base):
    """A group of terms, such as "Diagnosis", "Procedure" or "Canine breed"."""

    __tablename__ = "venom_subsets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)


class VenomTermSubset(Base):
    """Which subset(s) a term belongs to. A few terms sit in more than one."""

    __tablename__ = "venom_term_subsets"

    term_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("venom_terms.id", ondelete="CASCADE"), primary_key=True
    )
    subset_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("venom_subsets.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class VenomBreedSpecies(Base):
    """Species and their breeds. breed_term_id is empty on the rows that list a species
    with no breeds. Each breed belongs to exactly one species."""

    __tablename__ = "venom_breed_species"
    __table_args__ = (UniqueConstraint("species_term_id", "breed_term_id", name="uq_venom_species_breed"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    species_term_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("venom_terms.id", ondelete="CASCADE"), index=True, nullable=False
    )
    breed_term_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("venom_terms.id", ondelete="CASCADE"), unique=True, nullable=True
    )


class VenomTermLabel(Base):
    """Another name for a term: a translation (fr-FR, es-ES, pt-BR, pt-PT) or an
    English synonym."""

    __tablename__ = "venom_term_labels"
    __table_args__ = (
        UniqueConstraint("term_id", "label", "label_type", "culture", name="uq_venom_term_label"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    term_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("venom_terms.id", ondelete="CASCADE"), index=True, nullable=False
    )
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    # "name" (a translation) or "synonym".
    label_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # Locale such as "fr-FR" or "en-GB".
    culture: Mapped[str] = mapped_column(String(10), nullable=False)
    # "VeNom legacy" or "Common usage".
    naming_convention: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    # The convention of the term's own name, as the sheet records it.
    reference_naming_convention: Mapped[str] = mapped_column(String(60), nullable=False, default="")


class VenomRelationship(Base):
    """A link between terms, e.g. "is a", "is in container", "is breed of".

    to_term_id has no foreign key: about 2,400 targets are grouping concepts such as
    95 "Diagnosis" or 41 "Nervous system finding" that the Terms sheet does not list,
    so the target's name is kept here too."""

    __tablename__ = "venom_relationships"

    from_term_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("venom_terms.id", ondelete="CASCADE"), primary_key=True
    )
    relationship_type: Mapped[str] = mapped_column(String(60), primary_key=True)
    to_term_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    to_term_name: Mapped[str] = mapped_column(String(255), nullable=False)
