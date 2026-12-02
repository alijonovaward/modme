from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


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
