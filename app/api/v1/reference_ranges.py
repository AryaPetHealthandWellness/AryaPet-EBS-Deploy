"""Normal ranges per species, learned from the ranges labs print on reports.

The app sends the ranges a report printed (never ones a user typed) when a record is
saved, and reads them back to fill a report that prints none. The first range for a
species and parameter is kept and never overwritten, so the table only ever holds
what a lab actually printed.
"""

import re
from collections import defaultdict

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentDbUser
from app.db.models.published_range import PublishedReferenceRange
from app.db.models.reference_range import SpeciesReferenceRange
from app.db.session import get_db
from app.schemas.reference_range import (
    EvaluateRequest,
    Evaluation,
    PublishedRangeRead,
    RangeUsed,
    ReferenceRangeMatch,
    ReferenceRangeRead,
    ReferenceRangeSubmit,
    ResultIn,
)
from app.services.analyte_gazetteer import canonical_analyte
from app.services.range_verdict import (
    classify_result,
    judge,
    judge_result,
    normalize_unit,
    parse_range,
    parse_value,
    unit_factor,
)

router = APIRouter(prefix="/reference-ranges", tags=["reference-ranges"])

_SPECIES_ALIASES = {
    "canine": "dog", "dogs": "dog", "puppy": "dog",
    "feline": "cat", "cats": "cat", "kitten": "cat",
}
# A range must carry a number: "3.2-4.3", "< 0.6", "0--199".
_HAS_NUMBER_RE = re.compile(r"\d")


def normalize_species(species: str) -> str:
    key = " ".join(species.lower().split())
    return _SPECIES_ALIASES.get(key, key)


def parameter_key(name: str) -> str:
    canonical = canonical_analyte(name)
    if canonical:
        return canonical
    cleaned = "".join(c if (c.isalnum() or c == "/") else " " for c in name.lower())
    return " ".join(cleaned.split())


@router.get("", response_model=list[ReferenceRangeRead])
async def list_reference_ranges(
    current_user: CurrentDbUser,
    species: str = Query(min_length=1, max_length=60),
    db: AsyncSession = Depends(get_db),
) -> list[SpeciesReferenceRange]:
    result = await db.execute(
        select(SpeciesReferenceRange)
        .where(SpeciesReferenceRange.species == normalize_species(species))
        .order_by(SpeciesReferenceRange.parameter_name)
    )
    return list(result.scalars().all())


@router.post("/match", response_model=dict[str, ReferenceRangeRead])
async def match_reference_ranges(
    payload: ReferenceRangeMatch,
    current_user: CurrentDbUser,
    db: AsyncSession = Depends(get_db),
) -> dict[str, SpeciesReferenceRange]:
    """The saved range for each of `names` as the report printed them ("ALB" finds the
    range saved as "Albumin"). Names with no saved range are left out."""
    saved = {
        row.parameter_key: row
        for row in (
            await db.execute(
                select(SpeciesReferenceRange).where(
                    SpeciesReferenceRange.species == normalize_species(payload.species)
                )
            )
        ).scalars()
    }
    return {name: saved[parameter_key(name)] for name in payload.names if parameter_key(name) in saved}


@router.post("", response_model=list[ReferenceRangeRead])
async def submit_reference_ranges(
    payload: ReferenceRangeSubmit,
    current_user: CurrentDbUser,
    db: AsyncSession = Depends(get_db),
) -> list[SpeciesReferenceRange]:
    """Saves the ranges this species doesn't have yet; returns the species' ranges."""
    species = normalize_species(payload.species)
    existing = {
        row.parameter_key
        for row in (
            await db.execute(select(SpeciesReferenceRange).where(SpeciesReferenceRange.species == species))
        ).scalars()
    }
    for parameter in payload.parameters:
        key = parameter_key(parameter.name)
        reference = parameter.reference_range.strip()
        if not key or key in existing or not _HAS_NUMBER_RE.search(reference):
            continue
        existing.add(key)
        db.add(
            SpeciesReferenceRange(
                species=species,
                parameter_key=key,
                parameter_name=parameter.name.strip(),
                reference_range=reference,
                unit=parameter.unit.strip(),
                source=payload.source,
                contributed_by=current_user.id,
            )
        )
    try:
        await db.commit()
    except IntegrityError:
        # Another report saved some of these first - theirs stands.
        await db.rollback()
    return await list_reference_ranges(current_user, species, db)


@router.get("/published", response_model=list[PublishedRangeRead])
async def list_published_ranges(
    current_user: CurrentDbUser,
    species: str = Query(min_length=1, max_length=60),
    db: AsyncSession = Depends(get_db),
) -> list[PublishedReferenceRange]:
    """The species' normal ranges from published references (Cornell AHDC, Merck Veterinary
    Manual), best source first for each parameter. Dogs and cats only, for now."""
    result = await db.execute(
        select(PublishedReferenceRange)
        .where(PublishedReferenceRange.species == normalize_species(species))
        .order_by(PublishedReferenceRange.parameter, PublishedReferenceRange.rank)
    )
    return list(result.scalars().all())


@router.post("/evaluate", response_model=list[Evaluation])
async def evaluate_results(
    payload: EvaluateRequest,
    current_user: CurrentDbUser,
    db: AsyncSession = Depends(get_db),
) -> list[Evaluation]:
    """Low / normal / high for each numeric result, normal / abnormal for a worded one
    ("Negative", "2+"). Uses the range the report printed when there is one, else the best
    published range for the species in a unit the result can be compared in. Answers
    "unknown" with a reason rather than guess."""
    published: dict[str, list[PublishedReferenceRange]] = defaultdict(list)
    rows = await db.execute(
        select(PublishedReferenceRange)
        .where(PublishedReferenceRange.species == normalize_species(payload.species))
        .order_by(PublishedReferenceRange.rank)
    )
    for row in rows.scalars():
        published[row.parameter].append(row)
    return [evaluate_result(result, published) for result in payload.results]


def evaluate_result(result: ResultIn, published: dict[str, list[PublishedReferenceRange]]) -> Evaluation:
    parameter = parameter_key(result.name)
    base = {"name": result.name, "parameter": parameter, "value": result.value}
    value = parse_value(result.value)
    if value is None:
        return _evaluate_worded(result, base, published)

    printed = parse_range(result.reference_range)
    if printed:
        low, high = printed
        verdict = judge(value, low, high)
        return Evaluation(
            **base,
            status=verdict.status,
            severity=verdict.severity,
            range=RangeUsed(low=low, high=high, unit=result.unit, basis="report"),
        )

    candidates = [row for row in published.get(parameter, []) if not row.expected]
    if not candidates:
        return Evaluation(
            **base, status="unknown", reason="No range on the report and no published range for this species."
        )

    if result.unit.strip():
        for row in candidates:
            factor = unit_factor(result.unit, row.unit, parameter)
            if factor is None:
                continue
            verdict = judge(value * factor, row.low, row.high)
            return Evaluation(
                **base,
                status=verdict.status,
                severity=verdict.severity,
                # Shown in the result's own unit, so it reads next to the value.
                range=RangeUsed(
                    low=_in_unit(row.low, factor),
                    high=_in_unit(row.high, factor),
                    unit=result.unit,
                    basis="published",
                    source=row.source,
                    source_url=row.source_url,
                ),
            )
        units = ", ".join(sorted({row.unit for row in candidates}))
        return Evaluation(
            **base, status="unknown", reason=f"Published ranges are in {units}, not {result.unit.strip()}."
        )

    # No unit on the result. Ranges in different units sit orders of magnitude apart
    # (creatinine 0.6 - 1.4 mg/dL vs 50 - 190 µmol/L), so keep only the units whose range
    # the value could plausibly belong to, and go ahead only if that leaves one.
    # Neutrophils at 70 fit both % and an absolute count, so they stay unknown.
    plausible = [row for row in candidates if _plausible(value, row)]
    if len({normalize_unit(row.unit) for row in plausible}) != 1:
        return Evaluation(
            **base, status="unknown", reason="The result has no unit and this test is reported in several."
        )
    row = plausible[0]
    verdict = judge(value, row.low, row.high)
    return Evaluation(
        **base,
        status=verdict.status,
        severity=verdict.severity,
        range=RangeUsed(
            low=row.low, high=row.high, unit=row.unit, basis="published", source=row.source,
            source_url=row.source_url,
        ),
        unit_assumed=True,
    )


def _evaluate_worded(
    result: ResultIn, base: dict, published: dict[str, list[PublishedReferenceRange]]
) -> Evaluation:
    """A result given in words: "Negative", "Trace", "2+", "Positive"."""
    found = classify_result(result.value)
    if found is None:
        return Evaluation(
            **base, status="unknown", reason="The value isn't a number or a result like Negative."
        )

    printed = classify_result(result.reference_range)
    if printed:
        expected = {printed} | ({"negative"} if printed == "trace" else set())
        return Evaluation(
            **base,
            status=judge_result(found, expected).status,
            range=RangeUsed(unit="", expected=sorted(expected), basis="report"),
        )

    # "Glucose: Negative" in a urinalysis section is the urine test, not blood glucose.
    rows = [row for row in published.get(base["parameter"], []) if row.expected]
    if not rows:
        rows = [row for row in published.get(f"Urine {base['parameter']}", []) if row.expected]
    if not rows:
        return Evaluation(**base, status="unknown", reason="No expected result is known for this test.")
    row = rows[0]
    expected = set(row.expected.split("|"))
    return Evaluation(
        **{**base, "parameter": row.parameter},
        status=judge_result(found, expected).status,
        range=RangeUsed(
            unit="", expected=sorted(expected), basis="published", source=row.source,
            source_url=row.source_url or None,
        ),
    )


def _plausible(value: float, row: PublishedReferenceRange) -> bool:
    """Within a factor of 10 of the range: wide enough for very abnormal results, narrow
    enough to tell units 100x apart."""
    low = row.low if row.low is not None else 0.0
    high = row.high if row.high is not None else (row.low or 0.0)
    return low / 10 <= value <= max(high, low) * 10


def _in_unit(bound: float | None, factor: float) -> float | None:
    return None if bound is None else round(bound / factor, 4)
