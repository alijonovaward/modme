import time

from app.models.user import User
from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def _balance(db_session, user_id: int) -> float:
    db_session.expire_all()
    return db_session.get(User, user_id).balance


def test_deposit_settles_oldest_pending_charges_first(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone="+998900800001", teacher_percentage=40
    )
    subject = make_subject(client, admin_headers, "Fifo-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=30000
    )
    student = make_student(client, admin_headers, phone="+998900800002")
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    lesson1 = make_lesson(client, admin_headers, group_id=group["id"], lesson_date="2026-10-09")
    resp = client.post(
        f"/api/v1/lessons/{lesson1['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    # SQLite's created_at only has whole-second precision - sleep past the
    # boundary so the two PendingCharge rows sort deterministically by age.
    time.sleep(1.1)

    lesson2 = make_lesson(client, admin_headers, group_id=group["id"], lesson_date="2026-10-16")
    resp = client.post(
        f"/api/v1/lessons/{lesson2['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    # Both lessons are fully pending (30,000 each = 60,000 owed). A 40,000
    # deposit should fully settle the older lesson and partially settle the
    # newer one, oldest-first.
    resp = client.post(
        f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 40000}
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    remaining_charges = resp.json()
    assert len(remaining_charges) == 1
    assert remaining_charges[0]["lesson_id"] == lesson2["id"]
    assert remaining_charges[0]["amount"] == 20000.0
    assert remaining_charges[0]["original_amount"] == 30000.0

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_pending"] == 20000.0
    assert body["total_collected"] == 40000.0


def test_student_pending_charges_list_drops_a_charge_after_reversal(
    client, superadmin_headers, admin_headers, db_session
):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone="+998900800003", teacher_percentage=40
    )
    subject = make_subject(client, admin_headers, "Reversal-List-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000
    )
    student = make_student(client, admin_headers, phone="+998900800004")
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 1

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []


def test_reversal_after_a_partial_settlement_fully_clears_and_refunds(
    client, superadmin_headers, admin_headers, db_session
):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone="+998900800005", teacher_percentage=40
    )
    subject = make_subject(client, admin_headers, "Partial-Then-Reversed-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000
    )
    student = make_student(client, admin_headers, phone="+998900800006")
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    # Fully pending (student had 0 balance at charge time) - now partially
    # settle it with a later deposit, *before* reversing.
    resp = client.post(
        f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 20000}
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["amount"] == 30000.0
    assert _balance(db_session, teacher["id"]) == 8000  # 40% of the 20,000 settled so far

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    # Nothing left pending, the student is made whole, and the teacher's
    # settlement-time earning was clawed back along with everything else.
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []

    assert _balance(db_session, student["id"]) == 20000  # the deposit, untouched by the cancelled lesson
    assert _balance(db_session, teacher["id"]) == 0

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_pending"] == 0.0
    assert body["total_collected"] == 0.0
