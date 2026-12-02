from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def _setup(client, superadmin_headers, admin_headers, *, teacher_phone, student_phone, lesson_price=33000, deposit=100000, teacher_percentage=40):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone=teacher_phone, teacher_percentage=teacher_percentage
    )
    subject = make_subject(client, admin_headers, "Stats-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=lesson_price
    )
    student = make_student(client, admin_headers, phone=student_phone)
    if deposit:
        client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": deposit})
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))
    return teacher, group, student, lesson, teacher_headers


def test_center_revenue_nets_to_zero_after_a_full_reversal(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900950001", student_phone="+998900950002",
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    resp = client.get("/api/v1/stats/overview", headers=superadmin_headers, params={"student_id": student["id"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_center_revenue"] == 19800.0  # 33000 collected - 13200 teacher's 40% share

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    resp = client.get("/api/v1/stats/overview", headers=superadmin_headers, params={"student_id": student["id"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Fully reversed: nothing was actually, permanently collected or kept.
    assert body["total_center_revenue"] == 0.0
    assert body["total_student_pending"] == 0.0
    assert body["total_teacher_pending"] == 0.0
    assert body["total_center_pending"] == 0.0


def test_center_revenue_survives_a_recharge_after_reversal(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900950003", student_phone="+998900950004", deposit=0,
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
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

    resp = client.get("/api/v1/stats/overview", headers=superadmin_headers, params={"student_id": student["id"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Recharged with no balance - fully pending, nothing collected/kept yet.
    assert body["total_center_revenue"] == 0.0
    assert body["total_student_pending"] == 33000.0
    assert body["total_teacher_pending"] == 13200.0
    assert body["total_center_pending"] == 19800.0


def test_period_totals_exclude_automatic_corrections(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900950005", student_phone="+998900950006",
    )

    # A genuine manual cash refund (unrelated to any lesson) must not count as
    # a lesson deduction.
    client.post(
        f"/api/v1/students/{student['id']}/withdraw",
        headers=admin_headers,
        json={"amount": 5000},
    )
    resp = client.get("/api/v1/stats/overview", headers=superadmin_headers, params={"student_id": student["id"]})
    body = resp.json()
    assert body["total_deposits"] == 100000.0
    assert body["total_deductions"] == 0.0

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    resp = client.get("/api/v1/stats/overview", headers=superadmin_headers, params={"student_id": student["id"]})
    body = resp.json()
    # The lesson charge counts as a deduction, and its full reversal as a
    # deposit (new money "coming in") - neither should, since neither is
    # genuine/deliberate.
    assert body["total_deposits"] == 100000.0
    assert body["total_deductions"] == 33000.0
    assert body["total_teacher_payouts"] == 0.0


def test_teacher_balance_and_pending_scope_by_teacher_id(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers,
        teacher_phone="+998900950007", student_phone="+998900950008", deposit=0,
    )
    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )

    resp = client.get(
        "/api/v1/stats/overview", headers=superadmin_headers, params={"teacher_id": teacher["id"]}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_teacher_balance"] == 0.0
    assert body["total_teacher_pending"] == 13200.0
