from uuid import uuid4

from psycopg.types.json import Jsonb


CYCLE_SUMMARY = (
    "id, title, lead_weeks, threshold, status, sealed_at, created_at"
)
PREDICTION_SUMMARY = (
    "id, cycle_id, model, qualification_generation, state, payload, basis_id, "
    "claim_key, claimed_by, claimed_at, issued_at, voided_at"
)


def insert_cycle(conn, title, lead_weeks, threshold, actor_id):
    return conn.execute(
        f"""INSERT INTO selection_cycles(id,title,lead_weeks,threshold,created_by)
        VALUES (%s,%s,%s,%s,%s) RETURNING {CYCLE_SUMMARY}""",
        (uuid4(), title, lead_weeks, threshold, actor_id),
    ).fetchone()


def get_cycle(conn, cycle_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM selection_cycles WHERE id=%s{suffix}", (cycle_id,)
    ).fetchone()


def list_cycles(conn, limit, offset):
    return conn.execute(
        f"SELECT {CYCLE_SUMMARY} FROM selection_cycles ORDER BY created_at DESC, id DESC "
        "LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def seal_cycle(conn, cycle_id):
    return conn.execute(
        "UPDATE selection_cycles SET status='sealed', sealed_at=now() "
        "WHERE id=%s AND status='open' RETURNING *",
        (cycle_id,),
    ).fetchone()


def insert_forecast(conn, cycle_id, model, predictions):
    return conn.execute(
        """INSERT INTO sealed_forecasts(id,cycle_id,model,predictions)
        VALUES (%s,%s,%s,%s) RETURNING id, cycle_id, model, predictions, sealed_at""",
        (uuid4(), cycle_id, model, Jsonb(predictions)),
    ).fetchone()


def list_forecasts(conn, cycle_id):
    return conn.execute(
        "SELECT id, model, predictions, sealed_at FROM sealed_forecasts "
        "WHERE cycle_id=%s ORDER BY model",
        (cycle_id,),
    ).fetchall()


def get_forecast(conn, cycle_id, model):
    return conn.execute(
        "SELECT id, model, predictions FROM sealed_forecasts WHERE cycle_id=%s AND model=%s",
        (cycle_id, model),
    ).fetchone()


def upsert_actual(conn, cycle_id, week, low, high, late, actor_id):
    """Record or replace a week's actual. Returns (row, changed)."""
    existing = conn.execute(
        "SELECT * FROM week_actuals WHERE cycle_id=%s AND week=%s", (cycle_id, week)
    ).fetchone()
    kind = "exact" if low == high else "bounded"
    if existing is not None and existing["low"] == low and existing["high"] == high:
        # Same range; still mark it late if the caller says the record was late.
        if late and not existing["late"]:
            row = conn.execute(
                "UPDATE week_actuals SET late=true WHERE cycle_id=%s AND week=%s RETURNING *",
                (cycle_id, week),
            ).fetchone()
            return row, True
        return existing, False
    row = conn.execute(
        """INSERT INTO week_actuals(cycle_id,week,kind,low,high,late,recorded_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (cycle_id, week) DO UPDATE SET
            kind=EXCLUDED.kind, low=EXCLUDED.low, high=EXCLUDED.high,
            late=EXCLUDED.late, recorded_by=EXCLUDED.recorded_by, recorded_at=now()
        RETURNING *""",
        (cycle_id, week, kind, low, high, late, actor_id),
    ).fetchone()
    return row, True


def list_actuals(conn, cycle_id):
    return conn.execute(
        "SELECT * FROM week_actuals WHERE cycle_id=%s ORDER BY week", (cycle_id,)
    ).fetchall()


def get_or_create_snapshot(conn, cycle_id, fingerprint, basis):
    row = conn.execute(
        """INSERT INTO scoring_snapshots(id,cycle_id,fingerprint,basis,qualified)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT (cycle_id,fingerprint) DO NOTHING
        RETURNING *""",
        (uuid4(), cycle_id, fingerprint, Jsonb(basis), Jsonb(basis["qualified"])),
    ).fetchone()
    if row is not None:
        return row, True
    return conn.execute(
        "SELECT * FROM scoring_snapshots WHERE cycle_id=%s AND fingerprint=%s",
        (cycle_id, fingerprint),
    ).fetchone(), False


def get_snapshot(conn, snapshot_id):
    return conn.execute(
        "SELECT * FROM scoring_snapshots WHERE id=%s", (snapshot_id,)
    ).fetchone()


def get_qualification(conn, cycle_id, model, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM qualifications WHERE cycle_id=%s AND model=%s{suffix}",
        (cycle_id, model),
    ).fetchone()


def list_qualifications(conn, cycle_id):
    return conn.execute(
        "SELECT * FROM qualifications WHERE cycle_id=%s ORDER BY model", (cycle_id,)
    ).fetchall()


def grant_qualification(conn, cycle_id, model, basis_id, generation):
    return conn.execute(
        """INSERT INTO qualifications(cycle_id,model,state,generation,basis_id,updated_at)
        VALUES (%s,%s,'active',%s,%s,now())
        ON CONFLICT (cycle_id,model) DO UPDATE SET
            state='active', generation=EXCLUDED.generation,
            basis_id=EXCLUDED.basis_id, updated_at=now()
        RETURNING *""",
        (cycle_id, model, generation, basis_id),
    ).fetchone()


def suspend_qualification(conn, cycle_id, model):
    return conn.execute(
        "UPDATE qualifications SET state='suspended', updated_at=now() "
        "WHERE cycle_id=%s AND model=%s AND state='active' RETURNING *",
        (cycle_id, model),
    ).fetchone()


def suspend_active(conn, cycle_id):
    return conn.execute(
        "UPDATE qualifications SET state='suspended', updated_at=now() "
        "WHERE cycle_id=%s AND state='active' RETURNING *",
        (cycle_id,),
    ).fetchall()


def insert_claim(conn, cycle_id, model, generation, payload, basis_id, actor_id, key):
    return conn.execute(
        f"""INSERT INTO predictions(id,cycle_id,model,qualification_generation,state,payload,
            basis_id,claim_key,claimed_by)
        VALUES (%s,%s,%s,%s,'claimed',%s,%s,%s,%s)
        ON CONFLICT (cycle_id,claim_key) DO NOTHING RETURNING {PREDICTION_SUMMARY}""",
        (uuid4(), cycle_id, model, generation, Jsonb(payload), basis_id, key, actor_id),
    ).fetchone()


def claim_by_key(conn, cycle_id, key):
    return conn.execute(
        f"SELECT {PREDICTION_SUMMARY} FROM predictions WHERE cycle_id=%s AND claim_key=%s",
        (cycle_id, key),
    ).fetchone()


def get_prediction(conn, cycle_id, prediction_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM predictions WHERE cycle_id=%s AND id=%s{suffix}",
        (cycle_id, prediction_id),
    ).fetchone()


def mark_issued(conn, prediction_id):
    return conn.execute(
        "UPDATE predictions SET state='issued', issued_at=now() "
        "WHERE id=%s AND state='claimed' RETURNING *",
        (prediction_id,),
    ).fetchone()


def mark_void(conn, prediction_id):
    return conn.execute(
        "UPDATE predictions SET state='void', voided_at=now() "
        "WHERE id=%s AND state='claimed' RETURNING *",
        (prediction_id,),
    ).fetchone()


def list_predictions(conn, cycle_id, limit, offset):
    return conn.execute(
        f"SELECT {PREDICTION_SUMMARY} FROM predictions WHERE cycle_id=%s "
        "ORDER BY claimed_at DESC, id DESC LIMIT %s OFFSET %s",
        (cycle_id, limit, offset),
    ).fetchall()
