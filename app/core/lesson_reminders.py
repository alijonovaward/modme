import asyncio
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.telegram import send_telegram_message
from app.db.session import SessionLocal
from app.models.group import Group, GroupStatus
from app.models.lesson import Lesson, LessonStatus
from app.models.user import User

UPCOMING_LESSON_CHECK_INTERVAL_SECONDS = 60
UPCOMING_LESSON_REMINDER_THRESHOLD = timedelta(minutes=15)


def check_upcoming_lessons(db: Session) -> None:
    """Sends a one-off Telegram reminder to each teacher as soon as their lesson
    has under 15 minutes left to start. Pure DB-session-in, no session lifecycle -
    kept separate from _run_upcoming_lessons_check so it's directly testable
    against a test session."""
    now = datetime.now()
    rows = (
        db.query(Lesson, Group, User)
        .join(Group, Group.id == Lesson.group_id)
        .join(User, User.id == Group.teacher_id)
        .filter(
            Lesson.lesson_date == now.date(),
            Lesson.status == LessonStatus.planned,
            Lesson.start_time.isnot(None),
            Lesson.reminder_sent.isnot(True),
            Group.status == GroupStatus.active,
        )
        .all()
    )
    for lesson, group, teacher in rows:
        remaining = datetime.combine(lesson.lesson_date, lesson.start_time) - now
        if not (timedelta(0) < remaining <= UPCOMING_LESSON_REMINDER_THRESHOLD):
            continue

        # Atomically claim this lesson before sending anything - if another worker
        # already flipped reminder_sent first, this UPDATE matches 0 rows and we
        # skip, instead of both workers reading "not sent yet" and double-sending.
        claimed = (
            db.query(Lesson)
            .filter(Lesson.id == lesson.id, Lesson.reminder_sent.isnot(True))
            .update({"reminder_sent": True}, synchronize_session=False)
        )
        db.commit()
        if not claimed:
            continue

        if teacher.telegram_chat_id:
            send_telegram_message(
                teacher.telegram_chat_id,
                f"⏰ {group.name} guruhi darsi {lesson.start_time.strftime('%H:%M')}da "
                "boshlanadi — 15 daqiqadan kam vaqt qoldi.",
            )


def _run_upcoming_lessons_check() -> None:
    db = SessionLocal()
    try:
        check_upcoming_lessons(db)
    finally:
        db.close()


async def upcoming_lesson_reminder_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_run_upcoming_lessons_check)
        except Exception as exc:  # pragma: no cover - best-effort background job
            print(f"[lesson_reminders] upcoming_lesson_reminder_loop error: {exc}")
        await asyncio.sleep(UPCOMING_LESSON_CHECK_INTERVAL_SECONDS)
