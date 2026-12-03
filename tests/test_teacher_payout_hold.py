from datetime import datetime, timedelta, timezone

from app.models.attendance import Attendance
from app.models.lesson import Lesson
from app.models.user import User
from tests.conftest import (
    add_student_to_group,
    auth_headers,
    login,
    make_group,
    make_lesson,
    make_staff,
    make_student,
    make_subject,
)


def _balance(db_session, user_id: int) -> float:
    db_session.expire_all()
    return db_session.get(User, user_id).balance


def _earn_from_a_lesson(client, superadmin_headers, admin_headers, db_session, *, teacher_phone, student_phone, lesson_price=50000, teacher_percentage=40):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone=teacher_phone, teacher_percentage=teacher_percentage
    )
    subject = make_subject(client, admin_headers, "Payout-Hold-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=lesson_price
    )
    student = make_student(client, admin_headers, phone=student_phone)
    client.post(
        f"/api/v1/students/{student['id']}/deposit",
        headers=admin_headers,
        json={"amount": 500000},
    )
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text
    return teacher, lesson, student


def _backdate_attendance(db_session, *, lesson_id: int, student_id: int, hours_ago: float) -> None:
    db_session.expire_all()
    attendance = (
        db_session.query(Attendance)
        .filter(Attendance.lesson_id == lesson_id, Attendance.student_id == student_id)
        .one()
    )
    attendance.created_at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    db_session.commit()


def test_recent_lesson_earning_is_held_from_payout(client, superadmin_headers, admin_headers, db_session):
    teacher, lesson, student = _earn_from_a_lesson(
        client, superadmin_headers, admin_headers, db_session,
        teacher_phone="+998900700001", student_phone="+998900700002",
    )
    assert _balance(db_session, teacher["id"]) == 20000.0

    resp = client.post(
        f"/api/v1/teachers/{teacher['id']}/payout",
        headers=admin_headers,
        json={"amount": 20000},
    )
    assert resp.status_code == 400, resp.text
    assert _balance(db_session, teacher["id"]) == 20000.0


def test_earning_becomes_payable_after_edit_window_closes(client, superadmin_headers, admin_headers, db_session):
    teacher, lesson, student = _earn_from_a_lesson(
        client, superadmin_headers, admin_headers, db_session,
        teacher_phone="+998900700003", student_phone="+998900700004",
    )
    _backdate_attendance(db_session, lesson_id=lesson["id"], student_id=student["id"], hours_ago=49)

    resp = client.post(
        f"/api/v1/teachers/{teacher['id']}/payout",
        headers=admin_headers,
        json={"amount": 20000},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, teacher["id"]) == 0.0


def test_only_the_still_held_portion_of_a_mixed_balance_is_blocked(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone="+998900700005", teacher_percentage=40
    )
    subject = make_subject(client, admin_headers, "Payout-Hold-Mixed")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000
    )
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    old_student = make_student(client, admin_headers, phone="+998900700006")
    client.post(f"/api/v1/students/{old_student['id']}/deposit", headers=admin_headers, json={"amount": 500000})
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=old_student["id"])
    old_lesson = make_lesson(client, admin_headers, group_id=group["id"], lesson_date="2026-10-09")
    client.post(
        f"/api/v1/lessons/{old_lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": old_student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    _backdate_attendance(db_session, lesson_id=old_lesson["id"], student_id=old_student["id"], hours_ago=49)

    new_student = make_student(client, admin_headers, phone="+998900700007")
    client.post(f"/api/v1/students/{new_student['id']}/deposit", headers=admin_headers, json={"amount": 500000})
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=new_student["id"])
    new_lesson = make_lesson(client, admin_headers, group_id=group["id"], lesson_date="2026-10-10")
    client.post(
        f"/api/v1/lessons/{new_lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": new_student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )

    assert _balance(db_session, teacher["id"]) == 40000.0

    resp = client.post(
        f"/api/v1/teachers/{teacher['id']}/payout",
        headers=admin_headers,
        json={"amount": 40000},
    )
    assert resp.status_code == 400, resp.text

    resp = client.post(
        f"/api/v1/teachers/{teacher['id']}/payout",
        headers=admin_headers,
        json={"amount": 20000},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, teacher["id"]) == 20000.0
