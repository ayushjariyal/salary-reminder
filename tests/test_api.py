"""End-to-end tests through the HTTP API + the dispatcher."""
from datetime import timedelta

from app.database import SessionLocal
from app.models import Reminder, ReminderStatus, utcnow
from app.tasks import dispatch_due_reminders

COOK = {"kind": "salary", "category": "cook", "payee_name": "Sunita", "amount": "8000", "due_day": 1,
        "remind_days_before": [3, 0]}


# ---------------- CRUD

def test_create_and_read(client, auth):
    r = client.post("/v1/obligations", json=COOK, headers=auth)
    assert r.status_code == 201
    ob = r.json()
    assert ob["amount"] == "8000.00" or float(ob["amount"]) == 8000

    assert client.get(f"/v1/obligations/{ob['id']}", headers=auth).status_code == 200
    page = client.get("/v1/obligations?kind=salary", headers=auth).json()
    assert len(page["items"]) == 1

    # Reminders were created together with the obligation.
    assert len(client.get("/v1/reminders/upcoming", headers=auth).json()) >= 1


def test_update_reschedules(client, auth):
    ob = client.post("/v1/obligations", json=COOK, headers=auth).json()
    r = client.patch(f"/v1/obligations/{ob['id']}", json={"due_day": 15, "remind_days_before": [1]}, headers=auth)
    assert r.status_code == 200
    reminders = client.get("/v1/reminders/upcoming", headers=auth).json()
    assert all(x["due_date"].endswith("-15") and x["days_before"] == 1 for x in reminders)


def test_delete_cancels_reminders(client, auth):
    ob = client.post("/v1/obligations", json=COOK, headers=auth).json()
    assert client.delete(f"/v1/obligations/{ob['id']}", headers=auth).status_code == 204
    assert client.get(f"/v1/obligations/{ob['id']}", headers=auth).status_code == 404
    assert client.get("/v1/reminders/upcoming", headers=auth).json() == []


def test_mark_paid_is_idempotent_and_rolls_forward(client, auth):
    ob = client.post("/v1/obligations", json=COOK, headers=auth).json()
    first_period = client.get("/v1/reminders/upcoming", headers=auth).json()[0]["period"]

    p1 = client.post(f"/v1/obligations/{ob['id']}/mark-paid", json={"period": first_period}, headers=auth).json()
    p2 = client.post(f"/v1/obligations/{ob['id']}/mark-paid", json={"period": first_period}, headers=auth).json()
    assert p1["id"] == p2["id"]  # tapping twice = still one payment
    assert p1["period"] == first_period

    upcoming = client.get("/v1/reminders/upcoming", headers=auth).json()
    assert upcoming and all(x["period"] > first_period for x in upcoming)  # next month planned


# ---------------- validation & errors

def test_rent_cannot_be_salary(client, auth):
    bad = {**COOK, "kind": "salary", "category": "rent"}
    r = client.post("/v1/obligations", json=bad, headers=auth)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_bad_inputs(client, auth):
    for bad in [
        {**COOK, "amount": "-5"},              # negative
        {**COOK, "amount": "10.555"},          # 3 decimals
        {**COOK, "due_day": 32},               # no 32nd day
        {**COOK, "remind_days_before": [3, 3]},  # duplicate
        {**COOK, "payee_name": None},          # salary without a name
    ]:
        assert client.post("/v1/obligations", json=bad, headers=auth).status_code == 422, bad


def test_duplicate_is_conflict(client, auth):
    client.post("/v1/obligations", json=COOK, headers=auth)
    r = client.post("/v1/obligations", json=COOK, headers=auth)
    assert r.status_code == 409


def test_auth_and_ownership(client, auth):
    assert client.get("/v1/obligations").status_code == 401
    ob = client.post("/v1/obligations", json=COOK, headers=auth).json()
    other = client.post("/v1/users", json={"name": "Raj", "phone": "+919999999999"}).json()
    # Raj can't see Priya's item -> 404 (we don't even admit it exists)
    assert client.get(f"/v1/obligations/{ob['id']}", headers={"X-User-Id": str(other["id"])}).status_code == 404


def test_bad_timezone(client):
    r = client.post("/v1/users", json={"name": "A", "phone": "+919000000000", "timezone": "Mars/Base"})
    assert r.status_code == 422


# ---------------- scheduling engine

def _force_due(n_minutes_ago=1):
    """Pretend the reminder times have arrived."""
    with SessionLocal() as db:
        for r in db.query(Reminder).filter(Reminder.status == ReminderStatus.scheduled):
            r.fire_at = utcnow() - timedelta(minutes=n_minutes_ago)
        db.commit()


def test_dispatcher_sends_once(client, auth):
    client.post("/v1/obligations", json={**COOK, "remind_days_before": [0]}, headers=auth)
    _force_due()

    assert dispatch_due_reminders() == 1
    with SessionLocal() as db:
        sent = db.query(Reminder).filter(Reminder.status == ReminderStatus.sent).all()
        assert len(sent) == 1 and sent[0].channel == "push"
        # Last reminder of the month was sent -> next month's was planned.
        assert db.query(Reminder).filter(Reminder.status == ReminderStatus.scheduled).count() == 1

    # Running the dispatcher again sends nothing new: no duplicates.
    assert dispatch_due_reminders() == 0


def test_paid_reminder_is_not_sent(client, auth):
    ob = client.post("/v1/obligations", json={**COOK, "remind_days_before": [0]}, headers=auth).json()
    with SessionLocal() as db:
        r = db.query(Reminder).one()
        # simulate: dispatcher queued it, THEN the user paid, THEN the worker runs
        r.status = ReminderStatus.queued
        db.commit()
        rid, period = r.id, r.period
    from app.models import Payment
    with SessionLocal() as db:
        db.add(Payment(obligation_id=ob["id"], user_id=int(auth["X-User-Id"]), period=period, amount_paise=1))
        db.commit()
    from app.tasks import send_reminder
    assert send_reminder.apply(args=[rid]).get() == "cancelled"
