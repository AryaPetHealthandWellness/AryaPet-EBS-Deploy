"""Fills published_reference_ranges from app/data/published_reference_ranges.csv.

The CSV is built by reference-ranges/build_csv.py (outside this repo) from Cornell AHDC,
the Merck Veterinary Manual, IDEXX, the Texas A&M GI Lab and the University of Guelph AHL.
Rows keep their CSV order as `rank`, which decides between sources for the same test and
unit: Cornell first, then Merck, then the others.

entrypoint.sh runs this on every container start. The table is replaced in one
transaction, so it always matches the CSV that shipped with the code.

Usage:
  python -m app.services.published_ranges
"""

import asyncio
import csv
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import build_database_url, get_settings
from app.db.models.published_range import PublishedReferenceRange

CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "published_reference_ranges.csv"


def _number(text: str) -> float | None:
    return float(text) if text.strip() else None


def read_rows(path: Path = CSV_PATH) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            {
                "rank": rank,
                "parameter": row["parameter"],
                "parameter_as_printed": row["parameter_as_printed"],
                "panel": row["panel"],
                "species": row["species"],
                "low": _number(row["low"]),
                "high": _number(row["high"]),
                "range_as_printed": row["range_as_printed"],
                "unit": row["unit"],
                "expected": row["expected"],
                "method": row["method"],
                "sample": row["sample"],
                "notes": row["notes"],
                "source": row["source"],
                "source_table": row["source_table"],
                "source_url": row["source_url"],
            }
            for rank, row in enumerate(csv.DictReader(f), start=1)
        ]


async def seed(database_url: str | None = None, path: Path = CSV_PATH) -> int:
    rows = read_rows(path)
    engine = create_async_engine(database_url or build_database_url(get_settings()), echo=False)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(PublishedReferenceRange))
            await conn.execute(insert(PublishedReferenceRange), rows)
    finally:
        await engine.dispose()
    return len(rows)


def main() -> None:
    count = asyncio.run(seed())
    print(f"Published reference ranges: loaded {count} rows from {CSV_PATH.name}")


if __name__ == "__main__":
    main()
