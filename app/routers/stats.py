from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.deps import require_roles
from app.core.money import ZERO, round_som, to_decimal
from app.core.pending_charges import (
    join_remaining_pending,
    remaining_pending_expr,
    settled_pending_subquery,
)
from app.db.session import get_db
from app.models.group import Group
from app.models.group_student import GroupStudent
from app.models.lesson import Lesson
from app.models.lesson_collection_event import LessonCollectionEvent
from app.models.pending_charge import PendingCharge
from app.models.teacher_transaction import TeacherTransaction, TeacherTransactionType
from app.models.transaction import Transaction, TransactionType
from app.models.user import User, UserRole
from app.schemas.stats import (
    ReconciliationMismatchOut,
    ReconciliationReportOut,
    StatsOverviewOut,
)

router = APIRouter(prefix="/api/v1/stats", tags=["stats"])


def _compute_stats_overview(
    db: Session,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    group_id: Optional[int] = None,
    teacher_id: Optional[int] = None,
    student_id: Optional[int] = None,
) -> StatsOverviewOut:
    def _sum(query) -> float:
        result = query.scalar()
        return float(result) if result is not None else 0.0

    # Transaction has no direct teacher_id, so both group_id and teacher_id
    # filters require joining through Lesson (-> Group for teacher_id).
    tx_needs_lesson_join = group_id is not None or teacher_id is not None

    tx_base = db.query(func.sum(Transaction.amount))
    if tx_needs_lesson_join:
        tx_base = tx_base.join(Lesson, Lesson.id == Transaction.lesson_id)
    if date_from is not None:
        tx_base = tx_base.filter(Transaction.created_at >= date_from)
    if date_to is not None:
        tx_base = tx_base.filter(Transaction.created_at <= date_to)
    if group_id is not None:
        tx_base = tx_base.filter(Lesson.group_id == group_id)
    if teacher_id is not None:
        tx_base = tx_base.join(Group, Group.id == Lesson.group_id).filter(
            Group.teacher_id == teacher_id
        )
    if student_id is not None:
        tx_base = tx_base.filter(Transaction.student_id == student_id)

    # Only a genuine new top-up ever has lesson_id NULL on a deposit - the
    # refund _reverse_lesson_fee posts when reversing a charge always has
    # lesson_id set, and it's not new money coming in, just the system
    # undoing its own earlier charge.
    total_deposits = _sum(
        tx_base.filter(Transaction.type == TransactionType.deposit, Transaction.lesson_id.is_(None))
    )
    # Only a genuine lesson charge has lesson_id set on a deduction - a manual
    # withdrawal (cash handed back to a student) is a different kind of event
    # entirely and must not count as "deducted for lessons".
    total_deductions = abs(
        _sum(
            tx_base.filter(
                Transaction.type == TransactionType.deduction, Transaction.lesson_id.isnot(None)
            )
        )
    )

    # TeacherTransaction already has teacher_id and student_id directly, so
    # only group_id (via Lesson) requires a join here.
    tt_base = db.query(func.sum(TeacherTransaction.amount))
    if group_id is not None:
        tt_base = tt_base.join(Lesson, Lesson.id == TeacherTransaction.lesson_id).filter(
            Lesson.group_id == group_id
        )
    if date_from is not None:
        tt_base = tt_base.filter(TeacherTransaction.created_at >= date_from)
    if date_to is not None:
        tt_base = tt_base.filter(TeacherTransaction.created_at <= date_to)
    if teacher_id is not None:
        tt_base = tt_base.filter(TeacherTransaction.teacher_id == teacher_id)
    if student_id is not None:
        tt_base = tt_base.filter(TeacherTransaction.student_id == student_id)

    total_teacher_earnings = _sum(
        tt_base.filter(TeacherTransaction.type == TeacherTransactionType.lesson_earning)
    )
    # Only a genuine manual payout (or the reversal of a mistaken one) ever has
    # lesson_id NULL - the attendance-correction clawback always has lesson_id
    # set, and it's not money paid out, just an earlier credit being undone.
    total_teacher_payouts = abs(
        _sum(
            tt_base.filter(
                TeacherTransaction.type == TeacherTransactionType.payout,
                TeacherTransaction.lesson_id.is_(None),
            )
        )
    )

    # --- Real-time snapshot below: a current state, not a dated event, so
    # date_from/date_to never apply here - only the group/teacher/student
    # scope narrows it.

    student_ids_sq = None
    teacher_ids_sq = None
    if group_id is not None:
        student_ids_sq = (
            db.query(GroupStudent.student_id).filter(GroupStudent.group_id == group_id).distinct()
        )
        group = db.get(Group, group_id)
        teacher_ids_for_group = [group.teacher_id] if group else []
    elif teacher_id is not None:
        student_ids_sq = (
            db.query(GroupStudent.student_id)
            .join(Group, Group.id == GroupStudent.group_id)
            .filter(Group.teacher_id == teacher_id)
            .distinct()
        )
    if student_id is not None:
        teacher_ids_sq = (
            db.query(Group.teacher_id)
            .join(GroupStudent, GroupStudent.group_id == Group.id)
            .filter(GroupStudent.student_id == student_id)
            .distinct()
        )

    balance_query = db.query(func.sum(User.balance)).filter(User.role == UserRole.student)
    if student_id is not None:
        balance_query = balance_query.filter(User.id == student_id)
    elif student_ids_sq is not None:
        balance_query = balance_query.filter(User.id.in_(student_ids_sq))
    total_student_balance = _sum(balance_query)

    teacher_balance_query = db.query(func.sum(User.balance)).filter(User.role == UserRole.teacher)
    if teacher_id is not None:
        teacher_balance_query = teacher_balance_query.filter(User.id == teacher_id)
    elif group_id is not None:
        teacher_balance_query = teacher_balance_query.filter(User.id.in_(teacher_ids_for_group))
    elif teacher_ids_sq is not None:
        teacher_balance_query = teacher_balance_query.filter(User.id.in_(teacher_ids_sq))
    total_teacher_balance = _sum(teacher_balance_query)

    # Every lesson+student pair's still-uncollected remainder, and the slice of
    # it that belongs to the teacher as commission once it's eventually paid -
    # same derivation as _pending_commission_for/get_student_pending_charges.
    settled_sq = settled_pending_subquery(db)
    remaining_expr = remaining_pending_expr(settled_sq)
    pending_query = join_remaining_pending(
        db.query(PendingCharge, remaining_expr.label("remaining")), settled_sq
    )
    if group_id is not None:
        pending_query = pending_query.join(Lesson, Lesson.id == PendingCharge.lesson_id).filter(
            Lesson.group_id == group_id
        )
    if teacher_id is not None:
        pending_query = pending_query.filter(PendingCharge.teacher_id == teacher_id)
    if student_id is not None:
        pending_query = pending_query.filter(PendingCharge.student_id == student_id)
    pending_rows = pending_query.filter(remaining_expr > 0).all()

    total_student_pending = ZERO
    total_teacher_pending = ZERO
    for charge, remaining in pending_rows:
        total_student_pending += to_decimal(remaining)
        if charge.amount > 0:
            total_teacher_pending += round_som(
                charge.teacher_share * (to_decimal(remaining) / charge.amount)
            )

    # Real lesson revenue ever actually collected (net of any later reversal -
    # that's exactly what LessonCollectionEvent exists to answer), and the
    # teachers' real net take from it (lesson_earning credits net of any
    # lesson-tied clawback) - unlike the period figures above, this never
    # drifts after a reversal, since it's derived straight from the event
    # ledger instead of summing gross historical Transaction rows.
    collected_query = db.query(func.sum(LessonCollectionEvent.amount))
    if group_id is not None or teacher_id is not None:
        collected_query = collected_query.join(Lesson, Lesson.id == LessonCollectionEvent.lesson_id)
    if group_id is not None:
        collected_query = collected_query.filter(Lesson.group_id == group_id)
    if teacher_id is not None:
        collected_query = collected_query.join(Group, Group.id == Lesson.group_id).filter(
            Group.teacher_id == teacher_id
        )
    if student_id is not None:
        collected_query = collected_query.filter(LessonCollectionEvent.student_id == student_id)
    total_collected_from_lessons = to_decimal(_sum(collected_query))

    tt_lifetime_base = db.query(func.sum(TeacherTransaction.amount))
    if group_id is not None:
        tt_lifetime_base = tt_lifetime_base.join(
            Lesson, Lesson.id == TeacherTransaction.lesson_id
        ).filter(Lesson.group_id == group_id)
    if teacher_id is not None:
        tt_lifetime_base = tt_lifetime_base.filter(TeacherTransaction.teacher_id == teacher_id)
    if student_id is not None:
        tt_lifetime_base = tt_lifetime_base.filter(TeacherTransaction.student_id == student_id)

    total_lifetime_earnings = to_decimal(
        _sum(tt_lifetime_base.filter(TeacherTransaction.type == TeacherTransactionType.lesson_earning))
    )
    total_lifetime_clawback = to_decimal(
        abs(
            _sum(
                tt_lifetime_base.filter(
                    TeacherTransaction.type == TeacherTransactionType.payout,
                    TeacherTransaction.lesson_id.isnot(None),
                )
            )
        )
    )
    teacher_net_kept_from_lessons = total_lifetime_earnings - total_lifetime_clawback

    total_center_revenue = float(total_collected_from_lessons - teacher_net_kept_from_lessons)
    total_center_pending = float(total_student_pending - total_teacher_pending)

    return StatsOverviewOut(
        total_deposits=total_deposits,
        total_deductions=total_deductions,
        total_teacher_earnings=total_teacher_earnings,
        total_teacher_payouts=total_teacher_payouts,
        total_student_balance=total_student_balance,
        total_student_pending=float(total_student_pending),
        total_teacher_balance=total_teacher_balance,
        total_teacher_pending=float(total_teacher_pending),
        total_center_revenue=total_center_revenue,
        total_center_pending=total_center_pending,
    )


@router.get("/overview", response_model=StatsOverviewOut)
def get_stats_overview(
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    teacher_id: Optional[int] = Query(default=None),
    student_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin)),
):
    return _compute_stats_overview(db, date_from, date_to, group_id, teacher_id, student_id)


@router.get("/reconciliation", response_model=ReconciliationReportOut)
def get_reconciliation_report(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin)),
):
    """Recomputes every student's and teacher's balance from their own transaction
    history and compares it against the stored `User.balance`. In a correct system
    the two must always match exactly; any mismatch here means a bug (or a direct DB
    edit) broke that invariant somewhere and needs investigating."""
    student_sums = dict(
        db.query(Transaction.student_id, func.sum(Transaction.amount))
        .group_by(Transaction.student_id)
        .all()
    )
    teacher_sums = dict(
        db.query(TeacherTransaction.teacher_id, func.sum(TeacherTransaction.amount))
        .group_by(TeacherTransaction.teacher_id)
        .all()
    )

    mismatches: list[ReconciliationMismatchOut] = []

    students = db.query(User).filter(User.role == UserRole.student).all()
    for student in students:
        expected = to_decimal(student_sums.get(student.id, ZERO))
        stored = to_decimal(student.balance)
        if expected != stored:
            mismatches.append(
                ReconciliationMismatchOut(
                    user_id=student.id,
                    user_name=student.full_name,
                    role="student",
                    stored_balance=float(stored),
                    computed_balance=float(expected),
                    difference=float(stored - expected),
                )
            )

    teachers = db.query(User).filter(User.role == UserRole.teacher).all()
    for teacher in teachers:
        expected = to_decimal(teacher_sums.get(teacher.id, ZERO))
        stored = to_decimal(teacher.balance)
        if expected != stored:
            mismatches.append(
                ReconciliationMismatchOut(
                    user_id=teacher.id,
                    user_name=teacher.full_name,
                    role="teacher",
                    stored_balance=float(stored),
                    computed_balance=float(expected),
                    difference=float(stored - expected),
                )
            )

    return ReconciliationReportOut(
        checked_students=len(students),
        checked_teachers=len(teachers),
        mismatches=mismatches,
    )
