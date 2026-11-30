from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.enums import ActualKind, PredictionState


class CycleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=3, max_length=120)
    lead_weeks: int = Field(ge=1, le=10000)


class CycleItem(BaseModel):
    id: UUID
    title: str
    lead_weeks: int
    threshold: float
    status: str
    sealed_at: datetime | None
    created_at: datetime


class ForecastInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    predictions: dict[int, float] = Field(min_length=1, max_length=10000)

    @model_validator(mode="after")
    def _check_weeks(self):
        for week, value in self.predictions.items():
            if week < 1 or week > 10000:
                raise ValueError("Forecast weeks must be integers from 1 to 10000.")
            if value != value or value in (float("inf"), float("-inf")) or value < 0 or value > 10000:
                raise ValueError("Forecast values must be finite and between 0 and 10000.")
        return self


class ForecastItem(BaseModel):
    id: UUID
    model: str
    predictions: dict[int, float]
    sealed_at: datetime


class ActualInput(BaseModel):
    """A late sign-in record. An exact attendance uses low == high."""

    model_config = ConfigDict(extra="forbid")
    attendance: int = Field(ge=0, le=150)
    late: bool = True


class BoundsInput(BaseModel):
    """A missing sign-in week with its registered lower/upper bound."""

    model_config = ConfigDict(extra="forbid")
    low: int = Field(ge=0, le=150)
    high: int = Field(ge=0, le=150)
    late: bool = False

    @model_validator(mode="after")
    def _check_range(self):
        if self.low > self.high:
            raise ValueError("Attendance lower bound must not exceed the upper bound.")
        return self


class ActualItem(BaseModel):
    week: int
    kind: ActualKind
    low: int
    high: int
    late: bool
    recorded_at: datetime


class QualificationItem(BaseModel):
    cycle_id: UUID
    model: str
    state: str
    generation: int
    basis_id: UUID
    updated_at: datetime


class PredictionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=80)
    payload: dict[str, Any] = Field(default_factory=dict)


class PredictionItem(BaseModel):
    id: UUID
    cycle_id: UUID
    model: str
    qualification_generation: int
    state: PredictionState
    payload: dict[str, Any]
    basis_id: UUID
    claim_key: str | None
    claimed_at: datetime
    issued_at: datetime | None
    voided_at: datetime | None


class PredictionView(PredictionItem):
    """An issued prediction plus the scoring basis captured when it was published."""

    scoring_basis: dict[str, Any] | None = None
