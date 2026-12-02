import enum

from sqlalchemy import Boolean, Column, Integer, ForeignKey, Enum, Date, Numeric, Time, UniqueConstraint

from app.db.session import Base


class LessonStatus(str, enum.Enum):
    planned = "planned"
    completed = "completed"


class Lesson(Base):
    __tablename__ = "lessons"
    __table_args__ = (
        UniqueConstraint("group_id", "lesson_date", name="uq_lessons_group_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    group_id = Column(Integer, ForeignKey("groups.id"), nullable=False, index=True)
    lesson_date = Column(Date, nullable=False)
    start_time = Column(Time, nullable=True)
    end_time = Column(Time, nullable=True)
    status = Column(Enum(LessonStatus), default=LessonStatus.planned, nullable=False)
    reminder_sent = Column(Boolean, nullable=False, default=False)
    # Locked in the first time this lesson is ever charged (see _sync_lesson_charge) -
    # NULL until then. Keeps a later group.lesson_price change from silently
    # changing what a RE-charge (after a reversal) costs for a lesson that was
    # already billed at the old price.
    price = Column(Numeric(14, 0), nullable=True)
