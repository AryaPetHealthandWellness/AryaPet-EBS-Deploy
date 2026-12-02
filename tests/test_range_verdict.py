"""Low / normal / high verdicts (app/services/range_verdict.py) and the published dog/cat
ranges behind POST /v1/reference-ranges/evaluate."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_db_user
from app.db.models.published_range import PublishedReferenceRange
from app.db.models.user import User
from app.db.session import get_db
from app.main import app
from app.services import published_ranges
from app.services.analyte_gazetteer import canonical_analyte
from app.services.range_verdict import judge, normalize_unit, parse_range, parse_value, unit_factor


@pytest.mark.parametrize(
    "text, expected",
    [
        ("12.0 - 18.0", (12.0, 18.0)),
        ("14.1–20.1 g/dL", (14.1, 20.1)),
        ("0--199", (0.0, 199.0)),
        ("1,000 - 2,500", (1000.0, 2500.0)),
        ("< 0.6", (None, 0.6)),
        ("> 5", (5.0, None)),
        ("Negative", None),
        ("", None),
    ],
)
def test_parse_range(text, expected):
    assert parse_range(text) == expected


def test_parse_value_takes_only_a_plain_number():
    assert parse_value("9.8") == 9.8
    assert parse_value(" 1,250 ") == 1250.0
    assert parse_value("<0.1") is None
    assert parse_value("Trace") is None


def test_judge_grades_how_far_out_a_value_is():
    # Dog creatinine, Cornell 0.6 - 1.4 mg/dL.
    assert judge(1.0, 0.6, 1.4).status == "normal"
    assert (judge(1.6, 0.6, 1.4).status, judge(1.6, 0.6, 1.4).severity) == ("high", "slightly")
    assert judge(1.8, 0.6, 1.4).severity == "markedly"
    # Dog haemoglobin, Cornell 14.1 - 20.1 g/dL.
    assert (judge(13.5, 14.1, 20.1).status, judge(13.5, 14.1, 20.1).severity) == ("low", "slightly")
    assert judge(9.0, 14.1, 20.1).severity == "markedly"
    # A zero lower bound ("0 - 8") is measured against the range's width.
    assert judge(9.0, 0, 8).severity == "slightly"
    assert judge(20.0, 0, 8).severity == "markedly"
    # One-sided ranges.
    assert judge(90, None, 80).status == "high"
    assert judge(50, None, 80).status == "normal"


def test_units_compare_across_spellings_and_convert():
    assert normalize_unit("× 10^3/µL") == normalize_unit("x10^9/L") == normalize_unit("10^3/uL")
    assert normalize_unit("g/dl") == normalize_unit("gm/dL")
    assert unit_factor("g/L", "g/dL") == 0.1
    assert unit_factor("mmol/L", "mEq/L", "Sodium") == 1.0
    assert unit_factor("mmol/L", "mEq/L", "Magnesium") == 2.0  # divalent
    assert unit_factor("mmol/L", "mEq/L", "Calcium") is None
    assert unit_factor("mg/dL", "U/L") is None


def test_the_shipped_csv_loads_and_every_parameter_is_known():
    rows = published_ranges.read_rows()
    assert {row["species"] for row in rows} == {"dog", "cat"}
    assert {row["source"] for row in rows} == {
        "Cornell AHDC", "Merck Veterinary Manual", "IDEXX", "Texas A&M GI Lab", "University of Guelph AHL",
        "AryaPet clinical convention",
    }
    # Every parameter in the CSV must be one the gazetteer can map report names onto.
    unknown = {row["parameter"] for row in rows if canonical_analyte(row["parameter"]) != row["parameter"]}
    assert unknown == set()
    ranks = [row["rank"] for row in rows]
    assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks)


@pytest.fixture
def client(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url, poolclass=StaticPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def db():
        async with sessions() as session:
            yield session

    user = User(
        id=uuid.uuid4(), cognito_username="vet@example.com", cognito_sub="sub", email="vet@example.com"
    )

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(PublishedReferenceRange.__table__.create)
        await published_ranges.seed(url)

    import asyncio

    asyncio.run(setup())
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_db_user] = lambda: user
    yield TestClient(app)
    app.dependency_overrides.clear()


def _evaluate(client, species, *results):
    payload = {"species": species, "results": list(results)}
    response = client.post("/v1/reference-ranges/evaluate", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_published_ranges_list_cornell_before_merck(client):
    rows = client.get("/v1/reference-ranges/published", params={"species": "Canine"}).json()
    haemoglobin = [row for row in rows if row["parameter"] == "Haemoglobin"]
    assert [(r["source"], r["low"], r["high"]) for r in haemoglobin] == [
        ("Cornell AHDC", 14.1, 20.1),
        ("Merck Veterinary Manual", 11.9, 18.9),
        ("IDEXX", 13.1, 20.5),
    ]


def test_a_printed_range_wins_over_the_published_one(client):
    [result] = _evaluate(
        client, "dog", {"name": "Hb", "value": "13.5", "unit": "g/dL", "reference_range": "12.0 - 18.0"}
    )
    assert (result["status"], result["range"]["basis"]) == ("normal", "report")


def test_without_a_printed_range_the_species_default_is_used(client):
    hb = {"name": "Hb", "value": "13.5", "unit": "g/dL"}
    dog, cat = (_evaluate(client, species, hb)[0] for species in ("dog", "cat"))
    assert (dog["status"], dog["severity"], dog["range"]["low"]) == ("low", "slightly", 14.1)
    assert dog["range"]["source"] == "Cornell AHDC"
    assert cat["status"] == "normal"  # 10.9 - 15.7 for cats


def test_a_result_in_another_unit_is_converted(client):
    [result] = _evaluate(client, "dog", {"name": "Haemoglobin", "value": "98", "unit": "g/L"})
    assert (result["status"], result["severity"]) == ("low", "markedly")
    assert (result["range"]["low"], result["range"]["high"], result["range"]["unit"]) == (141.0, 201.0, "g/L")


def test_merck_fills_what_cornell_lacks(client):
    # Cornell has no plasma fibrinogen for dogs; Merck has 150 - 300 mg/dL.
    [result] = _evaluate(client, "dog", {"name": "Fibrinogen", "value": "450", "unit": "mg/dL"})
    assert (result["status"], result["range"]["source"]) == ("high", "Merck Veterinary Manual")


def test_unknown_rather_than_a_guess(client):
    no_unit_two_kinds, wrong_unit, words, other_species = (
        _evaluate(client, "dog", {"name": "Neutrophils", "value": "70"})[0],
        _evaluate(client, "dog", {"name": "Glucose", "value": "90", "unit": "U/L"})[0],
        _evaluate(client, "dog", {"name": "Glucose", "value": "Yellow", "unit": "mg/dL"})[0],
        _evaluate(client, "horse", {"name": "Glucose", "value": "90", "unit": "mg/dL"})[0],
    )
    assert [r["status"] for r in (no_unit_two_kinds, wrong_unit, words, other_species)] == ["unknown"] * 4
    assert "several" in no_unit_two_kinds["reason"]
    assert "U/L" in wrong_unit["reason"]


def test_a_result_with_no_unit_takes_the_unit_its_value_fits(client):
    # Cat creatinine is published in mg/dL (0.8 - 2.1) and µmol/L (50 - 190): 2.6 is mg/dL.
    mg, umol = (_evaluate(client, "cat", {"name": "Creatinine", "value": v})[0] for v in ("2.6", "260"))
    assert (mg["status"], mg["unit_assumed"], mg["range"]["unit"]) == ("high", True, "mg/dL")
    assert (umol["status"], umol["range"]["unit"]) == ("high", "µmol/L")


def test_worded_results_are_classified():
    from app.services.range_verdict import classify_result

    assert [classify_result(t) for t in ("Negative", "NEG", "Not detected", "nil")] == ["negative"] * 4
    assert [classify_result(t) for t in ("Trace", "±")] == ["trace"] * 2
    assert [classify_result(t) for t in ("Positive", "2+", "+++", "Detected")] == ["positive"] * 4
    assert classify_result("Yellow") is None


def test_si_and_conventional_units_convert_per_analyte():
    assert unit_factor("mg/dL", "mmol/L", "Glucose") == pytest.approx(0.0555)
    assert unit_factor("mmol/L", "mg/dL", "Glucose") == pytest.approx(18.02, rel=1e-3)
    assert unit_factor("µg/dL", "nmol/L", "Thyroxine") == pytest.approx(12.87)
    assert unit_factor("umol/L", "mg/dL", "Creatinine") == pytest.approx(1 / 88.42)
    # Factors are per analyte: glucose's must not leak to another test.
    assert unit_factor("mg/dL", "mmol/L", "Sodium") is None


def test_infection_tests_and_urine_dipstick(client):
    heartworm, parvo, urine_glucose, trace_protein, cat_bilirubin = (
        _evaluate(client, "dog", {"name": "Heartworm Ag", "value": "Negative"})[0],
        _evaluate(client, "dog", {"name": "CPV Ag", "value": "Positive"})[0],
        # A urinalysis line "Glucose: Negative" is the urine test, not blood glucose.
        _evaluate(client, "dog", {"name": "Glucose", "value": "Negative"})[0],
        _evaluate(client, "dog", {"name": "Urine protein", "value": "Trace"})[0],
        _evaluate(client, "cat", {"name": "Urine bilirubin", "value": "1+"})[0],
    )
    assert (heartworm["parameter"], heartworm["status"]) == ("Heartworm Antigen", "normal")
    assert (parvo["parameter"], parvo["status"]) == ("Canine Parvovirus Antigen", "abnormal")
    assert (urine_glucose["parameter"], urine_glucose["status"]) == ("Urine Glucose", "normal")
    assert trace_protein["status"] == "normal"
    assert cat_bilirubin["status"] == "abnormal"


def test_a_printed_worded_range_wins(client):
    ehrlichia = {"name": "Ehrlichia", "value": "Positive", "reference_range": "Negative"}
    [result] = _evaluate(client, "dog", ehrlichia)
    assert (result["status"], result["range"]["basis"]) == ("abnormal", "report")


def test_new_panels_have_ranges(client):
    sdma, cpl, t4_si, t4_conventional, upc, bnp = (
        _evaluate(client, "dog", {"name": "SDMA", "value": "18", "unit": "µg/dL"})[0],
        _evaluate(client, "dog", {"name": "Spec cPL", "value": "450", "unit": "µg/L"})[0],
        _evaluate(client, "dog", {"name": "T4", "value": "10", "unit": "nmol/L"})[0],
        # 2.5 µg/dL = 32 nmol/L: normal against Guelph's 13 - 50 nmol/L too.
        _evaluate(client, "dog", {"name": "Total T4", "value": "2.5", "unit": "ug/dL"})[0],
        _evaluate(client, "cat", {"name": "UPC", "value": "0.6"})[0],
        _evaluate(client, "cat", {"name": "NT-proBNP", "value": "150", "unit": "pmol/L"})[0],
    )
    assert (sdma["status"], sdma["range"]["source"]) == ("high", "IDEXX")
    assert (cpl["status"], cpl["severity"]) == ("high", "markedly")
    assert cpl["range"]["source"] == "Texas A&M GI Lab"
    assert (t4_si["status"], t4_si["range"]["unit"]) == ("low", "nmol/L")
    assert t4_conventional["status"] == "normal"
    assert (upc["status"], upc["range"]["source"]) == ("high", "Merck Veterinary Manual")
    assert bnp["status"] == "high"


def test_glucose_in_mmol_uses_a_range_converted_from_mg_dl(client):
    # 5.0 mmol/L = 90 mg/dL: normal for a dog against Cornell's 68 - 104 mg/dL.
    [result] = _evaluate(client, "dog", {"name": "Glucose", "value": "5.0", "unit": "mmol/L"})
    assert (result["status"], result["range"]["source"], result["range"]["unit"]) == (
        "normal", "Cornell AHDC", "mmol/L"
    )
