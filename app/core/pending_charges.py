from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.models.lesson_collection_event import LessonCollectionEvent, LessonCollectionEventKind
from app.models.pending_charge import PendingCharge
from app.models.transaction import Transaction, TransactionType


def current_episode(db: Session, lesson_id: int, student_id: int):
    """(episode_id, is_open) for this lesson+student pair's most recent charge
    episode - episode_id is the id of the charge_time LessonCollectionEvent
    that opened it, is_open is False once a reversal event has closed it.
    (None, False) if this pair has never been charged.

    A lesson+student pair can be charged, reversed, and charged again any
    number of times over its life - each _apply_lesson_fee call starts a new
    episode, so callers must only ever act on the latest one.

    Falls back to a pre-ledger legacy signal (a deduction Transaction, with a
    NULL-episode_id reversal event as its close marker) when no charge_time
    event exists at all for this pair - that's the case for every charge made
    before this ledger existed, which must still be reversible after this
    ships. Everywhere else in this module already treats a NULL episode_id as
    "the one legacy episode", so this stays consistent with that."""
    episode_id = (
        db.query(func.max(LessonCollectionEvent.id))
        .filter(
            LessonCollectionEvent.lesson_id == lesson_id,
            LessonCollectionEvent.student_id == student_id,
            LessonCollectionEvent.kind == LessonCollectionEventKind.charge_time,
        )
        .scalar()
    )
    if episode_id is not None:
        was_reversed = (
            db.query(LessonCollectionEvent.id)
            .filter(
                LessonCollectionEvent.episode_id == episode_id,
                LessonCollectionEvent.kind == LessonCollectionEventKind.reversal,
            )
            .first()
            is not None
        )
        return episode_id, not was_reversed

    legacy_charged = (
        db.query(Transaction.id)
        .filter(
            Transaction.lesson_id == lesson_id,
            Transaction.student_id == student_id,
            Transaction.type == TransactionType.deduction,
        )
        .first()
        is not None
    )
    if not legacy_charged:
        return None, False
    legacy_was_reversed = (
        db.query(LessonCollectionEvent.id)
        .filter(
            LessonCollectionEvent.lesson_id == lesson_id,
            LessonCollectionEvent.student_id == student_id,
            LessonCollectionEvent.kind == LessonCollectionEventKind.reversal,
            LessonCollectionEvent.episode_id.is_(None),
        )
        .first()
        is not None
    )
    return None, not legacy_was_reversed


def open_episode_pairs_subquery(db: Session):
    """(lesson_id, student_id) pairs whose latest charge is still standing -
    the bulk, per-pair equivalent of `current_episode`'s `is_open`, for
    callers that need this for many pairs at once (e.g. a summary total)
    instead of one pair at a time.

    A pair is open when its most recent LessonCollectionEvent (by id, across
    every kind) is not a `reversal` - charge_time and settlement both leave a
    pair open, exactly like `current_episode` treats them. A pair with NO
    LessonCollectionEvent at all (a pre-ledger legacy charge nothing has ever
    touched since) is open too, by omission from this subquery - callers
    must treat "no match" as open, not closed, the same way `current_episode`
    defaults a legacy pair with no reversal event to open."""
    latest_event_sq = (
        db.query(
            LessonCollectionEvent.lesson_id.label("lesson_id"),
            LessonCollectionEvent.student_id.label("student_id"),
            func.max(LessonCollectionEvent.id).label("latest_event_id"),
        )
        .group_by(LessonCollectionEvent.lesson_id, LessonCollectionEvent.student_id)
        .subquery()
    )
    return (
        db.query(
            latest_event_sq.c.lesson_id.label("lesson_id"),
            latest_event_sq.c.student_id.label("student_id"),
        )
        .join(LessonCollectionEvent, LessonCollectionEvent.id == latest_event_sq.c.latest_event_id)
        .filter(LessonCollectionEvent.kind != LessonCollectionEventKind.reversal)
        .subquery()
    )


def settled_pending_subquery(db: Session):
    """Per (lesson_id, student_id, episode_id): how much of that episode's
    PendingCharge has been settled by a later deposit, and whether it was ever
    reversed. episode_id is NULL for pre-episode-tracking legacy rows (which
    only ever had a single episode per pair, by construction)."""
    return (
        db.query(
            LessonCollectionEvent.lesson_id.label("lesson_id"),
            LessonCollectionEvent.student_id.label("student_id"),
            LessonCollectionEvent.episode_id.label("episode_id"),
            func.sum(
                case(
                    (
                        LessonCollectionEvent.kind == LessonCollectionEventKind.settlement,
                        LessonCollectionEvent.amount,
                    ),
                    else_=0,
                )
            ).label("settled_amount"),
            func.max(
                case(
                    (LessonCollectionEvent.kind == LessonCollectionEventKind.reversal, 1),
                    else_=0,
                )
            ).label("was_reversed"),
        )
        .filter(LessonCollectionEvent.kind != LessonCollectionEventKind.charge_time)
        .group_by(
            LessonCollectionEvent.lesson_id,
            LessonCollectionEvent.student_id,
            LessonCollectionEvent.episode_id,
        )
        .subquery()
    )


def remaining_pending_expr(settled_subquery):
    """A PendingCharge row's live outstanding amount, derived instead of
    stored: PendingCharge.amount/teacher_share/resolved_at are never mutated
    after creation - every row is a permanent record of what was originally
    pending. A reversal always zeroes this out completely (the whole lesson
    fee was refunded), regardless of how much had been settled before that."""
    return case(
        (settled_subquery.c.was_reversed == 1, 0),
        else_=PendingCharge.amount - func.coalesce(settled_subquery.c.settled_amount, 0),
    )


def join_remaining_pending(query, settled_subquery):
    """Outer-joins `settled_subquery` onto a query that already selects
    PendingCharge, so `remaining_pending_expr(settled_subquery)` can be used in
    its filters/entities. Matches on episode_id when either side has one, and
    falls back to the bare (lesson_id, student_id) pair when both are NULL
    (pre-episode-tracking legacy rows, which only ever had one episode)."""
    return query.outerjoin(
        settled_subquery,
        and_(
            settled_subquery.c.lesson_id == PendingCharge.lesson_id,
            settled_subquery.c.student_id == PendingCharge.student_id,
            or_(
                and_(
                    settled_subquery.c.episode_id.isnot(None),
                    settled_subquery.c.episode_id == PendingCharge.episode_id,
                ),
                and_(
                    settled_subquery.c.episode_id.is_(None),
                    PendingCharge.episode_id.is_(None),
                ),
            ),
        ),
    )
