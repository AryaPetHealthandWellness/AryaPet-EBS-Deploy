"""
Load a VeNom release workbook into the venom_* tables (see app/db/models/venom.py).

The workbook is only read, never written: a local file is opened as a zip archive in
read mode, and an s3:// workbook is downloaded to a temporary file first. Reloading is
safe: releases, subsets and terms are upserted by their VeNom ids, and the link tables
(subsets, breeds, labels, relationships) are replaced, all in one transaction.

On AWS, entrypoint.sh runs this on every container start with --skip-if-loaded and the
VENOM_WORKBOOK_URI from .ebextensions/environment.config, so a release is loaded once.

Usage:
  cd AryaPet-EBS-Deploy
  alembic upgrade head
  python -m app.services.venom_loader ~/Downloads/VeNom_release_h_Feb_2026.xlsx
  python -m app.services.venom_loader s3://bucket/reference/venom/VeNom_release_h_Feb_2026.xlsx
"""

import argparse
import asyncio
import re
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import boto3
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import build_database_url, get_settings
from app.db.models.venom import (
    VenomBreedSpecies,
    VenomRelationship,
    VenomRelease,
    VenomSubset,
    VenomTerm,
    VenomTermLabel,
    VenomTermSubset,
)

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

SHEETS = (
    "Terms",
    "TermSubset",
    "TermBreedSpecies",
    "TranslationsAndSynonyms",
    "Relationship",
    "Release history",
)
TERM_FLAGS = {
    "Large animal": "large_animal",
    "Small animal": "small_animal",
    "Farm": "farm",
    "Exotics": "exotics",
    "Equine": "equine",
    "Avian": "avian",
    "Lab diagnostic": "lab_diagnostic",
}
# Rows per INSERT. asyncpg allows 32,767 parameters per statement; terms have 11 columns.
BATCH = 2000


def read_workbook(path: Path) -> dict[str, list[dict[str, str]]]:
    """Each sheet as a list of {header: value} rows. Blank cells come back as ""."""
    with zipfile.ZipFile(path, "r") as book:
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            for item in ElementTree.fromstring(book.read("xl/sharedStrings.xml")):
                shared.append("".join(t.text or "" for t in item.iter(f"{_MAIN}t")))

        workbook_rels = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.get("Id"): rel.get("Target") for rel in workbook_rels.iter(f"{_PKG_REL}Relationship")}
        sheets = {}
        for sheet in ElementTree.fromstring(book.read("xl/workbook.xml")).iter(f"{_MAIN}sheet"):
            target = targets[sheet.get(f"{_REL}id")].lstrip("/")
            member = target if target.startswith("xl/") else f"xl/{target}"
            sheets[sheet.get("name")] = _read_sheet(book.read(member), shared)
    return sheets


def _read_sheet(xml: bytes, shared: list[str]) -> list[dict[str, str]]:
    rows = []
    for row in ElementTree.fromstring(xml).iter(f"{_MAIN}row"):
        cells = {}
        for cell in row.iter(f"{_MAIN}c"):
            column = re.match(r"[A-Z]+", cell.get("r")).group()
            kind = cell.get("t")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.iter(f"{_MAIN}t"))
            else:
                node = cell.find(f"{_MAIN}v")
                value = node.text or "" if node is not None else ""
                if kind == "s" and value:
                    value = shared[int(value)]
            cells[column] = value.strip()
        rows.append(cells)
    if not rows:
        return []
    header = rows[0]
    return [{name: cells.get(column, "") for column, name in header.items()} for cells in rows[1:]]


def to_rows(sheets: dict[str, list[dict[str, str]]]) -> dict[type, list[dict]]:
    """Turn the workbook's sheets into rows for each venom_* table."""
    missing = [name for name in SHEETS if name not in sheets]
    if missing:
        raise ValueError(f"Not a VeNom release workbook: missing sheet(s) {', '.join(missing)}")

    releases = [
        {"version": r["Release version"], "description": r["Release description"]}
        for r in sheets["Release history"]
        if r["Release version"]
    ]
    terms = [
        {
            "id": int(r["Data Dictionary Id"]),
            "name": r["Term name"],
            "active": r["Active"] == "1",
            "first_released_in": r["First released in version"],
            **{column: r.get(header) == "1" for header, column in TERM_FLAGS.items()},
        }
        for r in sheets["Terms"]
        if r["Data Dictionary Id"]
    ]
    subsets = {int(r["Subset Id"]): r["Subset"] for r in sheets["TermSubset"] if r["Subset Id"]}
    term_subsets = [
        {"term_id": int(r["Data Dictionary Id"]), "subset_id": int(r["Subset Id"])}
        for r in sheets["TermSubset"]
        if r["Data Dictionary Id"] and r["Subset Id"]
    ]
    breed_species = [
        {
            "species_term_id": int(r["Species Data Dictionary Id"]),
            "breed_term_id": int(r["Breed Data Dictionary Id"]) if r["Breed Data Dictionary Id"] else None,
        }
        for r in sheets["TermBreedSpecies"]
        if r["Species Data Dictionary Id"]
    ]
    labels = [
        {
            "term_id": int(r["Data Dictionary Id"]),
            "label": r["Term label"],
            "label_type": r["Term label type"],
            "culture": r["Term label culture"],
            "naming_convention": r["Term label naming convention"],
            "reference_naming_convention": r["Reference term label naming convention"],
        }
        for r in sheets["TranslationsAndSynonyms"]
        if r["Data Dictionary Id"] and r["Term label"]
    ]
    relationships = [
        {
            "from_term_id": int(r["From Data Dictionary Id"]),
            "relationship_type": r["Relationship type"],
            "to_term_id": int(r["To Data Dictionary Id"]),
            "to_term_name": r["To term name"],
        }
        for r in sheets["Relationship"]
        if r["From Data Dictionary Id"] and r["To Data Dictionary Id"]
    ]
    return {
        VenomRelease: releases,
        VenomSubset: [{"id": key, "name": name} for key, name in sorted(subsets.items())],
        VenomTerm: terms,
        VenomTermSubset: term_subsets,
        VenomBreedSpecies: breed_species,
        VenomTermLabel: labels,
        VenomRelationship: relationships,
    }


def fetch_workbook(source: str, workdir: Path) -> Path:
    """A local path as is, or an s3://bucket/key workbook downloaded into workdir."""
    if not source.startswith("s3://"):
        return Path(source).expanduser()
    bucket, _, key = source.removeprefix("s3://").partition("/")
    target = workdir / Path(key).name
    boto3.client("s3", region_name=get_settings().aws_region).download_file(bucket, key, str(target))
    return target


async def load(source: str, skip_if_loaded: bool = False) -> None:
    with tempfile.TemporaryDirectory() as workdir:
        rows = to_rows(read_workbook(fetch_workbook(source, Path(workdir))))

    engine = create_async_engine(build_database_url(get_settings()), echo=False)
    try:
        async with engine.begin() as conn:
            if skip_if_loaded:
                loaded = set((await conn.scalars(select(VenomRelease.version))).all())
                if {r["version"] for r in rows[VenomRelease]} <= loaded:
                    print(f"VeNom: every release in {source} is already loaded, skipping")
                    return
            # Link tables first, so the upserts below never trip a foreign key.
            for model in (VenomRelationship, VenomTermLabel, VenomBreedSpecies, VenomTermSubset):
                await conn.execute(delete(model))
            for model, keys in ((VenomRelease, ["version"]), (VenomSubset, ["id"]), (VenomTerm, ["id"])):
                for start in range(0, len(rows[model]), BATCH):
                    statement = insert(model).values(rows[model][start : start + BATCH])
                    updates = {c: statement.excluded[c] for c in rows[model][start] if c not in keys}
                    await conn.execute(statement.on_conflict_do_update(index_elements=keys, set_=updates))
            for model in (VenomTermSubset, VenomBreedSpecies, VenomTermLabel, VenomRelationship):
                for start in range(0, len(rows[model]), BATCH):
                    await conn.execute(insert(model), rows[model][start : start + BATCH])
    finally:
        await engine.dispose()

    counts = ", ".join(f"{model.__tablename__} {len(table_rows)}" for model, table_rows in rows.items())
    print(f"VeNom: loaded {source} ({counts})")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("workbook", help="VeNom release .xlsx path or s3:// URI (only read, never changed)")
    parser.add_argument(
        "--skip-if-loaded",
        action="store_true",
        help="do nothing when every release in the workbook is already in venom_releases",
    )
    args = parser.parse_args()
    asyncio.run(load(args.workbook, skip_if_loaded=args.skip_if_loaded))


if __name__ == "__main__":
    main()
