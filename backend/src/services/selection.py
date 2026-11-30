"""Qualification, suspension and issuance for sealed model selection.

Flow: create cycle -> add at least two sealed forecast sets -> seal -> record
actual attendance (missing weeks carry registered bounds) -> recompute to score
and grant qualifications -> claim a prediction -> publish it.

A backfill (late record or revised bounds) after sealing suspends the affected
qualifications at once and drops any claimed-but-unpublished predictions.  The
next recompute re-grants whichever models still clear every admissible
headcount, bumping their generation so old claims must be re-claimed.  Issued
predictions are immutable and keep the scoring basis they were published with.
"""
from __future__ import annotations

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from src.database import pool
from src.domain import selection as scoring
from src.domain.decision import RULE
from src.domain.selection import Bounds, Forecast
from src.enums import PredictionState
from src.errors import Problem
from src.models import audit, selection as store


def _cycle_or_404(conn, cycle_id, lock=False):
    cycle = store.get_cycle(conn, cycle_id, lock=lock)
    if cycle is None:
        raise Problem(404, "cycle_missing", "Selection cycle was not found.")
    return cycle


def _weeks_of(forecasts):
    """Return the shared sorted week list, or raise if the sets disagree."""
    week_sets = {frozenset(int(week) for week in forecast["predictions"]) for forecast in forecasts}
    if len(week_sets) != 1:
        raise Problem(422, "weeks_mismatch", "Sealed forecast sets must cover exactly the same weeks.")
    return sorted(next(iter(week_sets)))


def _forecast_models(forecasts, lead_weeks):
    return [
        Forecast(
            model=forecast["model"],
            lead_weeks=lead_weeks,
            predictions={int(week): float(value) for week, value in forecast["predictions"].items()},
        )
        for forecast in forecasts
    ]


def _bounds_from_actuals(weeks, actuals):
    rows = {row["week"]: row for row in actuals}
    missing = [week for week in weeks if week not in rows]
    if missing:
        raise Problem(409, "missing_actuals",
                      "Register actual attendance or bounds for every sealed week. Missing: "
                      + ", ".join(str(week) for week in missing) + ".")
    return {week: Bounds(low=rows[week]["low"], high=rows[week]["high"]) for week in weeks}


def create_cycle(data, actor_id):
    with pool.connection() as conn:
        cycle = store.insert_cycle(conn, data.title, data.lead_weeks, RULE["threshold"], actor_id)
        audit.record(conn, actor_id, "selection.cycle_created", cycle["id"],
                     {"lead_weeks": data.lead_weeks, "threshold": RULE["threshold"]})
    return cycle


def list_cycles(limit, offset):
    with pool.connection() as conn:
        return store.list_cycles(conn, limit, offset)


def add_forecast(cycle_id, data, actor_id):
    predictions = {int(week): float(value) for week, value in data.predictions.items()}
    if any(week < 1 or week > 10000 for week in predictions):
        raise Problem(422, "invalid_forecast", "Forecast weeks must be from 1 to 10000.")
    try:
        with pool.connection() as conn:
            cycle = _cycle_or_404(conn, cycle_id, lock=True)
            if cycle["status"] != "open":
                raise Problem(409, "cycle_sealed",
                              "Forecasts can only be added before the cycle is sealed.")
            forecast = store.insert_forecast(conn, cycle_id, data.model, predictions)
            audit.record(conn, actor_id, "selection.forecast_sealed", cycle_id,
                         {"model": data.model, "weeks": len(predictions)})
    except UniqueViolation:
        raise Problem(409, "forecast_exists",
                      "That model already has a sealed forecast in this cycle.") from None
    return forecast


def seal_cycle(cycle_id, actor_id):
    with pool.connection() as conn:
        cycle = _cycle_or_404(conn, cycle_id, lock=True)
        if cycle["status"] == "sealed":
            return cycle
        forecasts = store.list_forecasts(conn, cycle_id)
        if len(forecasts) < 2:
            raise Problem(409, "insufficient_forecasts", "Seal at least two forecast sets before scoring.")
        _weeks_of(forecasts)
        sealed = store.seal_cycle(conn, cycle_id)
        audit.record(conn, actor_id, "selection.cycle_sealed", cycle_id,
                     {"models": [forecast["model"] for forecast in forecasts]})
    return sealed


def _suspend_and_void(conn, cycle_id):
    paused = store.suspend_active(conn, cycle_id)
    models = [item["model"] for item in paused]
    if models:
        conn.execute(
            "UPDATE predictions SET state='void', voided_at=now() "
            "WHERE cycle_id=%s AND state='claimed' AND model = ANY(%s)",
            (cycle_id, models),
        )
    return models


def _write_actual(cycle_id, week, low, high, late, actor_id):
    with pool.connection() as conn:
        cycle = _cycle_or_404(conn, cycle_id, lock=True)
        if week < 1 or week > 10000:
            raise Problem(422, "invalid_week", "Week must be from 1 to 10000.")
        affects_scoring = False
        if cycle["status"] == "sealed":
            forecasts = store.list_forecasts(conn, cycle_id)
            if len(forecasts) >= 2:
                affects_scoring = week in set(_weeks_of(forecasts))
        row, changed = store.upsert_actual(conn, cycle_id, week, low, high, late, actor_id)
        suspended: list[str] = []
        # Only a change to a week that participates in scoring can invalidate a
        # comparison; a fresh week outside the sealed set leaves grants intact.
        if changed and affects_scoring:
            suspended = _suspend_and_void(conn, cycle_id)
        audit.record(conn, actor_id, "selection.actual_recorded", cycle_id,
                     {"week": week, "low": low, "high": high, "late": late, "suspended": suspended})
    return {"actual": row, "suspended": suspended}


def record_sign_in(cycle_id, week, attendance, actor_id):
    """A (possibly late) sign-in record; its arrival pauses affected qualifications."""
    return _write_actual(cycle_id, week, attendance, attendance, True, actor_id)


def record_bounds(cycle_id, week, low, high, late, actor_id):
    """A missing sign-in week described by its registered attendance range."""
    return _write_actual(cycle_id, week, low, high, late, actor_id)


def recompute(cycle_id, actor_id):
    """Re-score from current data: grant models that qualify, suspend the rest."""
    with pool.connection() as conn:
        cycle = _cycle_or_404(conn, cycle_id, lock=True)
        if cycle["status"] != "sealed":
            raise Problem(409, "cycle_open", "Seal the cycle before scoring.")
        forecasts = store.list_forecasts(conn, cycle_id)
        if len(forecasts) < 2:
            raise Problem(409, "insufficient_forecasts", "Seal at least two forecast sets before scoring.")
        weeks = _weeks_of(forecasts)
        actuals = store.list_actuals(conn, cycle_id)
        bounds = _bounds_from_actuals(weeks, actuals)
        try:
            basis = scoring.evaluate(
                _forecast_models(forecasts, cycle["lead_weeks"]), bounds, float(cycle["threshold"]),
            )
        except ValueError as error:
            raise Problem(422, "scoring_failed", str(error)) from None
        snapshot, created = store.get_or_create_snapshot(conn, cycle_id, basis["fingerprint"], basis)
        qualified = set(basis["qualified"])
        for forecast in forecasts:
            model = forecast["model"]
            existing = store.get_qualification(conn, cycle_id, model, lock=True)
            if model in qualified:
                if existing is None:
                    generation = 1
                elif existing["state"] == "active" and str(existing["basis_id"]) == str(snapshot["id"]):
                    generation = existing["generation"]  # unchanged basis; keep the same stake
                else:
                    generation = existing["generation"] + 1  # re-granted after revision
                store.grant_qualification(conn, cycle_id, model, snapshot["id"], generation)
            elif existing is not None and existing["state"] == "active":
                store.suspend_qualification(conn, cycle_id, model)
                conn.execute(
                    "UPDATE predictions SET state='void', voided_at=now() "
                    "WHERE cycle_id=%s AND model=%s AND state='claimed'",
                    (cycle_id, model),
                )
        audit.record(conn, actor_id, "selection.recomputed", cycle_id,
                     {"fingerprint": basis["fingerprint"], "qualified": basis["qualified"],
                      "snapshot_created": created})
        qualifications = store.list_qualifications(conn, cycle_id)
    return {"basis": basis, "snapshot_id": snapshot["id"], "snapshot_created": created,
            "qualifications": qualifications}


def describe_cycle(cycle_id):
    with pool.connection() as conn:
        cycle = _cycle_or_404(conn, cycle_id)
        forecasts = store.list_forecasts(conn, cycle_id)
        actuals = store.list_actuals(conn, cycle_id)
        qualifications = store.list_qualifications(conn, cycle_id)
        latest = conn.execute(
            "SELECT id, fingerprint, computed_at FROM scoring_snapshots "
            "WHERE cycle_id=%s ORDER BY computed_at DESC, id DESC LIMIT 1",
            (cycle_id,),
        ).fetchone()
    return {"cycle": cycle, "forecasts": forecasts, "actuals": actuals,
            "qualifications": qualifications, "latest_snapshot": latest}


def get_basis(snapshot_id):
    with pool.connection() as conn:
        snapshot = store.get_snapshot(conn, snapshot_id)
    if snapshot is None:
        raise Problem(404, "basis_missing", "Scoring basis was not found.")
    return snapshot


def _active_qualification(conn, cycle_id, model):
    qualification = store.get_qualification(conn, cycle_id, model, lock=True)
    if qualification is None:
        raise Problem(409, "model_not_qualified", "That model has no qualification in this cycle.")
    if qualification["state"] != "active":
        raise Problem(409, "qualification_suspended",
                      "That model's qualification is paused pending re-evaluation.")
    return qualification


def claim(cycle_id, data, actor_id, key):
    """Claim a prediction slot. Safe to retry with the same idempotency key."""
    with pool.connection() as conn:
        cycle = _cycle_or_404(conn, cycle_id, lock=True)
        if cycle["status"] != "sealed":
            raise Problem(409, "cycle_open", "Seal the cycle before claiming predictions.")
        existing = store.claim_by_key(conn, cycle_id, key)
        if existing is not None:
            if existing["model"] != data.model:
                raise Problem(409, "claim_conflict",
                              "That idempotency key already belongs to a different model.")
            if existing["state"] == PredictionState.ISSUED:
                return existing  # already sent; retries never re-issue
            # A void (dropped by a backfill) or stale claim is re-staked against the
            # qualification that is in force now.
            qualification = _active_qualification(conn, cycle_id, data.model)
            stale = (
                existing["state"] == PredictionState.VOID
                or existing["qualification_generation"] != qualification["generation"]
                or str(existing["basis_id"]) != str(qualification["basis_id"])
            )
            if stale:
                existing = conn.execute(
                    """UPDATE predictions SET state='claimed', qualification_generation=%s,
                    payload=%s, basis_id=%s, claimed_by=%s, claimed_at=now(), voided_at=NULL
                    WHERE id=%s AND state IN ('void','claimed') RETURNING *""",
                    (qualification["generation"], Jsonb(data.payload), qualification["basis_id"],
                     actor_id, existing["id"]),
                ).fetchone()
                audit.record(conn, actor_id, "selection.prediction_reclaimed", cycle_id,
                             {"model": data.model, "claim_key": key,
                              "generation": qualification["generation"]})
            return existing
        qualification = _active_qualification(conn, cycle_id, data.model)
        created = store.insert_claim(conn, cycle_id, data.model, qualification["generation"],
                                     data.payload, qualification["basis_id"], actor_id, key)
        if created is None:  # an identical claim raced in first
            created = store.claim_by_key(conn, cycle_id, key)
            if created is None or created["model"] != data.model:
                raise Problem(409, "claim_conflict", "That idempotency key is already in use.")
            return created
        audit.record(conn, actor_id, "selection.prediction_claimed", cycle_id,
                     {"model": data.model, "claim_key": key,
                      "generation": qualification["generation"]})
    return created


def publish(cycle_id, prediction_id, actor_id):
    """Confirm publication using the qualification in force at confirmation time."""
    with pool.connection() as conn:
        _cycle_or_404(conn, cycle_id, lock=True)  # serialises against backfills
        prediction = store.get_prediction(conn, cycle_id, prediction_id, lock=True)
        if prediction is None:
            raise Problem(404, "prediction_missing", "Prediction claim was not found.")
        if prediction["state"] == PredictionState.ISSUED:
            return prediction  # idempotent retry; nothing is sent twice
        if prediction["state"] == PredictionState.VOID:
            raise Problem(409, "claim_voided",
                          "This claim was dropped by a backfill. Re-claim after re-evaluation.")
        qualification = store.get_qualification(conn, cycle_id, prediction["model"], lock=True)
        if qualification is None or qualification["state"] != "active":
            raise Problem(409, "qualification_suspended",
                          "The model is no longer qualified; publication is blocked.")
        if qualification["generation"] != prediction["qualification_generation"]:
            raise Problem(409, "qualification_renewed",
                          "The qualification was re-granted. Re-claim before publishing.")
        issued = store.mark_issued(conn, prediction_id)
        audit.record(conn, actor_id, "selection.prediction_issued", cycle_id,
                     {"model": prediction["model"], "generation": qualification["generation"]})
    return issued


def read_prediction(cycle_id, prediction_id):
    """Return a prediction with the scoring basis captured when it was made."""
    with pool.connection() as conn:
        prediction = store.get_prediction(conn, cycle_id, prediction_id)
        if prediction is None:
            raise Problem(404, "prediction_missing", "Prediction claim was not found.")
        snapshot = store.get_snapshot(conn, prediction["basis_id"])
    return {**prediction, "scoring_basis": snapshot["basis"] if snapshot else None}


def list_predictions(cycle_id, limit, offset):
    with pool.connection() as conn:
        _cycle_or_404(conn, cycle_id)
        return store.list_predictions(conn, cycle_id, limit, offset)
