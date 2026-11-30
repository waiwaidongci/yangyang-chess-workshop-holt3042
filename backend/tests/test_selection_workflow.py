"""End-to-end tests for the selection workflow against a live PostgreSQL.

These exercise the service and route layers, including suspension, re-claiming,
idempotent publication and the backfill/publish race behaviour.  They are
skipped unless ``SELECTION_TEST_DATABASE_URL`` is set (see conftest.py).
"""
from tests.conftest import requires_db

pytestmark = requires_db


def login(client, role):
    response = client.post("/api/auth/login",
                           json={"username": role, "password": "Local-chess-2026!"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def new_cycle(client, headers, lead=2):
    response = client.post("/api/selection/cycles",
                           json={"title": "S10 选型", "lead_weeks": lead},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def add(client, headers, cycle_id, model, predictions):
    response = client.post(f"/api/selection/cycles/{cycle_id}/forecasts",
                           json={"model": model, "predictions": predictions}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def sealed_cycle(client, headers, a, b):
    cycle_id = new_cycle(client, headers)
    add(client, headers, cycle_id, "holt", a)
    add(client, headers, cycle_id, "drift", b)
    assert client.post(f"/api/selection/cycles/{cycle_id}/seal", headers=headers).status_code == 200
    return cycle_id


def score(client, headers, cycle_id):
    response = client.post(f"/api/selection/cycles/{cycle_id}/recompute", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_clear_winner_qualifies(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        response = client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                              json={"attendance": value}, headers=headers)
        assert response.status_code == 200, response.text
    result = score(client, headers, cycle_id)
    qualified = {q["model"] for q in result["qualifications"] if q["state"] == "active"}
    assert qualified == {"holt"}
    assert result["basis"]["qualified"] == ["holt"]


def test_missing_week_requires_bounds(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21}, {"1": 40})
    response = client.post(f"/api/selection/cycles/{cycle_id}/recompute", headers=headers)
    assert response.status_code == 409
    assert response.json()["code"] == "missing_actuals"


def test_late_record_suspends_and_voids_claims(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    claim = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {"week": 3}},
                        headers={**headers, "Idempotency-Key": "k1"})
    assert claim.status_code == 202, claim.text
    prediction_id = claim.json()["id"]

    # A late sign-in arrives for week 1 and changes its value.
    response = client.put(f"/api/selection/cycles/{cycle_id}/actuals/1",
                          json={"attendance": 19}, headers=headers)
    assert response.status_code == 200
    assert "holt" in response.json()["suspended"]

    publish = client.post(
        f"/api/selection/cycles/{cycle_id}/predictions/{prediction_id}/publish", headers=headers)
    assert publish.status_code == 409
    assert publish.json()["code"] == "claim_voided"

    read = client.get(f"/api/selection/cycles/{cycle_id}/predictions/{prediction_id}",
                      headers=headers)
    assert read.json()["state"] == "void"


def test_reclaim_after_recompute_then_publish(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    first = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {"v": 1}},
                        headers={**headers, "Idempotency-Key": "k2"}).json()
    # Re-recording the same value changes nothing; the claim stays valid.
    same = client.put(f"/api/selection/cycles/{cycle_id}/actuals/1",
                      json={"attendance": 20}, headers=headers)
    assert same.json()["suspended"] == []
    assert client.get(f"/api/selection/cycles/{cycle_id}/predictions/{first['id']}",
                      headers=headers).json()["state"] == "claimed"

    # A genuine revision suspends, then recompute re-grants with a new generation.
    client.put(f"/api/selection/cycles/{cycle_id}/actuals/1",
               json={"attendance": 19}, headers=headers)
    score(client, headers, cycle_id)

    reopened = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                           json={"model": "holt", "payload": {"v": 2}},
                           headers={**headers, "Idempotency-Key": "k2"})
    assert reopened.status_code == 202, reopened.text
    body = reopened.json()
    assert body["id"] == first["id"]
    assert body["state"] == "claimed"

    published = client.post(
        f"/api/selection/cycles/{cycle_id}/predictions/{body['id']}/publish", headers=headers)
    assert published.status_code == 200, published.text
    assert published.json()["state"] == "issued"

    again = client.post(
        f"/api/selection/cycles/{cycle_id}/predictions/{body['id']}/publish", headers=headers)
    assert again.status_code == 200
    assert again.json()["id"] == body["id"]


def test_issued_prediction_survives_later_suspension_and_keeps_basis(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    claim = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {"v": 1}},
                        headers={**headers, "Idempotency-Key": "k3"}).json()
    client.post(f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}/publish",
                headers=headers)
    basis_before = client.get(
        f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}", headers=headers).json()["scoring_basis"]

    # A later record suspends the model, but the issued prediction remains valid.
    client.put(f"/api/selection/cycles/{cycle_id}/actuals/1",
               json={"attendance": 0}, headers=headers)
    after = client.get(f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}", headers=headers)
    assert after.status_code == 200
    body = after.json()
    assert body["state"] == "issued"
    assert body["scoring_basis"] == basis_before
    assert client.post(
        f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}/publish",
        headers=headers).status_code == 200


def test_publish_uses_qualification_at_confirmation_time(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    claim = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {}},
                        headers={**headers, "Idempotency-Key": "k4"}).json()
    # Late record arrives before confirmation -> qualification is suspended.
    client.put(f"/api/selection/cycles/{cycle_id}/actuals/2",
               json={"attendance": 22}, headers=headers)
    blocked = client.post(f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}/publish",
                          headers=headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] in {"claim_voided", "qualification_suspended"}


def test_readers_cannot_operate(client):
    reader = login(client, "reader")
    analyst = login(client, "analyst")
    cycle_id = new_cycle(client, analyst)
    response = client.post(f"/api/selection/cycles/{cycle_id}/seal", headers=reader)
    assert response.status_code == 403


def test_claiming_frozen_before_recompute_then_refreshed(client):
    """A claim made while suspended cannot publish; the same key re-stakes once
    the model is re-granted, so the caller does not have to invent a new key."""
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    claim = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {}},
                        headers={**headers, "Idempotency-Key": "frozen"}).json()

    # The claim's key is now stale because a revision bumps the generation.
    client.put(f"/api/selection/cycles/{cycle_id}/actuals/1",
               json={"attendance": 19}, headers=headers)
    score(client, headers, cycle_id)

    # New model claim: the frozen key was accepted but is now refreshed.
    refreshed = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                            json={"model": "holt", "payload": {"v": 9}},
                            headers={**headers, "Idempotency-Key": "frozen"})
    assert refreshed.status_code == 202, refreshed.text
    body = refreshed.json()
    assert body["id"] == claim["id"]
    assert body["payload"] == {"v": 9}
    assert client.post(
        f"/api/selection/cycles/{cycle_id}/predictions/{body['id']}/publish",
        headers=headers).json()["state"] == "issued"


def test_week_outside_sealed_set_does_not_suspend(client):
    headers = login(client, "analyst")
    cycle_id = sealed_cycle(client, headers, {"1": 21, "2": 22}, {"1": 40, "2": 41})
    for week, value in [(1, 20), (2, 21)]:
        client.put(f"/api/selection/cycles/{cycle_id}/actuals/{week}",
                   json={"attendance": value}, headers=headers)
    score(client, headers, cycle_id)
    claim = client.post(f"/api/selection/cycles/{cycle_id}/predictions",
                        json={"model": "holt", "payload": {}},
                        headers={**headers, "Idempotency-Key": "outside"}).json()

    # Week 7 is not part of the sealed forecast set, so recording it is inert.
    response = client.put(f"/api/selection/cycles/{cycle_id}/actuals/7",
                          json={"attendance": 30}, headers=headers)
    assert response.status_code == 200
    assert response.json()["suspended"] == []
    assert client.get(f"/api/selection/cycles/{cycle_id}/predictions/{claim['id']}",
                      headers=headers).json()["state"] == "claimed"
