import enum

from sqlalchemy import Column, DateTime, Enum, ForeignKey, Integer, Numeric
from sqlalchemy.sql import func

from app.db.session import Base


class LessonCollectionEventKind(str, enum.Enum):
    charge_time = "charge_time"
    settlement = "settlement"
    reversal = "reversal"


class LessonCollectionEvent(Base):
    """Dated record of real cash movement tied to a lesson charge - unlike
    PendingCharge (which only tracks the current remaining balance), this is
    append-only so a date-ranged report can tell when money actually moved."""

    __tablename__ = "lesson_collection_events"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    lesson_id = Column(Integer, ForeignKey("lessons.id"), nullable=False, index=True)
    kind = Column(Enum(LessonCollectionEventKind), nullable=False)
    amount = Column(Numeric(14, 0), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    # Self-reference to the charge_time row that opened this event's episode -
    # NULL on a charge_time row itself (it defines the episode via its own id).
    # Lets a lesson+student pair be charged, reversed, and charged again
    # without two episodes' settlements/reversals being conflated.
    episode_id = Column(Integer, ForeignKey("lesson_collection_events.id"), nullable=True, index=True)
