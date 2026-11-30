"""Concurrency and immutability guarantees for the selection workflow.

Skipped unless ``SELECTION_TEST_DATABASE_URL`` is set.  These drive the service
layer from multiple threads so the cycle-row lock is genuinely contended.
"""
import threading
import uuid

import pytest

from tests.conftest import requires_db

pytestmark = requires_db


def _actor(conn):
    return conn.execute("SELECT id FROM users WHERE username='analyst'").fetchone()["id"]


class FakeData:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _setup_cycle(predictions_a, predictions_b, actuals):
    from src.database import pool
    from src.services import selection

    with pool.connection() as conn:
        actor = _actor(conn)
    data = FakeData(title="race", lead_weeks=2)
    cycle = selection.create_cycle(data, actor)
    for model, predictions in (("holt", predictions_a), ("drift", predictions_b)):
        selection.add_forecast(cycle["id"], FakeData(model=model, predictions=predictions), actor)
    selection.seal_cycle(cycle["id"], actor)
    for week, (low, high) in actuals.items():
        selection.record_bounds(cycle["id"], week, low, high, False, actor)
    selection.recompute(cycle["id"], actor)
    return cycle["id"], actor


def _conflict(module, detail="conflict"):
    return getattr(module, "Problem")


def test_concurrent_backfill_and_publish_is_serialized(database):
    """Exactly one outcome: issued before the backfill, or blocked by it."""
    from src.database import pool
    from src.errors import Problem
    from src.services import selection

    cycle_id, actor = _setup_cycle(
        {1: 21.0, 2: 22.0}, {1: 40.0, 2: 41.0}, {1: (20, 20), 2: (21, 21)})

    with pool.connection() as conn:
        claim = selection.claim(cycle_id, FakeData(model="holt", payload={"x": 1}),
                                actor, f"race-{uuid.uuid4()}")
    prediction_id = claim["id"]

    barrier = threading.Barrier(2)
    results = {}

    def publish():
        barrier.wait()
        try:
            results["publish"] = selection.publish(cycle_id, prediction_id, actor)["state"]
        except Problem as error:
            results["publish"] = error.code

    def backfill():
        barrier.wait()
        selection.record_sign_in(cycle_id, 1, 19, actor)
        results["backfill"] = "done"

    threads = [threading.Thread(target=publish), threading.Thread(target=backfill)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results["backfill"] == "done"
    # Either publish won the lock (issued), or the backfill suspended first.
    assert results["publish"] in {"issued", "claim_voided", "qualification_suspended"}

    from src.models import selection as store
    with pool.connection() as conn:
        row = conn.execute("SELECT state FROM predictions WHERE id=%s", (prediction_id,)).fetchone()
    assert row["state"] in {"issued", "void"}
    if results["publish"] == "issued":
        assert row["state"] == "issued"  # an issued prediction is never voided by the backfill


def test_retried_publish_never_double_issues(database):
    from src.database import pool
    from src.services import selection

    cycle_id, actor = _setup_cycle(
        {1: 21.0}, {1: 40.0}, {1: (20, 20)})
    with pool.connection() as conn:
        claim = selection.claim(cycle_id, FakeData(model="holt", payload={}),
                                actor, f"once-{uuid.uuid4()}")
    first = selection.publish(cycle_id, claim["id"], actor)
    second = selection.publish(cycle_id, claim["id"], actor)
    assert first["id"] == second["id"]
    assert first["issued_at"] == second["issued_at"]
    with pool.connection() as conn:
        count = conn.execute(
            "SELECT count(*) AS n FROM predictions WHERE cycle_id=%s AND state='issued'",
            (cycle_id,)).fetchone()["n"]
    assert count == 1


def test_issued_prediction_is_immutable_at_database_level(database):
    import psycopg
    from src.database import pool
    from src.services import selection

    cycle_id, actor = _setup_cycle({1: 21.0}, {1: 40.0}, {1: (20, 20)})
    with pool.connection() as conn:
        claim = selection.claim(cycle_id, FakeData(model="holt", payload={}),
                                actor, f"imm-{uuid.uuid4()}")
    selection.publish(cycle_id, claim["id"], actor)

    from src.config import settings
    with psycopg.connect(settings.database_url, autocommit=True) as raw:
        with pytest.raises(psycopg.errors.RaiseException):
            raw.execute("UPDATE predictions SET payload='{}'::jsonb WHERE id=%s", (claim["id"],))
        with pytest.raises(psycopg.errors.RaiseException):
            raw.execute("UPDATE sealed_forecasts SET model='x' WHERE cycle_id=%s", (cycle_id,))


def test_sealed_forecast_cannot_be_added_after_seal(database):
    from src.config import settings  # noqa: F401
    from src.errors import Problem
    from src.schemas.selection import ForecastInput
    from src.services import selection

    cycle_id, actor = _setup_cycle({1: 21.0}, {1: 40.0}, {1: (20, 20)})
    with pytest.raises(Problem) as caught:
        selection.add_forecast(cycle_id, FakeData(model="extra", predictions={1: 5.0}), actor)
    assert caught.value.code == "cycle_sealed"
