from app.models.lesson_collection_event import LessonCollectionEvent
from app.models.pending_charge import PendingCharge
from app.models.user import User
from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def _balance(db_session, user_id: int) -> float:
    db_session.expire_all()
    return db_session.get(User, user_id).balance


def _setup(client, superadmin_headers, admin_headers, *, deposit=0):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900900001", teacher_percentage=40)
    subject = make_subject(client, admin_headers, "Recharge-Subject")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000)
    student = make_student(client, admin_headers, phone="+998900900002")
    if deposit:
        client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": deposit})
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))
    return teacher, group, student, lesson, teacher_headers


def test_recharge_after_reversal_opens_a_new_episode(client, superadmin_headers, admin_headers, db_session):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=500000
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )
    # Charged again - a fresh episode, not a silent no-op.
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0


def test_repeated_reversal_does_not_double_refund_or_double_clawback(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=500000
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    # Re-submitting the same (already-reversed) status a second time must be a
    # no-op, not a second refund/clawback - this is the exact bug the user hit
    # (teacher money withdrawn twice for the same correction).
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0


def test_recharge_after_reversal_with_insufficient_balance_creates_a_fresh_pending_charge(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=0
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 1
    first_pending_id = resp.json()[0]["id"]

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body) == 1
    assert body[0]["amount"] == 50000.0
    # A genuinely new PendingCharge row (new episode), not the old (now
    # permanently-zeroed) one resurfacing.
    assert body[0]["id"] != first_pending_id

    charges = db_session.query(PendingCharge).filter(PendingCharge.student_id == student["id"]).all()
    assert len(charges) == 2
    assert charges[0].episode_id != charges[1].episode_id


def test_legacy_pending_charge_with_no_ledger_rows_is_still_reversible(
    client, superadmin_headers, admin_headers, db_session
):
    """Reproduces a real production bug: every PendingCharge/Transaction that
    existed before the lesson_collection_events ledger shipped has no
    charge_time event at all (the table didn't exist yet when they were
    charged) - current_episode() must still recognize them as charged via the
    pre-ledger signal (a deduction Transaction), or correcting their
    attendance away from a charged status silently does nothing."""
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=0
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 1
    assert _balance(db_session, student["id"]) == -50000.0

    # Simulate pre-ledger legacy data: a real legacy row never had a
    # charge_time event, and its PendingCharge.episode_id column is NULL
    # (added by a migration against already-existing rows, never populated).
    db_session.query(PendingCharge).filter(PendingCharge.student_id == student["id"]).update(
        {"episode_id": None}
    )
    db_session.query(LessonCollectionEvent).filter(
        LessonCollectionEvent.lesson_id == lesson["id"], LessonCollectionEvent.student_id == student["id"]
    ).delete()
    db_session.commit()

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 0.0

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []
