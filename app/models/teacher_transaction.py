import enum

from sqlalchemy import Column, Integer, String, Numeric, ForeignKey, Enum, DateTime
from sqlalchemy.sql import func

from app.db.session import Base


class TeacherTransactionType(str, enum.Enum):
    lesson_earning = "lesson_earning"
    payout = "payout"


class TeacherTransaction(Base):
    __tablename__ = "teacher_transactions"

    id = Column(Integer, primary_key=True, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    lesson_id = Column(Integer, ForeignKey("lessons.id"), nullable=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    amount = Column(Numeric(14, 0), nullable=False)
    type = Column(Enum(TeacherTransactionType), nullable=False)
    comment = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    reversed_at = Column(DateTime(timezone=True), nullable=True)
    # The charge_time LessonCollectionEvent of the episode this earning/clawback
    # belongs to - see PendingCharge.episode_id.
    episode_id = Column(Integer, ForeignKey("lesson_collection_events.id"), nullable=True, index=True)
