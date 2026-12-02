from pydantic import BaseModel, ConfigDict, Field


class ReferenceRangeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    parameter_key: str
    parameter_name: str
    reference_range: str
    unit: str
    source: str | None = None


class ReferenceRangeIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    reference_range: str = Field(min_length=1, max_length=120)
    unit: str = Field(default="", max_length=40)


class ReferenceRangeSubmit(BaseModel):
    species: str = Field(min_length=1, max_length=60)
    # The lab that printed these ranges, when the report names one.
    source: str | None = Field(default=None, max_length=200)
    parameters: list[ReferenceRangeIn] = Field(max_length=200)


class ReferenceRangeMatch(BaseModel):
    species: str = Field(min_length=1, max_length=60)
    names: list[str] = Field(max_length=200)


class PublishedRangeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    parameter: str
    parameter_as_printed: str
    panel: str
    species: str
    low: float | None
    high: float | None
    range_as_printed: str
    unit: str
    expected: str
    method: str
    notes: str
    source: str
    source_url: str


class ResultIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=40)
    unit: str = Field(default="", max_length=40)
    # The range the report printed for this result, if any. It wins over published ones.
    reference_range: str = Field(default="", max_length=120)


class EvaluateRequest(BaseModel):
    species: str = Field(min_length=1, max_length=60)
    results: list[ResultIn] = Field(max_length=200)


class RangeUsed(BaseModel):
    low: float | None = None
    high: float | None = None
    unit: str
    # The healthy result(s) for a positive/negative test, e.g. ["negative", "trace"].
    expected: list[str] | None = None
    # "report": the range printed on this report. "published": a dog/cat default.
    basis: str
    source: str | None = None
    source_url: str | None = None


class Evaluation(BaseModel):
    name: str
    parameter: str
    value: str
    # "low" | "normal" | "high" for numbers; "normal" | "abnormal" for positive/negative
    # tests; "unknown" when there's nothing safe to compare against.
    status: str
    # "slightly" | "markedly" when low or high and measurable; otherwise null.
    severity: str | None = None
    range: RangeUsed | None = None
    # The result had no unit, so the published range's unit was assumed.
    unit_assumed: bool = False
    # Why the status is "unknown".
    reason: str | None = None
