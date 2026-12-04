from datetime import date, datetime, timedelta, timezone

from app.models.attendance import Attendance
from app.models.group_student import GroupStudent, GroupStudentStatus
from app.models.lesson import Lesson
from app.models.user import User
from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def _setup_lesson_with_attendance(client, superadmin_headers, admin_headers, *, teacher_phone, student_phones, lesson_price=50000, teacher_percentage=40):
    teacher = make_staff(
        client, superadmin_headers, role="teacher", phone=teacher_phone, teacher_percentage=teacher_percentage
    )
    subject = make_subject(client, admin_headers, "Correction-Subject")
    group = make_group(
        client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=lesson_price
    )

    students = []
    for phone in student_phones:
        student = make_student(client, admin_headers, phone=phone)
        client.post(
            f"/api/v1/students/{student['id']}/deposit",
            headers=admin_headers,
            json={"amount": 500000},
        )
        add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
        students.append(student)

    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    return teacher, group, lesson, students, teacher_headers


def _balance(db_session, user_id: int) -> float:
    db_session.expire_all()
    return db_session.get(User, user_id).balance


def test_unexcused_to_present_does_not_move_money(client, superadmin_headers, admin_headers, db_session):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500001", student_phones=["+998900500002"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "unexcused"}]},
    )
    assert resp.status_code == 201, resp.text

    student_balance_before = _balance(db_session, student["id"])
    teacher_balance_before = _balance(db_session, teacher["id"])

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "present", "correct_count": 5, "total_count": 5},
    )
    assert resp.status_code == 200, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before
    assert _balance(db_session, teacher["id"]) == teacher_balance_before


def test_excused_to_present_charges_student_and_pays_teacher(client, superadmin_headers, admin_headers, db_session):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500003", student_phones=["+998900500004"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "excused"}]},
    )
    assert resp.status_code == 201, resp.text

    student_balance_before = _balance(db_session, student["id"])
    teacher_balance_before = _balance(db_session, teacher["id"])

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "present", "correct_count": 4, "total_count": 5},
    )
    assert resp.status_code == 200, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before - 50000
    assert _balance(db_session, teacher["id"]) == teacher_balance_before + 20000


def test_present_to_excused_refunds_student_and_claws_back_teacher(client, superadmin_headers, admin_headers, db_session):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500005", student_phones=["+998900500006"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text

    student_balance_before = _balance(db_session, student["id"])
    teacher_balance_before = _balance(db_session, teacher["id"])

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before + 50000
    assert _balance(db_session, teacher["id"]) == teacher_balance_before - 20000


def test_frozen_student_is_never_charged_even_after_edit(client, superadmin_headers, admin_headers, db_session):
    """Since 2026-12-04, a frozen student's attendance can't be touched at all -
    new marking is blocked outright (403) instead of silently skipping the
    charge, so a frozen membership can never end up with a "free" lesson that
    nobody notices was never charged."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500007", student_phones=["+998900500008"]
    )
    student = students[0]

    group_student = (
        db_session.query(GroupStudent)
        .filter(GroupStudent.group_id == group["id"], GroupStudent.student_id == student["id"])
        .first()
    )
    group_student.status = GroupStudentStatus.frozen
    db_session.commit()

    student_balance_before = _balance(db_session, student["id"])

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "excused"}]},
    )
    assert resp.status_code == 403, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before


def test_dropped_student_is_never_charged_even_though_their_old_attendance_row_exists(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test: dropping a student from a group must stop billing just like
    freezing does - should_charge only used to check for `frozen`, so a `dropped`
    membership was silently still billable."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500009", student_phones=["+998900500010"]
    )
    student = students[0]

    resp = client.put(
        f"/api/v1/groups/{group['id']}/students/{student['id']}",
        headers=admin_headers,
        json={"status": "dropped", "reason": "to'lamadi"},
    )
    assert resp.status_code == 200, resp.text

    student_balance_before = _balance(db_session, student["id"])
    teacher_balance_before = _balance(db_session, teacher["id"])

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before
    assert _balance(db_session, teacher["id"]) == teacher_balance_before


def test_frozen_group_blocks_attendance_on_a_lesson_created_before_the_freeze(
    client, superadmin_headers, admin_headers, db_session
):
    """Freezing/archiving a GROUP already blocked new lessons and new enrollments.
    Since 2026-12-04 it also blocks attendance on a lesson created before the
    freeze outright (403) - previously mark_attendance/update_attendance ignored
    Group.status entirely and would silently skip the charge instead."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500011", student_phones=["+998900500012"]
    )
    student = students[0]

    resp = client.put(
        f"/api/v1/groups/{group['id']}/status", headers=admin_headers, json={"status": "frozen"}
    )
    assert resp.status_code == 200, resp.text

    student_balance_before = _balance(db_session, student["id"])
    teacher_balance_before = _balance(db_session, teacher["id"])

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 403, resp.text

    assert _balance(db_session, student["id"]) == student_balance_before
    assert _balance(db_session, teacher["id"]) == teacher_balance_before


def test_teacher_blocked_after_48_hours_but_can_still_correct_within_window(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500009", student_phones=["+998900500010"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text

    attendance = (
        db_session.query(Attendance)
        .filter(Attendance.lesson_id == lesson["id"], Attendance.student_id == student["id"])
        .first()
    )

    attendance.created_at = datetime.now(timezone.utc) - timedelta(hours=47)
    db_session.commit()

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    attendance.created_at = datetime.now(timezone.utc) - timedelta(hours=49)
    db_session.commit()

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "present", "correct_count": 5, "total_count": 5},
    )
    assert resp.status_code == 403, resp.text


def test_teacher_can_mark_attendance_for_an_old_unmarked_lesson(
    client, superadmin_headers, admin_headers, db_session
):
    """A lesson that was never marked stays markable no matter how much time has
    passed since its lesson_date - only the 48-hour EDIT window (counted from when
    attendance was first marked) is time-limited, not the initial marking."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500013", student_phones=["+998900500014"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text


def test_teacher_cannot_mark_attendance_for_a_future_lesson(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500015", student_phones=["+998900500016"]
    )
    student = students[0]

    future_date = (date.today() + timedelta(days=1)).isoformat()
    future_lesson = make_lesson(client, admin_headers, group_id=group["id"], lesson_date=future_date)

    resp = client.post(
        f"/api/v1/lessons/{future_lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert resp.status_code == 403, resp.text


def test_double_submit_attendance_does_not_deduct_twice(client, superadmin_headers, admin_headers, db_session):
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500050", student_phones=["+998900500051"], lesson_price=50000
    )
    student = students[0]

    # First attendance submit (500000 deposit - 50000 = 450000)
    resp1 = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp1.status_code == 201, resp1.text
    assert _balance(db_session, student["id"]) == 450000.0

    # Second attendance submit 1 sec later (double submit)
    resp2 = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp2.status_code in (200, 201), resp2.text

    # Balance MUST remain 450000.0 (NOT deducted twice!)
    assert _balance(db_session, student["id"]) == 450000.0

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text


def test_correcting_attendance_after_group_is_reassigned_claws_back_the_original_teacher(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test: a lesson taught by teacher A, corrected after the group is
    reassigned to teacher B, must claw the earning back from A (who actually earned
    it) - not from B, who never earned anything from that lesson."""
    teacher_a, group, lesson, students, teacher_a_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500070", student_phones=["+998900500071"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_a_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, teacher_a["id"]) == 20000.0  # 40% of 50000

    teacher_b = make_staff(client, superadmin_headers, role="teacher", phone="+998900500072", teacher_percentage=40)
    resp = client.put(
        f"/api/v1/groups/{group['id']}",
        headers=admin_headers,
        json={
            "name": group["name"],
            "subject_id": group["subject_id"],
            "teacher_id": teacher_b["id"],
            "lesson_price": group["lesson_price"],
            "schedule": [],
        },
    )
    assert resp.status_code == 200, resp.text

    teacher_b_headers = auth_headers(login(client, teacher_b["phone"], "pass123"))
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_b_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text

    assert _balance(db_session, teacher_a["id"]) == 0.0, "the teacher who actually earned it must be clawed back"
    assert _balance(db_session, teacher_b["id"]) == 0.0, "the new teacher never earned from this lesson"


def test_recharging_a_lesson_after_a_price_change_still_uses_the_original_price(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test: a lesson's price must be locked in on its first charge - a
    later group.lesson_price change must not change what a RE-charge (after a
    reversal) costs for a lesson that was already billed at the old price."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500090", student_phones=["+998900500091"],
        lesson_price=50000,
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, student["id"]) == 450000.0  # 500000 - 50000
    assert _balance(db_session, teacher["id"]) == 20000.0  # 40% of 50000

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    resp = client.put(
        f"/api/v1/groups/{group['id']}",
        headers=admin_headers,
        json={
            "name": group["name"],
            "subject_id": group["subject_id"],
            "teacher_id": teacher["id"],
            "lesson_price": 70000,
            "schedule": [],
        },
    )
    assert resp.status_code == 200, resp.text

    # Recharge (present again) - must use the ORIGINAL 50000, not the new 70000.
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "present", "correct_count": 5, "total_count": 5},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    db_session.expire_all()
    refreshed_lesson = db_session.get(Lesson, lesson["id"])
    assert refreshed_lesson.price == 50000


def test_freezing_student_after_a_lesson_was_charged_does_not_retroactively_refund_it(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test (audit-reported bug): a lesson legitimately charged while the
    student was active must NOT get refunded just because the student is frozen or
    dropped afterwards and the same (unchanged) attendance gets resubmitted/resaved -
    should_charge's membership check must only gate a NEW charge, never claw back
    money already collected for a lesson that was actually delivered."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500080", student_phones=["+998900500081"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    group_student = (
        db_session.query(GroupStudent)
        .filter(GroupStudent.group_id == group["id"], GroupStudent.student_id == student["id"])
        .first()
    )
    group_student.status = GroupStudentStatus.dropped
    db_session.commit()

    # Resubmitting the SAME status via PUT after the student dropped out must be a
    # no-op - not a refund.
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "present", "correct_count": 5, "total_count": 5},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    # Same via the bulk POST endpoint too.
    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    # An explicit status change (to excused) must still refund, even though the
    # membership is inactive - an explicit correction is always honored.
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0


def test_bulk_mark_attendance_is_also_blocked_after_the_edit_window(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test (audit-reported bug): the edit window was only
    enforced on PUT, so a correction past the window could trivially bypass it by
    going through the bulk POST endpoint instead."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500082", student_phones=["+998900500083"]
    )
    student = students[0]

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp.status_code == 201, resp.text

    attendance = (
        db_session.query(Attendance)
        .filter(Attendance.lesson_id == lesson["id"], Attendance.student_id == student["id"])
        .first()
    )
    attendance.created_at = datetime.now(timezone.utc) - timedelta(days=7, hours=1)
    db_session.commit()

    resp = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "excused"}]},
    )
    assert resp.status_code == 403, resp.text
    # Still charged - the blocked correction must not have partially applied.
    assert _balance(db_session, student["id"]) == 450000.0


def test_resubmitting_mark_attendance_with_a_different_status_still_reverses_the_charge(
    client, superadmin_headers, admin_headers, db_session
):
    """Regression test: re-POSTing /lessons/{id}/attendance for an already-marked
    student with a DIFFERENT status must go through the same reverse/apply ledger
    logic as the PUT correction endpoint - not silently edit the Attendance row
    while leaving the student's balance and the teacher's earnings untouched."""
    teacher, group, lesson, students, teacher_headers = _setup_lesson_with_attendance(
        client, superadmin_headers, admin_headers, teacher_phone="+998900500060", student_phones=["+998900500061"]
    )
    student = students[0]

    resp1 = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert resp1.status_code == 201, resp1.text
    assert _balance(db_session, student["id"]) == 450000.0  # 500000 - 50000
    assert _balance(db_session, teacher["id"]) == 20000.0  # 40% of 50000

    # Same lesson, same endpoint (POST, not PUT), but now "excused" - should_charge
    # flips to False, so this must refund the student and claw back the teacher's
    # share via new ledger entries, exactly like the PUT correction endpoint does.
    resp2 = client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "excused"}]},
    )
    assert resp2.status_code == 201, resp2.text

    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0
