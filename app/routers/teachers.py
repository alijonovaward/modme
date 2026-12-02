from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, aliased

from app.core.deps import require_roles
from app.core.excel import xlsx_response
from app.core.idempotency import (
    IdempotencyInProgress,
    abort_idempotent_request,
    begin_idempotent_request,
    finish_idempotent_request,
)
from app.core.money import ZERO, lock_user_for_update, round_som, to_decimal
from app.core.pending_charges import (
    join_remaining_pending,
    remaining_pending_expr,
    settled_pending_subquery,
)
from app.core.telegram import send_telegram_message
from app.db.session import get_db
from app.models.attendance import Attendance, AttendanceStatus
from app.models.group import Group
from app.models.group_student import GroupStudent, GroupStudentStatus
from app.models.lesson import Lesson, LessonStatus
from app.models.pending_charge import PendingCharge
from app.models.teacher_transaction import TeacherTransaction, TeacherTransactionType
from app.models.user import User, UserRole
from app.schemas.stats import TeacherPendingCommissionOut, TeacherStatsOut
from app.schemas.transaction import (
    TeacherPayoutCreate,
    TeacherTransactionGlobalListItemOut,
    TeacherTransactionListItemOut,
    TeacherTransactionListOut,
)

router = APIRouter(prefix="/api/v1/teachers", tags=["teachers"])


def _query_teacher_finance(
    db: Session,
    teacher_id: int,
    date_from: Optional[datetime],
    date_to: Optional[datetime],
    group_id: Optional[int],
) -> list[TeacherTransactionListItemOut]:
    StudentUser = aliased(User)

    query = (
        db.query(TeacherTransaction, Lesson, Group, StudentUser)
        .outerjoin(Lesson, Lesson.id == TeacherTransaction.lesson_id)
        .outerjoin(Group, Group.id == Lesson.group_id)
        .outerjoin(StudentUser, StudentUser.id == TeacherTransaction.student_id)
        .filter(TeacherTransaction.teacher_id == teacher_id)
    )

    if date_from is not None:
        query = query.filter(TeacherTransaction.created_at >= date_from)
    if date_to is not None:
        query = query.filter(TeacherTransaction.created_at <= date_to)
    if group_id is not None:
        query = query.filter(Group.id == group_id)

    rows = query.order_by(TeacherTransaction.created_at.desc()).all()

    return [
        TeacherTransactionListItemOut(
            id=tt.id,
            teacher_id=tt.teacher_id,
            amount=tt.amount,
            type=tt.type,
            comment=tt.comment,
            created_at=tt.created_at,
            reversed_at=tt.reversed_at,
            student_name=student.full_name if student else None,
            group_name=group.name if group else None,
            lesson_date=lesson.lesson_date if lesson else None,
        )
        for tt, lesson, group, student in rows
    ]


@router.get("/finance", response_model=list[TeacherTransactionListItemOut])
def get_teacher_finance(
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.teacher)),
):
    return _query_teacher_finance(db, current_user.id, date_from, date_to, group_id)


def _get_payable_staff_member_or_404(db: Session, user_id: int, current_user: User) -> User:
    """Shared lookup for every staff-payout-related endpoint: the target must be a
    teacher or an admin, and only a superadmin may act on an admin target - paying a
    fellow admin's salary is kept out of an ordinary admin's reach."""
    member = db.get(User, user_id)
    if member is None or member.role not in (UserRole.teacher, UserRole.admin):
        raise HTTPException(status_code=404, detail="Xodim topilmadi")
    if member.role == UserRole.admin and current_user.role != UserRole.superadmin:
        raise HTTPException(
            status_code=403, detail="Faqat bosh admin administratorga pul bera oladi"
        )
    return member


@router.get("/{teacher_id}/finance", response_model=list[TeacherTransactionListItemOut])
def get_teacher_finance_by_id(
    teacher_id: int,
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    _get_payable_staff_member_or_404(db, teacher_id, current_user)
    return _query_teacher_finance(db, teacher_id, date_from, date_to, group_id)


def _pending_commission_for(db: Session, teacher_id: int) -> TeacherPendingCommissionOut:
    settled_sq = settled_pending_subquery(db)
    remaining_expr = remaining_pending_expr(settled_sq)
    rows = (
        join_remaining_pending(
            db.query(PendingCharge, remaining_expr.label("remaining")), settled_sq
        )
        .filter(PendingCharge.teacher_id == teacher_id)
        .filter(remaining_expr > 0)
        .all()
    )
    total_amount = ZERO
    for charge, remaining in rows:
        if charge.amount > 0:
            total_amount += round_som(charge.teacher_share * (to_decimal(remaining) / charge.amount))
    return TeacherPendingCommissionOut(
        total_amount=float(total_amount),
        charge_count=len(rows),
    )


@router.get("/pending-commission", response_model=TeacherPendingCommissionOut)
def get_teacher_pending_commission(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.teacher)),
):
    return _pending_commission_for(db, current_user.id)


@router.get("/{teacher_id}/pending-commission", response_model=TeacherPendingCommissionOut)
def get_teacher_pending_commission_by_id(
    teacher_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    teacher = db.get(User, teacher_id)
    if teacher is None or teacher.role != UserRole.teacher:
        raise HTTPException(status_code=404, detail="O'qituvchi topilmadi")
    return _pending_commission_for(db, teacher_id)


@router.get("/{teacher_id}/stats", response_model=TeacherStatsOut)
def get_teacher_stats(
    teacher_id: int,
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    teacher = db.get(User, teacher_id)
    if teacher is None or teacher.role != UserRole.teacher:
        raise HTTPException(status_code=404, detail="O'qituvchi topilmadi")

    student_query = (
        db.query(GroupStudent.student_id)
        .join(Group, Group.id == GroupStudent.group_id)
        .filter(Group.teacher_id == teacher_id, GroupStudent.status == GroupStudentStatus.active)
    )
    if group_id is not None:
        student_query = student_query.filter(Group.id == group_id)
    active_student_count = student_query.distinct().count()

    lesson_query = (
        db.query(Lesson)
        .join(Group, Group.id == Lesson.group_id)
        .filter(Group.teacher_id == teacher_id, Lesson.status == LessonStatus.completed)
    )
    if group_id is not None:
        lesson_query = lesson_query.filter(Group.id == group_id)
    if date_from is not None:
        lesson_query = lesson_query.filter(Lesson.lesson_date >= date_from)
    if date_to is not None:
        lesson_query = lesson_query.filter(Lesson.lesson_date <= date_to)
    completed_lesson_count = lesson_query.count()

    lesson_ids = [row[0] for row in lesson_query.with_entities(Lesson.id).all()]
    att_counts: dict = {}
    if lesson_ids:
        att_counts = dict(
            db.query(Attendance.status, func.count(Attendance.id))
            .filter(Attendance.lesson_id.in_(lesson_ids))
            .group_by(Attendance.status)
            .all()
        )
    present = att_counts.get(AttendanceStatus.present, 0)
    excused = att_counts.get(AttendanceStatus.excused, 0)
    unexcused = att_counts.get(AttendanceStatus.unexcused, 0)
    total_marked = present + excused + unexcused
    attendance_rate = round((present / total_marked * 100), 1) if total_marked else 0.0

    return TeacherStatsOut(
        active_student_count=active_student_count,
        completed_lesson_count=completed_lesson_count,
        attendance_rate=attendance_rate,
    )


TEACHER_TX_TYPE_LABELS = {
    TeacherTransactionType.lesson_earning: "Dars uchun",
    TeacherTransactionType.payout: "To'lov",
}


def _finance_xlsx_rows(items: list[TeacherTransactionListItemOut]) -> list[list]:
    return [
        [
            item.created_at,
            TEACHER_TX_TYPE_LABELS.get(item.type, item.type.value),
            item.amount,
            item.group_name or "",
            item.student_name or "",
            item.lesson_date,
            item.comment or "",
        ]
        for item in items
    ]


FINANCE_XLSX_HEADERS = ["Sana", "Turi", "Summa", "Guruh", "O'quvchi", "Dars sanasi", "Izoh"]


@router.get("/finance/export")
def export_teacher_finance(
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.teacher)),
):
    items = _query_teacher_finance(db, current_user.id, date_from, date_to, group_id)
    return xlsx_response("moliyam.xlsx", FINANCE_XLSX_HEADERS, _finance_xlsx_rows(items))


@router.get("/{teacher_id}/finance/export")
def export_teacher_finance_by_id(
    teacher_id: int,
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    teacher = _get_payable_staff_member_or_404(db, teacher_id, current_user)
    items = _query_teacher_finance(db, teacher_id, date_from, date_to, group_id)
    return xlsx_response(
        f"{teacher.full_name}_moliyasi.xlsx", FINANCE_XLSX_HEADERS, _finance_xlsx_rows(items)
    )


def _build_teacher_transactions_query(
    db: Session,
    viewer: User,
    teacher_id: Optional[int],
    created_by_id: Optional[int],
    group_id: Optional[int],
    type: Optional[TeacherTransactionType],
    date_from: Optional[datetime],
    date_to: Optional[datetime],
):
    TeacherUser = aliased(User)
    StudentUser = aliased(User)
    ActorUser = aliased(User)

    query = (
        db.query(TeacherTransaction, TeacherUser, StudentUser, ActorUser, Lesson, Group)
        .join(TeacherUser, TeacherUser.id == TeacherTransaction.teacher_id)
        .outerjoin(StudentUser, StudentUser.id == TeacherTransaction.student_id)
        .outerjoin(ActorUser, ActorUser.id == TeacherTransaction.created_by_id)
        .outerjoin(Lesson, Lesson.id == TeacherTransaction.lesson_id)
        .outerjoin(Group, Group.id == Lesson.group_id)
    )

    if viewer.role != UserRole.superadmin:
        # An ordinary admin browsing the shared transactions list must never see
        # another admin's payout history - that stays superadmin-only.
        query = query.filter(TeacherUser.role == UserRole.teacher)

    if created_by_id is not None:
        query = query.filter(TeacherTransaction.created_by_id == created_by_id)

    if teacher_id is not None:
        query = query.filter(TeacherTransaction.teacher_id == teacher_id)
    if group_id is not None:
        query = query.filter(Group.id == group_id)
    if type is not None:
        query = query.filter(TeacherTransaction.type == type)
    if date_from is not None:
        query = query.filter(TeacherTransaction.created_at >= date_from)
    if date_to is not None:
        query = query.filter(TeacherTransaction.created_at <= date_to)
    return query


@router.get("/transactions", response_model=TeacherTransactionListOut)
def list_all_teacher_transactions(
    teacher_id: Optional[int] = Query(default=None),
    created_by_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    type: Optional[TeacherTransactionType] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    query = _build_teacher_transactions_query(
        db, current_user, teacher_id, created_by_id, group_id, type, date_from, date_to
    )

    total = query.count()
    total_earnings = (
        query.filter(TeacherTransaction.type == TeacherTransactionType.lesson_earning)
        .with_entities(func.sum(TeacherTransaction.amount))
        .scalar()
        or 0.0
    )
    total_payouts = abs(
        query.filter(TeacherTransaction.type == TeacherTransactionType.payout)
        .with_entities(func.sum(TeacherTransaction.amount))
        .scalar()
        or 0.0
    )

    rows = (
        query.order_by(TeacherTransaction.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    items = [
        TeacherTransactionGlobalListItemOut(
            id=tt.id,
            teacher_id=tt.teacher_id,
            teacher_name=teacher.full_name,
            student_id=tt.student_id,
            student_name=student.full_name if student else None,
            amount=tt.amount,
            type=tt.type,
            comment=tt.comment,
            created_at=tt.created_at,
            reversed_at=tt.reversed_at,
            group_id=group.id if group else None,
            group_name=group.name if group else None,
            lesson_date=lesson.lesson_date if lesson else None,
            created_by_id=tt.created_by_id,
            created_by_name=actor.full_name if actor else None,
        )
        for tt, teacher, student, actor, lesson, group in rows
    ]
    return TeacherTransactionListOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_earnings=total_earnings,
        total_payouts=total_payouts,
    )


@router.get("/transactions/export")
def export_all_teacher_transactions(
    teacher_id: Optional[int] = Query(default=None),
    created_by_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    type: Optional[TeacherTransactionType] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    query = _build_teacher_transactions_query(
        db, current_user, teacher_id, created_by_id, group_id, type, date_from, date_to
    )
    rows = query.order_by(TeacherTransaction.created_at.desc()).all()
    xlsx_rows = [
        [
            tt.created_at,
            teacher.full_name,
            TEACHER_TX_TYPE_LABELS.get(tt.type, tt.type.value),
            tt.amount,
            group.name if group else "",
            student.full_name if student else "",
            lesson.lesson_date if lesson else None,
            actor.full_name if actor else "",
            tt.comment or "",
        ]
        for tt, teacher, student, actor, lesson, group in rows
    ]
    return xlsx_response(
        "oqituvchi_hisob_kitobi.xlsx",
        [
            "Sana",
            "O'qituvchi",
            "Turi",
            "Summa",
            "Guruh",
            "O'quvchi",
            "Dars sanasi",
            "Kim kiritdi",
            "Izoh",
        ],
        xlsx_rows,
    )


@router.post(
    "/{teacher_id}/payout",
    response_model=TeacherTransactionListItemOut,
    status_code=status.HTTP_201_CREATED,
)
def create_teacher_payout(
    teacher_id: int,
    payload: TeacherPayoutCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    try:
        replay = begin_idempotent_request(db, "teachers.payout", idempotency_key)
    except IdempotencyInProgress:
        raise HTTPException(
            status_code=409, detail="So'rov hali bajarilmoqda, biroz kutib qayta urinib ko'ring"
        )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    try:
        # Validates the target role and the superadmin-only rule for paying an admin,
        # but without the row lock _get_payable_staff_member_or_404 would use a plain
        # read - re-fetch under lock right after so the balance check below can't race.
        _get_payable_staff_member_or_404(db, teacher_id, current_user)
        teacher = lock_user_for_update(db, teacher_id)
        if teacher is None:
            raise HTTPException(status_code=404, detail="Xodim topilmadi")

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Summa musbat bo'lishi kerak")
        amount = round_som(payload.amount)
        # A teacher's payout can never exceed what they've actually accrued from
        # lessons. An admin has no such accrual (nothing ever credits their balance),
        # so a salary payout to one is a plain expense and is allowed to go negative.
        if teacher.role == UserRole.teacher and amount > teacher.balance:
            raise HTTPException(status_code=400, detail="O'qituvchi balansida yetarli mablag' yo'q")

        teacher.balance -= amount
        payout = TeacherTransaction(
            teacher_id=teacher.id,
            amount=-amount,
            type=TeacherTransactionType.payout,
            comment=payload.comment,
            created_by_id=current_user.id,
        )
        db.add(payout)
        db.commit()
        db.refresh(payout)
    except Exception:
        abort_idempotent_request(db, idempotency_key)
        raise

    if teacher.telegram_chat_id:
        text = f"Balansingizdan {amount:,.0f} so'm yechib berildi."
        if payload.comment:
            text += f" Izoh: {payload.comment}"
        background_tasks.add_task(send_telegram_message, teacher.telegram_chat_id, text)

    result = TeacherTransactionListItemOut(
        id=payout.id,
        teacher_id=payout.teacher_id,
        amount=payout.amount,
        type=payout.type,
        comment=payout.comment,
        created_at=payout.created_at,
        group_name=None,
        lesson_date=None,
    )
    finish_idempotent_request(db, idempotency_key, status.HTTP_201_CREATED, result)
    return result


@router.post(
    "/transactions/{transaction_id}/reverse",
    response_model=TeacherTransactionListItemOut,
    status_code=status.HTTP_201_CREATED,
)
def reverse_teacher_transaction(
    transaction_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin)),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Undoes a mistaken payout (e.g. an extra zero typed in by accident) by posting
    an offsetting entry that credits the amount back - the original row is never
    edited, only flagged via `reversed_at` so it can't be reversed twice."""
    try:
        replay = begin_idempotent_request(db, "teachers.reverse_transaction", idempotency_key)
    except IdempotencyInProgress:
        raise HTTPException(
            status_code=409, detail="So'rov hali bajarilmoqda, biroz kutib qayta urinib ko'ring"
        )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    try:
        original = db.get(TeacherTransaction, transaction_id)
        if original is None or original.type != TeacherTransactionType.payout:
            raise HTTPException(status_code=404, detail="To'lov tranzaksiyasi topilmadi")
        if original.reversed_at is not None:
            raise HTTPException(status_code=400, detail="Bu tranzaksiya allaqachon bekor qilingan")

        staff_member = lock_user_for_update(db, original.teacher_id)
        if staff_member is None:
            raise HTTPException(status_code=404, detail="Xodim topilmadi")

        staff_member.balance -= original.amount  # original.amount is negative, so this credits it back
        reversal = TeacherTransaction(
            teacher_id=original.teacher_id,
            amount=-original.amount,
            type=TeacherTransactionType.payout,
            comment=f"Bekor qilindi: #{original.id} to'lovi qaytarildi",
            created_by_id=current_user.id,
        )
        original.reversed_at = datetime.now(timezone.utc)
        db.add(reversal)
        db.commit()
        db.refresh(reversal)
    except Exception:
        abort_idempotent_request(db, idempotency_key)
        raise

    if staff_member.telegram_chat_id:
        background_tasks.add_task(
            send_telegram_message,
            staff_member.telegram_chat_id,
            f"E'tibor bering: avvalgi {(-original.amount):,.0f} so'mlik to'lov bekor qilindi, "
            "summa balansingizga qaytarildi.",
        )

    result = TeacherTransactionListItemOut(
        id=reversal.id,
        teacher_id=reversal.teacher_id,
        amount=reversal.amount,
        type=reversal.type,
        comment=reversal.comment,
        created_at=reversal.created_at,
        group_name=None,
        lesson_date=None,
    )
    finish_idempotent_request(db, idempotency_key, status.HTTP_201_CREATED, result)
    return result
