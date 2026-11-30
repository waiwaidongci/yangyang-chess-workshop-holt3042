from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.enums import Role
from src.principal import require_any
from src.schemas.selection import (
    ActualInput, BoundsInput, CycleInput, CycleItem, ForecastInput, ForecastItem,
    PredictionInput, PredictionItem, PredictionView,
)
from src.services import selection


router = APIRouter(prefix="/selection/cycles", tags=["Model selection"])

operator = require_any(Role.ANALYST, Role.REVIEWER)


@router.post("", response_model=CycleItem, status_code=201)
def create_cycle(data: CycleInput, user=Depends(operator)):
    return selection.create_cycle(data, user["id"])


@router.get("", response_model=list[CycleItem])
def list_cycles(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(require_any(Role.ANALYST, Role.REVIEWER, Role.READER)),
):
    return selection.list_cycles(limit, offset)


@router.get("/{cycle_id}")
def describe_cycle(
    cycle_id: UUID,
    _user=Depends(require_any(Role.ANALYST, Role.REVIEWER, Role.READER)),
):
    return selection.describe_cycle(cycle_id)


@router.post("/{cycle_id}/forecasts", response_model=ForecastItem, status_code=201)
def add_forecast(cycle_id: UUID, data: ForecastInput, user=Depends(operator)):
    return selection.add_forecast(cycle_id, data, user["id"])


@router.post("/{cycle_id}/seal", response_model=CycleItem)
def seal_cycle(cycle_id: UUID, user=Depends(operator)):
    return selection.seal_cycle(cycle_id, user["id"])


@router.put("/{cycle_id}/actuals/{week}")
def record_sign_in(cycle_id: UUID, week: int, data: ActualInput, user=Depends(operator)):
    return selection.record_sign_in(cycle_id, week, data.attendance, user["id"])


@router.put("/{cycle_id}/bounds/{week}")
def record_bounds(cycle_id: UUID, week: int, data: BoundsInput, user=Depends(operator)):
    return selection.record_bounds(cycle_id, week, data.low, data.high, data.late, user["id"])


@router.post("/{cycle_id}/recompute")
def recompute(cycle_id: UUID, user=Depends(operator)):
    return selection.recompute(cycle_id, user["id"])


@router.get("/{cycle_id}/basis/{snapshot_id}")
def read_basis(
    cycle_id: UUID,
    snapshot_id: UUID,
    _user=Depends(require_any(Role.ANALYST, Role.REVIEWER, Role.READER)),
):
    return selection.get_basis(snapshot_id)


@router.post("/{cycle_id}/predictions", response_model=PredictionItem, status_code=202)
def claim(
    cycle_id: UUID,
    data: PredictionInput,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=96)],
    user=Depends(operator),
):
    return selection.claim(cycle_id, data, user["id"], key)


@router.post("/{cycle_id}/predictions/{prediction_id}/publish", response_model=PredictionItem)
def publish(cycle_id: UUID, prediction_id: UUID, user=Depends(operator)):
    return selection.publish(cycle_id, prediction_id, user["id"])


@router.get("/{cycle_id}/predictions", response_model=list[PredictionItem])
def list_predictions(
    cycle_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(require_any(Role.ANALYST, Role.REVIEWER, Role.READER)),
):
    return selection.list_predictions(cycle_id, limit, offset)


@router.get("/{cycle_id}/predictions/{prediction_id}", response_model=PredictionView)
def read_prediction(
    cycle_id: UUID,
    prediction_id: UUID,
    _user=Depends(require_any(Role.ANALYST, Role.REVIEWER, Role.READER)),
):
    return selection.read_prediction(cycle_id, prediction_id)
