from datetime import date, datetime, timedelta
from unittest.mock import patch

from app.core.lesson_reminders import check_upcoming_lessons
from app.models.group import Group, GroupStatus
from app.models.lesson import Lesson, LessonStatus
from app.models.user import User
from tests.conftest import make_group, make_staff, make_subject


def _make_lesson(db_session, *, group_id: int, start_time, lesson_date=None, status=LessonStatus.planned):
    lesson = Lesson(
        group_id=group_id,
        lesson_date=lesson_date or date.today(),
        start_time=start_time,
        status=status,
    )
    db_session.add(lesson)
    db_session.commit()
    db_session.refresh(lesson)
    return lesson


def _set_telegram(db_session, user_id: int, chat_id: str = "12345"):
    user = db_session.get(User, user_id)
    user.telegram_chat_id = chat_id
    db_session.commit()


def test_sends_reminder_once_under_15_minutes_remain(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600001")
    subject = make_subject(client, admin_headers, "Reminder-Subject")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])
    _set_telegram(db_session, teacher["id"])

    start_time = (datetime.now() + timedelta(minutes=10)).time().replace(microsecond=0)
    lesson = _make_lesson(db_session, group_id=group["id"], start_time=start_time)

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_called_once()
    assert mocked_send.call_args[0][0] == "12345"
    db_session.refresh(lesson)
    assert lesson.reminder_sent is True


def test_does_not_resend_once_marked(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600002")
    subject = make_subject(client, admin_headers, "Reminder-Subject-2")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])
    _set_telegram(db_session, teacher["id"])

    start_time = (datetime.now() + timedelta(minutes=10)).time().replace(microsecond=0)
    lesson = _make_lesson(db_session, group_id=group["id"], start_time=start_time)
    lesson.reminder_sent = True
    db_session.commit()

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_not_called()


def test_ignores_lesson_more_than_15_minutes_away(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600003")
    subject = make_subject(client, admin_headers, "Reminder-Subject-3")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])
    _set_telegram(db_session, teacher["id"])

    start_time = (datetime.now() + timedelta(minutes=16)).time().replace(microsecond=0)
    _make_lesson(db_session, group_id=group["id"], start_time=start_time)

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_not_called()


def test_ignores_lesson_that_already_started(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600006")
    subject = make_subject(client, admin_headers, "Reminder-Subject-6")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])
    _set_telegram(db_session, teacher["id"])

    start_time = (datetime.now() - timedelta(minutes=5)).time().replace(microsecond=0)
    _make_lesson(db_session, group_id=group["id"], start_time=start_time)

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_not_called()


def test_ignores_frozen_group(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600004")
    subject = make_subject(client, admin_headers, "Reminder-Subject-4")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])
    _set_telegram(db_session, teacher["id"])

    group_row = db_session.get(Group, group["id"])
    group_row.status = GroupStatus.frozen
    db_session.commit()

    start_time = (datetime.now() + timedelta(minutes=10)).time().replace(microsecond=0)
    _make_lesson(db_session, group_id=group["id"], start_time=start_time)

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_not_called()


def test_marks_sent_even_without_telegram_linked(client, superadmin_headers, admin_headers, db_session):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900600005")
    subject = make_subject(client, admin_headers, "Reminder-Subject-5")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"])

    start_time = (datetime.now() + timedelta(minutes=10)).time().replace(microsecond=0)
    lesson = _make_lesson(db_session, group_id=group["id"], start_time=start_time)

    with patch("app.core.lesson_reminders.send_telegram_message") as mocked_send:
        check_upcoming_lessons(db_session)

    mocked_send.assert_not_called()
    db_session.refresh(lesson)
    assert lesson.reminder_sent is True
