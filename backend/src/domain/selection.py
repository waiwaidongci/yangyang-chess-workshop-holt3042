"""Worst-case scoring for sealed model-selection forecasts.

Two or more forecast sets are sealed before a course starts.  Each set covers
exactly the same weeks with the same lead time.  Some weeks have no sign-in
record; for those only a registered lower/upper bound of the real attendance is
known.

Both sets are scored on the *same* candidate headcounts.  A candidate is only
qualified when, for **every** choice of headcount inside the registered bounds:

* its own mean absolute error still meets the original handoff threshold, and
* its mean absolute error is strictly lower than every other candidate's.

Because weeks are independent, the worst case over the joint choice decomposes
into an independent worst case per week:

    worst MAE of a model      = mean over weeks of max over candidates |p - a|
    worst MAE advantage of m   = mean over weeks of max over candidates
                                 (|p_m - a| - |p_o - a|)

The first value being <= threshold is equivalent to the model passing for all
assignments; the second being < 0 is equivalent to it winning for all
assignments.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Iterable, Mapping

from src.domain.decision import RULE
from src.domain.numeric import number


METRIC = "worst_case_attendance_mae"
MAX_HEADCOUNT = 150


@dataclass(frozen=True)
class Bounds:
    """Registered possible headcounts for one week (inclusive, integer)."""

    low: int
    high: int

    def __post_init__(self) -> None:
        if not isinstance(self.low, int) or not isinstance(self.high, int):
            raise ValueError("Attendance bounds must be integers.")
        if self.low < 0 or self.high > MAX_HEADCOUNT:
            raise ValueError(f"Attendance bounds must lie between 0 and {MAX_HEADCOUNT}.")
        if self.low > self.high:
            raise ValueError("Attendance lower bound must not exceed the upper bound.")

    def values(self) -> range:
        return range(self.low, self.high + 1)


@dataclass(frozen=True)
class Forecast:
    """One sealed forecast set: a prediction for each target week."""

    model: str
    lead_weeks: int
    predictions: Mapping[int, float]

    def __post_init__(self) -> None:
        if not self.model or len(self.model) > 80:
            raise ValueError("A forecast set needs a model name of 1 to 80 characters.")
        if not isinstance(self.lead_weeks, int) or self.lead_weeks < 1:
            raise ValueError("Lead time must be a positive number of weeks.")
        if not self.predictions:
            raise ValueError("A forecast set needs at least one week.")
        for week, value in self.predictions.items():
            if not isinstance(week, int) or week < 1 or week > 10000:
                raise ValueError("Forecast weeks must be integers from 1 to 10000.")
            value = float(value)
            if value != value or value in (float("inf"), float("-inf")):
                raise ValueError("Forecast values must be finite.")
            if value < 0 or value > 10000:
                raise ValueError("Forecast values must lie between 0 and 10000.")


def _worst_error(prediction: float, bounds: Bounds) -> float:
    """Largest absolute error achievable for one week inside the bounds.

    ``|p - a|`` is convex in the integer attendance ``a``, so its maximum over
    ``[low, high]`` sits at an endpoint.
    """
    return max(abs(prediction - bounds.low), abs(prediction - bounds.high))


def _worst_advantage(left: float, right: float, bounds: Bounds) -> float:
    """Largest value of ``error(left) - error(right)`` over the bounds.

    ``|left - a| - |right - a|`` is monotone in ``a`` (non-decreasing when
    ``left < right`` and non-increasing otherwise), so the maximum is again at
    an endpoint.  A non-negative result means the left model can lose (by that
    margin) for some admissible attendance, i.e. it does not win outright.
    """
    return max(
        abs(left - bounds.low) - abs(right - bounds.low),
        abs(left - bounds.high) - abs(right - bounds.high),
    )


def _coerce(series: Iterable[Forecast], bounds: Mapping[int, Bounds]) -> tuple[list[Forecast], dict[int, Bounds]]:
    forecasts = list(series)
    if len(forecasts) < 2:
        raise ValueError("At least two sealed forecast sets are required.")
    names = [forecast.model for forecast in forecasts]
    if len(set(names)) != len(names):
        raise ValueError("Sealed forecast model names must be unique.")
    week_sets = {frozenset(forecast.predictions) for forecast in forecasts}
    if len(week_sets) != 1:
        raise ValueError("Sealed forecast sets must cover the same weeks.")
    leads = {forecast.lead_weeks for forecast in forecasts}
    if len(leads) != 1:
        raise ValueError("Sealed forecast sets must share the same lead time.")
    weeks = sorted(next(iter(week_sets)))
    missing = [week for week in weeks if week not in bounds]
    if missing:
        raise ValueError(
            "Every sealed week needs registered attendance bounds. Missing: "
            + ", ".join(str(week) for week in missing)
        )
    return forecasts, {week: bounds[week] for week in weeks}


def evaluate(series: Iterable[Forecast], bounds: Mapping[int, Bounds],
             threshold: float = RULE["threshold"]) -> dict:
    """Score candidates and return a JSON-safe basis snapshot."""
    forecasts, bounds = _coerce(series, bounds)
    weeks = sorted(bounds)
    lead_weeks = forecasts[0].lead_weeks

    worst_errors: dict[str, dict[int, float]] = {}
    worst_mae: dict[str, float] = {}
    for forecast in forecasts:
        errors = {
            week: _worst_error(float(forecast.predictions[week]), bounds[week])
            for week in weeks
        }
        worst_errors[forecast.model] = errors
        worst_mae[forecast.model] = sum(errors.values()) / len(weeks)

    models = []
    qualified: list[str] = []
    for forecast in forecasts:
        margins = {}
        beats_all = True
        for other in forecasts:
            if other.model == forecast.model:
                continue
            advantage = sum(
                _worst_advantage(
                    float(forecast.predictions[week]),
                    float(other.predictions[week]),
                    bounds[week],
                )
                for week in weeks
            ) / len(weeks)
            margins[other.model] = advantage
            # Strictly smaller error for every admissible attendance.
            if not advantage < 0:
                beats_all = False
        passes = worst_mae[forecast.model] <= threshold
        eligible = passes and beats_all and bool(margins)
        if eligible:
            qualified.append(forecast.model)
        models.append({
            "model": forecast.model,
            "lead_weeks": forecast.lead_weeks,
            "worst_case_mae": number(worst_mae[forecast.model]),
            "passes_threshold": passes,
            "margins": {name: number(value) for name, value in margins.items()},
            "beats_every_candidate": beats_all,
            "eligible": eligible,
            "worst_errors": {str(week): number(worst_errors[forecast.model][week]) for week in weeks},
        })

    basis = {
        "metric": METRIC,
        "threshold": number(threshold),
        "rule": dict(RULE),
        "lead_weeks": lead_weeks,
        "weeks": [
            {
                "week": week,
                "low": bounds[week].low,
                "high": bounds[week].high,
                "predictions": {
                    forecast.model: number(float(forecast.predictions[week]))
                    for forecast in forecasts
                },
                "worst_errors": {
                    forecast.model: number(worst_errors[forecast.model][week])
                    for forecast in forecasts
                },
            }
            for week in weeks
        ],
        "models": models,
        "qualified": qualified,
    }
    basis["fingerprint"] = fingerprint(basis)
    return basis


def fingerprint(basis: Mapping) -> str:
    """Stable digest of the scoring inputs, used to avoid needless re-issues."""
    inputs = {
        "metric": basis["metric"],
        "threshold": basis["threshold"],
        "lead_weeks": basis["lead_weeks"],
        "weeks": basis["weeks"],
        "models": [
            {"model": model["model"], "worst_case_mae": model["worst_case_mae"],
             "eligible": model["eligible"]}
            for model in basis["models"]
        ],
    }
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()
