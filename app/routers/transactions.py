from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, aliased

from app.core.deps import require_roles
from app.core.excel import xlsx_response
from app.core.pending_charges import (
    join_remaining_pending,
    open_episode_pairs_subquery,
    remaining_pending_expr,
    settled_pending_subquery,
)
from app.db.session import get_db
from app.models.group import Group
from app.models.lesson import Lesson
from app.models.lesson_collection_event import LessonCollectionEvent
from app.models.pending_charge import PendingCharge
from app.models.transaction import Transaction, TransactionType
from app.models.user import User, UserRole
from app.schemas.transaction import TransactionListItemOut, TransactionListOut

router = APIRouter(prefix="/api/v1/transactions", tags=["transactions"])


def _build_transactions_query(
    db: Session,
    current_user: User,
    student_id: Optional[int],
    created_by_id: Optional[int],
    group_id: Optional[int],
    type: Optional[TransactionType],
    date_from: Optional[datetime],
    date_to: Optional[datetime],
):
    StudentUser = aliased(User)
    ActorUser = aliased(User)

    query = (
        db.query(Transaction, StudentUser, ActorUser, Lesson, Group)
        .join(StudentUser, StudentUser.id == Transaction.student_id)
        .outerjoin(ActorUser, ActorUser.id == Transaction.created_by_id)
        .outerjoin(Lesson, Lesson.id == Transaction.lesson_id)
        .outerjoin(Group, Group.id == Lesson.group_id)
    )

    if current_user.role == UserRole.teacher:
        # A teacher sees deductions tied to their own groups, regardless of
        # who/what triggered them - group ownership, not personal authorship.
        query = query.filter(Group.teacher_id == current_user.id)
    elif created_by_id is not None:
        query = query.filter(Transaction.created_by_id == created_by_id)

    if student_id is not None:
        query = query.filter(Transaction.student_id == student_id)
    if group_id is not None:
        query = query.filter(Group.id == group_id)
    if type is not None:
        query = query.filter(Transaction.type == type)
    if date_from is not None:
        query = query.filter(Transaction.created_at >= date_from)
    if date_to is not None:
        query = query.filter(Transaction.created_at <= date_to)
    return query


def _build_collection_events_query(
    db: Session,
    current_user: User,
    student_id: Optional[int],
    group_id: Optional[int],
    date_from: Optional[datetime],
    date_to: Optional[datetime],
):
    query = (
        db.query(LessonCollectionEvent)
        .outerjoin(Lesson, Lesson.id == LessonCollectionEvent.lesson_id)
        .outerjoin(Group, Group.id == Lesson.group_id)
    )

    if current_user.role == UserRole.teacher:
        query = query.filter(Group.teacher_id == current_user.id)

    if student_id is not None:
        query = query.filter(LessonCollectionEvent.student_id == student_id)
    if group_id is not None:
        query = query.filter(Group.id == group_id)
    if date_from is not None:
        query = query.filter(LessonCollectionEvent.created_at >= date_from)
    if date_to is not None:
        query = query.filter(LessonCollectionEvent.created_at <= date_to)
    return query


@router.get("", response_model=TransactionListOut)
def list_transactions(
    student_id: Optional[int] = Query(default=None),
    created_by_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    type: Optional[TransactionType] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_roles(UserRole.superadmin, UserRole.admin, UserRole.teacher)
    ),
):
    query = _build_transactions_query(
        db, current_user, student_id, created_by_id, group_id, type, date_from, date_to
    )

    total = query.count()
    # Excludes a deposit tied to a lesson (lesson_id set) - that's always the
    # refund _reverse_lesson_fee posts when an attendance correction reverses
    # an already-charged lesson, never a genuine new top-up (which never sets
    # lesson_id). Counting it here would show money "coming in" that's really
    # just the system undoing its own earlier charge.
    total_deposits = (
        query.filter(Transaction.type == TransactionType.deposit, Transaction.lesson_id.is_(None))
        .with_entities(func.sum(Transaction.amount))
        .scalar()
        or 0.0
    )
    # A lesson+student pair charged, reversed, and recharged has TWO deduction
    # rows (the original, dead one and the live recharge) sharing the same
    # (lesson_id, student_id) - summing every deduction row would double-count
    # the dead one even though its matching refund is already excluded above.
    # Only the pair's LATEST deduction counts, and only while that pair is
    # still open (not reversed with nothing recharged after it) - a manual
    # withdrawal (lesson_id is None) is never part of a charge/reversal cycle,
    # so it always counts in full.
    latest_deduction_sq = (
        db.query(
            Transaction.lesson_id.label("lesson_id"),
            Transaction.student_id.label("student_id"),
            func.max(Transaction.id).label("latest_deduction_id"),
        )
        .filter(Transaction.type == TransactionType.deduction, Transaction.lesson_id.isnot(None))
        .group_by(Transaction.lesson_id, Transaction.student_id)
        .subquery()
    )
    open_pairs_sq = open_episode_pairs_subquery(db)
    total_deductions = abs(
        query.filter(Transaction.type == TransactionType.deduction)
        .outerjoin(
            latest_deduction_sq,
            and_(
                latest_deduction_sq.c.lesson_id == Transaction.lesson_id,
                latest_deduction_sq.c.student_id == Transaction.student_id,
            ),
        )
        .outerjoin(
            open_pairs_sq,
            and_(
                open_pairs_sq.c.lesson_id == Transaction.lesson_id,
                open_pairs_sq.c.student_id == Transaction.student_id,
            ),
        )
        .filter(
            or_(
                Transaction.lesson_id.is_(None),
                and_(
                    Transaction.id == latest_deduction_sq.c.latest_deduction_id,
                    or_(
                        open_pairs_sq.c.lesson_id.isnot(None),
                        ~db.query(LessonCollectionEvent.id)
                        .filter(
                            LessonCollectionEvent.lesson_id == Transaction.lesson_id,
                            LessonCollectionEvent.student_id == Transaction.student_id,
                        )
                        .exists(),
                    ),
                ),
            )
        )
        .with_entities(func.sum(Transaction.amount))
        .scalar()
        or 0.0
    )
    # Of total_deductions, how much is still uncollected (student balance couldn't
    # cover it at charge time) - joins each deduction to its lesson+student's
    # PendingCharge, if any, and sums its live derived remaining amount. A manual
    # withdrawal (lesson_id is None) never matches, so it's correctly never
    # counted as "pending".
    #
    # The join below only matches on (lesson_id, student_id), not episode - a
    # pair charged, reversed, and recharged has TWO deduction Transactions and
    # TWO PendingCharge rows sharing that same (lesson_id, student_id), so it
    # fans out to both combinations. .distinct() on (id, remaining) collapses
    # that back down to one row per PendingCharge before summing, so the same
    # episode's remaining amount is never added in twice.
    settled_sq = settled_pending_subquery(db)
    remaining_expr = remaining_pending_expr(settled_sq)
    pending_rows = (
        join_remaining_pending(
            query.filter(Transaction.type == TransactionType.deduction).join(
                PendingCharge,
                and_(
                    PendingCharge.lesson_id == Transaction.lesson_id,
                    PendingCharge.student_id == Transaction.student_id,
                ),
            ),
            settled_sq,
        )
        .filter(remaining_expr > 0)
        .with_entities(PendingCharge.id, remaining_expr.label("remaining"))
        .distinct()
        .subquery()
    )
    total_pending = db.query(func.sum(pending_rows.c.remaining)).scalar() or 0.0
    # Real cash collected in this window, independent of when the underlying
    # charge was created - see LessonCollectionEvent for why this can't be
    # derived from total_deductions/total_pending alone. A manual withdrawal
    # (lesson_id is None) never goes through the lesson-charging/settlement
    # code paths that log a LessonCollectionEvent, but it's always fully "real"
    # money the instant it happens (it's capped at the student's balance, so
    # there's no pending concept for it) - counted here directly instead.
    total_manual_withdrawals = abs(
        float(
            query.filter(Transaction.type == TransactionType.deduction, Transaction.lesson_id.is_(None))
            .with_entities(func.sum(Transaction.amount))
            .scalar()
            or 0.0
        )
    )
    total_collected = (
        float(
            _build_collection_events_query(db, current_user, student_id, group_id, date_from, date_to)
            .with_entities(func.sum(LessonCollectionEvent.amount))
            .scalar()
            or 0.0
        )
        + total_manual_withdrawals
    )

    rows = (
        query.order_by(Transaction.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    items = [
        TransactionListItemOut(
            id=t.id,
            student_id=t.student_id,
            student_name=student.full_name,
            amount=t.amount,
            type=t.type,
            comment=t.comment,
            created_at=t.created_at,
            created_by_id=t.created_by_id,
            created_by_name=actor.full_name if actor else None,
            group_id=group.id if group else None,
            group_name=group.name if group else None,
            lesson_date=lesson.lesson_date if lesson else None,
        )
        for t, student, actor, lesson, group in rows
    ]
    return TransactionListOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_deposits=total_deposits,
        total_deductions=total_deductions,
        total_pending=total_pending,
        total_collected=total_collected,
    )


TRANSACTION_TYPE_LABELS = {TransactionType.deposit: "Kirim", TransactionType.deduction: "Chiqim"}


@router.get("/export")
def export_transactions(
    student_id: Optional[int] = Query(default=None),
    created_by_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    type: Optional[TransactionType] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_roles(UserRole.superadmin, UserRole.admin, UserRole.teacher)
    ),
):
    query = _build_transactions_query(
        db, current_user, student_id, created_by_id, group_id, type, date_from, date_to
    )
    rows = query.order_by(Transaction.created_at.desc()).all()
    xlsx_rows = [
        [
            t.created_at,
            student.full_name,
            TRANSACTION_TYPE_LABELS.get(t.type, t.type.value),
            t.amount,
            group.name if group else "",
            lesson.lesson_date if lesson else None,
            actor.full_name if actor else "",
            t.comment or "",
        ]
        for t, student, actor, lesson, group in rows
    ]
    return xlsx_response(
        "tranzaksiyalar.xlsx",
        ["Sana", "O'quvchi", "Turi", "Summa", "Guruh", "Dars sanasi", "Kim kiritdi", "Izoh"],
        xlsx_rows,
    )
