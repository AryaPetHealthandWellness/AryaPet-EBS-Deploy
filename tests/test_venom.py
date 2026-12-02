"""The venom_* tables and the workbook reader in app/services/venom_loader.py, using a tiny
made-up workbook (the real VeNom release is licensed and isn't kept in the repo)."""

import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.base import Base
from app.db.models import VenomRelationship, VenomRelease, VenomTerm, VenomTermLabel
from app.services import venom_loader as load_venom

SHEETS = {
    "Terms": [
        ["Data Dictionary Id", "Term name", "Active", "First released in version", "Large animal",
         "Small animal", "Farm", "Exotics", "Equine", "Avian", "Lab diagnostic"],
        ["2004", "Chronic kidney disease", "1", "a", "0", "1", "0", "1", "0", "0", "0"],
        ["15461", "Dog (Canine - Domestic)", "1", "a", "0", "1", "0", "0", "0", "0", "0"],
        ["15500", "Labrador Retriever", "0", "b", "0", "1", "0", "0", "0", "0", "0"],
    ],
    "TermSubset": [
        ["Data Dictionary Id", "Term name", "Subset Id", "Subset"],
        ["2004", "Chronic kidney disease", "14", "Diagnosis"],
        ["15461", "Dog (Canine - Domestic)", "2", "Species"],
        ["15500", "Labrador Retriever", "1", "Canine breed"],
    ],
    "TermBreedSpecies": [
        ["Species Data Dictionary Id", "Species term name", "Breed Data Dictionary Id", "Breed term name"],
        ["15461", "Dog (Canine - Domestic)"],
        ["15461", "Dog (Canine - Domestic)", "15500", "Labrador Retriever"],
    ],
    "TranslationsAndSynonyms": [
        ["Data Dictionary Id", "Reference term label", "Reference term label naming convention", "Term label",
         "Term label type", "Term label culture", "Term label naming convention"],
        ["2004", "Chronic kidney disease", "VeNom legacy", "Maladie rénale chronique", "name", "fr-FR",
         "VeNom legacy"],
    ],
    "Relationship": [
        ["From Data Dictionary Id", "From term name", "Relationship type", "To Data Dictionary Id",
         "To term name"],
        ["2004", "Chronic kidney disease", "is in container", "95", "Diagnosis"],
        ["15500", "Labrador Retriever", "is breed of", "15461", "Dog (Canine - Domestic)"],
    ],
    "Release history": [
        ["Release version", "Release description"],
        ["a", "First release"],
        ["b", "Second release"],
    ],
}


def _column(index: int) -> str:
    return "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[index]


def write_workbook(path: Path) -> None:
    """A minimal .xlsx: strings inline, so no sharedStrings part."""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w") as book:
        sheet_tags, rel_tags = [], []
        for number, (name, rows) in enumerate(SHEETS.items(), start=1):
            sheet_tags.append(f'<sheet name="{escape(name)}" sheetId="{number}" r:id="rId{number}"/>')
            target = f"worksheets/sheet{number}.xml"
            rel_tags.append(f'<Relationship Id="rId{number}" Type="{rel}/worksheet" Target="{target}"/>')
            xml_rows = "".join(
                f'<row r="{r}">'
                + "".join(
                    f'<c r="{_column(c)}{r}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
                    for c, value in enumerate(values)
                )
                + "</row>"
                for r, values in enumerate(rows, start=1)
            )
            book.writestr(
                f"xl/worksheets/sheet{number}.xml",
                f'<worksheet xmlns="{main}"><sheetData>{xml_rows}</sheetData></worksheet>',
            )
        book.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>{"".join(sheet_tags)}</sheets></workbook>',
        )
        book.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(rel_tags)
            + "</Relationships>",
        )


def test_to_rows_maps_each_sheet_to_its_table(tmp_path: Path):
    path = tmp_path / "venom.xlsx"
    write_workbook(path)
    before = path.read_bytes()

    rows = load_venom.to_rows(load_venom.read_workbook(path))

    assert path.read_bytes() == before  # the workbook is only read
    ckd, dog, labrador = rows[VenomTerm]
    assert ckd == {
        "id": 2004,
        "name": "Chronic kidney disease",
        "active": True,
        "first_released_in": "a",
        "large_animal": False,
        "small_animal": True,
        "farm": False,
        "exotics": True,
        "equine": False,
        "avian": False,
        "lab_diagnostic": False,
    }
    assert labrador["active"] is False
    assert [r["breed_term_id"] for r in rows[load_venom.VenomBreedSpecies]] == [None, 15500]
    assert rows[VenomTermLabel][0]["culture"] == "fr-FR"
    # 95 "Diagnosis" isn't on the Terms sheet; the relationship keeps it anyway.
    assert rows[VenomRelationship][0] == {
        "from_term_id": 2004,
        "relationship_type": "is in container",
        "to_term_id": 95,
        "to_term_name": "Diagnosis",
    }
    assert {r["name"] for r in rows[load_venom.VenomSubset]} == {"Diagnosis", "Species", "Canine breed"}


def test_to_rows_rejects_a_workbook_without_venom_sheets():
    with pytest.raises(ValueError, match="missing sheet"):
        load_venom.to_rows({"Terms": []})


@pytest.mark.asyncio
async def test_venom_tables_create():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        tables = await conn.run_sync(lambda sync: inspect(sync).get_table_names())
    await engine.dispose()
    assert {
        "venom_releases",
        "venom_terms",
        "venom_subsets",
        "venom_term_subsets",
        "venom_breed_species",
        "venom_term_labels",
        "venom_relationships",
    } <= set(tables)


def test_fetch_workbook_downloads_from_s3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "source.xlsx"
    write_workbook(source)
    calls = []

    class FakeS3:
        def download_file(self, bucket, key, filename):
            calls.append((bucket, key))
            Path(filename).write_bytes(source.read_bytes())

    monkeypatch.setattr(load_venom.boto3, "client", lambda *args, **kwargs: FakeS3())
    workdir = tmp_path / "work"
    workdir.mkdir()

    path = load_venom.fetch_workbook("s3://my-bucket/reference/venom/release.xlsx", workdir)

    assert calls == [("my-bucket", "reference/venom/release.xlsx")]
    assert path == workdir / "release.xlsx"
    assert len(load_venom.to_rows(load_venom.read_workbook(path))[VenomTerm]) == 3


@pytest.mark.asyncio
async def test_load_skips_a_release_already_in_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    path = tmp_path / "venom.xlsx"
    write_workbook(path)
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(VenomRelease.__table__.insert(), [{"version": "a"}, {"version": "b"}])
    monkeypatch.setattr(load_venom, "build_database_url", lambda settings: url)

    await load_venom.load(str(path), skip_if_loaded=True)

    async with engine.connect() as conn:
        assert (await conn.scalar(select(func.count()).select_from(VenomTerm))) == 0
    await engine.dispose()
    assert "already loaded, skipping" in capsys.readouterr().out
