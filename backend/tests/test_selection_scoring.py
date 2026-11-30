import itertools

import pytest

from src.domain import selection
from src.domain.selection import Bounds, Forecast


def brute_force(forecasts, bounds, threshold):
    """Exhaustively evaluate every joint headcount assignment."""
    weeks = sorted(bounds)
    ranges = [list(bounds[week].values()) for week in weeks]
    models = [forecast.model for forecast in forecasts]
    wins = {model: True for model in models}
    passes = {model: True for model in models}
    for assignment in itertools.product(*ranges):
        errors = {
            forecast.model: sum(
                abs(forecast.predictions[week] - actual)
                for week, actual in zip(weeks, assignment)
            ) / len(weeks)
            for forecast in forecasts
        }
        for model in models:
            if errors[model] > threshold:
                passes[model] = False
            if any(errors[model] >= errors[other] for other in models if other != model):
                wins[model] = False
    return {model: passes[model] and wins[model] for model in models}


def forecasts(*specs):
    return [
        Forecast(model=name, lead_weeks=2, predictions=dict(zip(range(1, len(values) + 1), values)))
        for name, values in specs
    ]


def bounds(rows):
    return {week: Bounds(low=low, high=high) for week, (low, high) in enumerate(rows, start=1)}


@pytest.mark.parametrize(
    "specs,rows,threshold",
    [
        ([("a", [20, 21]), ("b", [30, 31])], [(18, 22), (19, 23)], 8),
        ([("a", [20, 21]), ("b", [20, 21])], [(10, 30), (10, 30)], 8),
        ([("a", [10, 10]), ("b", [40, 40])], [(10, 10), (40, 40)], 8),
        ([("a", [15, 25]), ("b", [20, 20])], [(18, 22), (18, 22)], 8),
        ([("a", [5, 50]), ("b", [10, 40]), ("c", [45, 12])], [(0, 60), (0, 60)], 20),
        ([("a", [0, 150]), ("b", [75, 75])], [(75, 75), (75, 75)], 8),
    ],
)
def test_worst_case_matches_brute_force(specs, rows, threshold):
    series = forecasts(*specs)
    box = bounds(rows)
    result = selection.evaluate(series, box, threshold)
    expected = brute_force(series, box, threshold)
    got = {model["model"]: model["eligible"] for model in result["models"]}
    assert got == expected


def test_identical_models_never_win():
    series = forecasts(("a", [20, 20]), ("b", [20, 20]))
    result = selection.evaluate(series, bounds([(10, 30), (10, 30)]), 8)
    assert result["qualified"] == []


def test_clear_winner_qualifies_and_loser_does_not():
    series = forecasts(("close", [21, 21]), ("far", [30, 30]))
    result = selection.evaluate(series, bounds([(20, 20), (20, 20)]), 8)
    assert result["qualified"] == ["close"]
    metrics = {model["model"]: model for model in result["models"]}
    assert metrics["close"]["passes_threshold"] is True
    assert metrics["close"]["beats_every_candidate"] is True
    assert metrics["far"]["beats_every_candidate"] is False


def test_winner_with_point_data_but_loses_at_an_endpoint_is_disqualified():
    # a is closer at the nominal midpoint, b is closer at the upper bound.
    series = forecasts(("a", [10]), ("b", [20]))
    result = selection.evaluate(series, bounds([(10, 20)]), 100)
    eligible = {model["model"]: model["eligible"] for model in result["models"]}
    # a ties at low (0 vs 10 error -> wins at low) but loses at high (10 vs 0).
    assert eligible["a"] is False


def test_requires_two_sets():
    with pytest.raises(ValueError):
        selection.evaluate(forecasts(("a", [1, 2])), bounds([(0, 1), (0, 1)]), 8)


def test_requires_same_weeks():
    series = [
        Forecast(model="a", lead_weeks=1, predictions={1: 1.0, 2: 2.0}),
        Forecast(model="b", lead_weeks=1, predictions={1: 1.0}),
    ]
    with pytest.raises(ValueError):
        selection.evaluate(series, bounds([(0, 1), (0, 1)]), 8)


def test_requires_same_lead_time():
    series = [
        Forecast(model="a", lead_weeks=1, predictions={1: 1.0}),
        Forecast(model="b", lead_weeks=2, predictions={1: 1.0}),
    ]
    with pytest.raises(ValueError):
        selection.evaluate(series, bounds([(0, 1)]), 8)


def test_requires_bounds_for_every_week():
    series = forecasts(("a", [1, 2]), ("b", [2, 3]))
    with pytest.raises(ValueError):
        selection.evaluate(series, {1: Bounds(0, 1)}, 8)


def test_bounds_validation():
    with pytest.raises(ValueError):
        Bounds(5, 4)
    with pytest.raises(ValueError):
        Bounds(-1, 4)
    with pytest.raises(ValueError):
        Bounds(0, 151)


def test_fingerprint_is_stable_and_sensitive():
    series = forecasts(("a", [21, 21]), ("b", [30, 30]))
    box = bounds([(20, 20), (20, 20)])
    first = selection.evaluate(series, box, 8)
    again = selection.evaluate(series, box, 8)
    assert first["fingerprint"] == again["fingerprint"]
    changed = selection.evaluate(series, bounds([(20, 21), (20, 20)]), 8)
    assert changed["fingerprint"] != first["fingerprint"]


def test_threshold_boundary_is_inclusive():
    series = forecasts(("a", [8]), ("b", [100]))
    # worst error of a is 8 with a = 0, which still satisfies the <= 8 gate.
    result = selection.evaluate(series, bounds([(0, 16)]), 8)
    metrics = {model["model"]: model for model in result["models"]}
    assert metrics["a"]["passes_threshold"] is True
    assert metrics["a"]["eligible"] is True
