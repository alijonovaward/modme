import time
from datetime import datetime, timezone

from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def test_total_collected_includes_manual_withdrawals(client, admin_headers, db_session):
    student = make_student(client, admin_headers, phone="+998900700011")
    client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 10000})

    resp = client.post(
        f"/api/v1/students/{student['id']}/withdraw", headers=admin_headers, json={"amount": 5000}
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_deductions"] == 5000.0
    assert body["total_pending"] == 0.0
    # A manual withdrawal is never "pending" (it's capped at the student's
    # balance), so it must show up as fully collected, not silently missing
    # from both buckets just because it has no lesson behind it.
    assert body["total_collected"] == 5000.0


def _setup_lesson(client, superadmin_headers, admin_headers, *, teacher_phone, student_phone, lesson_price=50000, deposit=0):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone=teacher_phone, teacher_percentage=40)
    subject = make_subject(client, admin_headers, "Pending-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=lesson_price
    )
    student = make_student(client, admin_headers, phone=student_phone)
    if deposit:
        client.post(
            f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": deposit}
        )
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))
    return teacher, group, student, lesson, teacher_headers


def test_total_pending_reflects_uncollected_charge(client, superadmin_headers, admin_headers, db_session):
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700001", student_phone="+998900700002", lesson_price=50000, deposit=0,
    )

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_deductions"] == 50000.0
    assert body["total_pending"] == 50000.0
    assert body["total_collected"] == 0.0


def test_total_pending_is_zero_when_fully_collected(client, superadmin_headers, admin_headers, db_session):
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700003", student_phone="+998900700004", lesson_price=50000, deposit=500000,
    )

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_deductions"] == 50000.0
    assert body["total_pending"] == 0.0
    assert body["total_collected"] == 50000.0


def test_total_pending_reflects_partial_collection(client, superadmin_headers, admin_headers, db_session):
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700005", student_phone="+998900700006", lesson_price=50000, deposit=20000,
    )

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_deductions"] == 50000.0
    assert body["total_pending"] == 30000.0
    assert body["total_collected"] == 20000.0


def test_total_collected_only_counts_the_date_money_actually_arrived(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700007", student_phone="+998900700008", lesson_price=50000, deposit=0,
    )

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    # SQLite's CURRENT_TIMESTAMP (used for created_at) only has whole-second
    # precision, so sleep past the second boundary to make sure the deposit's
    # timestamp lands strictly after this one.
    before_deposit = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    time.sleep(1.1)

    resp = client.post(
        f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 50000}
    )
    assert resp.status_code == 201, resp.text

    # Up to the moment just before the deposit, nothing was actually collected
    # yet - even though the (fully pending) charge already exists.
    resp = client.get(
        "/api/v1/transactions",
        headers=admin_headers,
        params={"student_id": student["id"], "date_to": before_deposit},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_collected"] == 0.0

    # From that moment onward, the settlement shows up on the date it actually
    # happened, not on the lesson's (earlier) charge date.
    resp = client.get(
        "/api/v1/transactions",
        headers=admin_headers,
        params={"student_id": student["id"], "date_from": before_deposit},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_collected"] == 50000.0


def test_total_collected_nets_to_zero_after_attendance_reversal(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700009", student_phone="+998900700010", lesson_price=50000, deposit=20000,
    )

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 201, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.json()["total_collected"] == 20000.0

    # Correct within the edit window: present -> excused, so the fee (including
    # the 20000 already collected at charge time) is fully refunded.
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_collected"] == 0.0
    # The refund the reversal posts is a deposit-type Transaction, but it's not
    # genuine new money coming in (just the system undoing its own earlier
    # charge) - only the original 20000 top-up (from _setup_lesson) must count
    # as "total deposited", not that + the 20000 refund on top of it.
    assert body["total_deposits"] == 20000.0


def test_total_pending_does_not_double_count_after_a_recharge(
    client, superadmin_headers, admin_headers, db_session
):
    # Charged -> reversed -> recharged: this pair now has two deduction
    # Transactions and two PendingCharge rows sharing the same (lesson_id,
    # student_id), which must not make the still-open one's remaining amount
    # get summed in twice.
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700015", student_phone="+998900700016", lesson_price=33000, deposit=0,
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_pending"] == 33000.0


def test_total_pending_does_not_double_count_across_three_episodes(
    client, superadmin_headers, admin_headers, db_session
):
    # Same as above but one episode further: charged -> reversed -> recharged
    # -> reversed -> recharged again. Three deduction Transactions and three
    # PendingCharge rows now share this (lesson_id, student_id) pair - only
    # the latest (still-open) one may ever have a nonzero remaining, and it
    # must still be counted exactly once regardless of how many old episodes
    # pile up behind it.
    teacher, group, student, lesson, teacher_headers = _setup_lesson(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900700017", student_phone="+998900700018", lesson_price=33000, deposit=0,
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    for status in ("excused", "unexcused", "excused", "present"):
        resp = client.put(
            f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
            headers=teacher_headers,
            json={"status": status},
        )
        assert resp.status_code == 200, resp.text

    resp = client.get(
        "/api/v1/transactions", headers=admin_headers, params={"student_id": student["id"]}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_pending"] == 33000.0
