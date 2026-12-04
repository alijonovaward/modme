from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import log_action
from app.core.deps import require_roles
from app.core.excel import xlsx_response
from app.core.money import ZERO, lock_user_for_update, pct_of, to_decimal
from app.core.pending_charges import (
    current_episode,
    join_remaining_pending,
    remaining_pending_expr,
    settled_pending_subquery,
)
from app.core.telegram import send_telegram_message
from app.db.session import get_db
from app.models.attendance import Attendance, AttendanceStatus
from app.models.group import Group, GroupStatus
from app.models.group_schedule import GroupSchedule
from app.models.group_student import GroupStudent, GroupStudentStatus
from app.models.app_state import AppState
from app.models.lesson import Lesson, LessonStatus
from app.models.lesson_collection_event import LessonCollectionEvent, LessonCollectionEventKind
from app.models.pending_charge import PendingCharge
from app.models.subject import Subject
from app.models.teacher_transaction import TeacherTransaction, TeacherTransactionType
from app.models.transaction import Transaction, TransactionType
from app.models.user import User, UserRole
from app.routers.students import _settle_pending_charges
from app.schemas.attendance import (
    AttendanceCreate,
    AttendanceDetailOut,
    AttendanceOut,
    AttendanceUpdate,
)
from app.schemas.lesson import LessonCreate, LessonListItemOut, LessonListOut, LessonOut

ATTENDANCE_EDIT_WINDOW = timedelta(hours=48)


def _enforce_attendance_edit_window(created_at: Optional[datetime]) -> None:
    """Shared by both the bulk (POST) and single-student (PUT) attendance
    endpoints, so a correction can't bypass the 48-hour window just by going
    through whichever endpoint doesn't check it. The same window is also what
    `_held_teacher_earnings` (app/routers/teachers.py) holds a teacher's
    lesson earnings against - once a lesson is old enough to no longer be
    correctable here, its earnings are simultaneously released for payout."""
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    if created_at is None or datetime.now(timezone.utc) - created_at > ATTENDANCE_EDIT_WINDOW:
        raise HTTPException(
            status_code=403,
            detail="Davomat belgilangandan 48 soat o'tdi, endi uni tuzatib bo'lmaydi",
        )

ATTENDANCE_STATUS_LABELS = {
    AttendanceStatus.present: "keldi",
    AttendanceStatus.excused: "sababli qoldirdi",
    AttendanceStatus.unexcused: "sababsiz qoldirdi",
}

router = APIRouter(prefix="/api/v1/lessons", tags=["lessons"])


def _attendance_notification_text(
    group_name: str,
    lesson_date,
    status: AttendanceStatus,
    correct_count,
    total_count,
    charged_amount: Optional[float],
    pending_amount: Optional[float] = None,
    is_trial: bool = False,
) -> str:
    lines = [f"{group_name} guruhi, {lesson_date}: {ATTENDANCE_STATUS_LABELS[status]}"]
    if total_count is not None:
        lines.append(f"Test natijasi: {correct_count}/{total_count}")
    if is_trial:
        lines.append("Bu sinov darsi edi, pul yechilmadi.")
    if charged_amount:
        lines.append(f"Balansdan {charged_amount:,.0f} so'm yechildi.")
    if pending_amount:
        lines.append(
            f"Balansingizda {pending_amount:,.0f} so'm uchun mablag' yetarli emas. "
            "Balans to'ldirilgach avtomatik yechiladi."
        )
    return "\n".join(lines)


def _apply_lesson_fee(
    db: Session,
    student: User,
    lesson: Lesson,
    teacher: Optional[User],
    teacher_id: Optional[int],
    teacher_percentage: float,
    lesson_fee: float,
    created_by_id: int,
    comment_suffix: str,
) -> bool:
    """Deducts the full lesson fee from the student's balance (going negative if the
    balance can't cover it), credits the teacher immediately for whatever portion was
    actually available, and queues the uncollected remainder as a PendingCharge.

    Always deducting the full fee (rather than only the collected part) keeps
    student.balance the single source of truth for net debt - no separate bookkeeping
    is needed to know how much a student owes in total.

    Returns True if part of the fee is still pending (uncollected).
    """
    lesson_fee = to_decimal(lesson_fee)
    collected_amount = max(to_decimal(0), min(lesson_fee, to_decimal(student.balance)))
    pending_amount = lesson_fee - collected_amount

    student.balance -= lesson_fee
    db.add(
        Transaction(
            student_id=student.id,
            amount=-lesson_fee,
            type=TransactionType.deduction,
            comment=f"Dars uchun yechim ({comment_suffix})",
            created_by_id=created_by_id,
            lesson_id=lesson.id,
        )
    )

    # Always logged (even with amount=0) - its id is this charge's episode id,
    # letting this lesson+student pair be charged, reversed, and charged again
    # without the episodes' settlements/reversals getting conflated. Needs a
    # flush to get its id before PendingCharge/TeacherTransaction below can
    # reference it.
    charge_event = LessonCollectionEvent(
        student_id=student.id,
        lesson_id=lesson.id,
        kind=LessonCollectionEventKind.charge_time,
        amount=collected_amount,
    )
    db.add(charge_event)
    db.flush()

    if teacher is not None and collected_amount > 0:
        immediate_teacher_share = pct_of(collected_amount, teacher_percentage)
        if immediate_teacher_share > 0:
            teacher.balance += immediate_teacher_share
            db.add(
                TeacherTransaction(
                    teacher_id=teacher_id,
                    lesson_id=lesson.id,
                    student_id=student.id,
                    amount=immediate_teacher_share,
                    type=TeacherTransactionType.lesson_earning,
                    comment=f"Dars uchun ({comment_suffix})",
                    created_by_id=created_by_id,
                    episode_id=charge_event.id,
                )
            )

    if pending_amount > 0:
        pending_teacher_share = pct_of(pending_amount, teacher_percentage)
        db.add(
            PendingCharge(
                student_id=student.id,
                lesson_id=lesson.id,
                teacher_id=teacher_id,
                amount=pending_amount,
                original_amount=pending_amount,
                teacher_share=pending_teacher_share,
                episode_id=charge_event.id,
            )
        )
        return True
    return False


def _reverse_lesson_fee(
    db: Session,
    student: User,
    lesson: Lesson,
    created_by_id: int,
    comment_suffix: str,
    episode_id: int,
) -> None:
    """Undoes everything `_apply_lesson_fee` did for this lesson+student's CURRENT
    (still-open) episode: refunds the full original fee to the student, claws back
    every teacher earning tied to that episode (including ones credited later via
    partial pending-charge settlements), logs a `reversal` LessonCollectionEvent
    that zeroes out this episode's PendingCharge for good (see
    `remaining_pending_expr`) - any PendingCharge row itself is never touched or
    deleted, it's a permanent record of what was originally pending - and sweeps
    whatever of the refund was REAL money (`previously_collected`, never the full
    refund) into this student's other still-open pending charges, exactly like a
    deposit would.

    That sweep amount is deliberately `previously_collected`, not the full refund:
    a charge that was never actually collected (the student had no balance for it,
    so it sat fully pending) refunds its full fee too - balance always reflects the
    full fee as debt regardless of what was ever really collected - but that refund
    is pure debt cancellation, not money that ever existed. Sweeping the full refund
    into unrelated pending charges would manufacture real-looking teacher earnings
    out of a debt write-off that never involved any actual cash.

    `episode_id` (the id of the charge_time event that opened this episode, from
    `current_episode`) scopes everything below to THIS episode only - a
    lesson+student pair can be charged, reversed, and charged again any number of
    times, and an earlier (already-reversed) episode's rows must never be
    refunded/clawed-back a second time just because this pair was charged again.

    Earnings are clawed back from whichever teacher each one was actually credited to
    (`TeacherTransaction.teacher_id`), never from the group's current teacher - a group
    can be reassigned to a different teacher after the lesson was taught, and a
    same-day attendance correction must not take money from that new teacher for a
    lesson they never earned from.
    """
    # Exactly one deduction Transaction is created per episode, and this is only
    # ever called for the latest (still-open) one, so the most recent deduction
    # row for this pair is necessarily this episode's - no episode_id needed on
    # Transaction itself.
    latest_deduction = (
        db.query(Transaction)
        .filter(
            Transaction.lesson_id == lesson.id,
            Transaction.student_id == student.id,
            Transaction.type == TransactionType.deduction,
        )
        .order_by(Transaction.id.desc())
        .first()
    )
    refund_amount = -latest_deduction.amount if latest_deduction else ZERO
    if refund_amount > 0:
        student.balance += refund_amount
        db.add(
            Transaction(
                student_id=student.id,
                amount=refund_amount,
                type=TransactionType.deposit,
                comment=f"Davomat tuzatildi, pul qaytarildi ({comment_suffix})",
                created_by_id=created_by_id,
                lesson_id=lesson.id,
            )
        )

    # episode_id IS NULL only ever means "this pair's one-and-only
    # pre-episode-tracking legacy charge" - which is exactly what
    # episode_id being None here itself means (current_episode() only
    # returns None when this pair has no charge_time event at all). A later,
    # tracked episode's earnings must never fall back to that NULL group:
    # once a pair has a newer episode, its legacy one was necessarily
    # reversed already (recharging only happens after a reversal closes the
    # previous charge) - re-matching it here would claw back money a prior
    # reversal already took back.
    episode_filter = (
        TeacherTransaction.episode_id.is_(None)
        if episode_id is None
        else TeacherTransaction.episode_id == episode_id
    )
    earnings = (
        db.query(TeacherTransaction)
        .filter(
            TeacherTransaction.lesson_id == lesson.id,
            TeacherTransaction.student_id == student.id,
            TeacherTransaction.type == TeacherTransactionType.lesson_earning,
            episode_filter,
        )
        .all()
    )
    shares_by_teacher_id: dict[int, Decimal] = {}
    for earning in earnings:
        shares_by_teacher_id[earning.teacher_id] = (
            shares_by_teacher_id.get(earning.teacher_id, ZERO) + earning.amount
        )

    for teacher_id, total_teacher_share in shares_by_teacher_id.items():
        if total_teacher_share <= 0:
            continue
        teacher = lock_user_for_update(db, teacher_id)
        if teacher is None:
            continue
        teacher.balance -= total_teacher_share
        db.add(
            TeacherTransaction(
                teacher_id=teacher_id,
                lesson_id=lesson.id,
                student_id=student.id,
                amount=-total_teacher_share,
                type=TeacherTransactionType.payout,
                comment=f"Davomat tuzatildi, hisoblangan foiz bekor qilindi ({comment_suffix})",
                created_by_id=created_by_id,
            )
        )

    previously_collected = (
        db.query(func.sum(LessonCollectionEvent.amount))
        .filter(
            LessonCollectionEvent.lesson_id == lesson.id,
            LessonCollectionEvent.student_id == student.id,
            or_(
                LessonCollectionEvent.id == episode_id,
                LessonCollectionEvent.episode_id == episode_id,
            ),
        )
        .scalar()
        or ZERO
    )
    # Always logged, even when nothing had been collected yet (previously_collected
    # == 0) - its mere presence is what `remaining_pending_expr` uses to mark this
    # episode's PendingCharge as permanently closed, regardless of amount.
    db.add(
        LessonCollectionEvent(
            student_id=student.id,
            lesson_id=lesson.id,
            kind=LessonCollectionEventKind.reversal,
            amount=-previously_collected,
            episode_id=episode_id,
        )
    )

    if previously_collected > 0:
        # Flush first so this episode's own PendingCharge is already visible
        # as closed (the reversal just above) before the sweep's query runs -
        # this session has autoflush disabled, and without this, the sweep
        # could re-settle this same episode's remainder against itself
        # instead of only reaching genuinely other open charges.
        db.flush()
        _settle_pending_charges(db, student, previously_collected)


def _sync_lesson_charge(
    db: Session,
    lesson: Lesson,
    group: Group,
    student_id: int,
    student: Optional[User],
    teacher: Optional[User],
    teacher_percentage: float,
    status_implies_charge: bool,
    membership_active: bool,
    created_by_id: int,
    comment_suffix: str,
) -> bool:
    """Reconciles the money side with whatever attendance status is about to be
    saved, using the same _apply_lesson_fee/_reverse_lesson_fee helpers everywhere
    this is called. Ledger rows are never edited in place - re-marking an
    already-charged lesson with a different status always produces new offsetting
    transactions, so the ledger can never silently drift out of sync with the
    displayed attendance status. A no-op when the existing charge state already
    matches (e.g. a same-status resubmit, or present<->unexcused).

    `status_implies_charge` (this attendance row's own status/is_trial - a
    present/unexcused non-trial status) is what drives reversing an
    ALREADY-charged episode, so an explicit attendance correction is always
    honored regardless of anything else. `membership_active` (the student's
    CURRENT, live group/membership status) only gates whether a NEW charge may
    be applied - it must never retroactively reverse money already
    legitimately collected for a lesson just because the student later
    dropped out or the group was later frozen; re-saving/resubmitting that old
    attendance (same status, membership now inactive) must stay a no-op.

    Returns True if the student still has an uncollected (pending) portion of the
    fee after this call.
    """
    if student is None:
        return False

    should_charge = status_implies_charge and membership_active

    episode_id, was_charged = current_episode(db, lesson.id, student_id)

    # Summed (not a bare scalar) because this pair can have more than one
    # historical PendingCharge row (one per past episode, or a legacy
    # episode_id=NULL row from before episode tracking existed) - but by
    # construction at most the current (still-open) episode's row can ever
    # have a nonzero remaining, so the sum is exactly that episode's remaining.
    settled_sq = settled_pending_subquery(db)
    remaining_expr = remaining_pending_expr(settled_sq)
    old_pending_remaining = (
        join_remaining_pending(db.query(func.sum(remaining_expr)), settled_sq)
        .filter(PendingCharge.lesson_id == lesson.id, PendingCharge.student_id == student_id)
        .scalar()
    )
    was_pending = old_pending_remaining is not None and old_pending_remaining > 0

    if was_charged and not status_implies_charge:
        _reverse_lesson_fee(db, student, lesson, created_by_id, comment_suffix, episode_id)
        return False

    if not was_charged and not was_pending and should_charge:
        # Locked in on this lesson's first-ever charge, so a later change to
        # group.lesson_price can't silently change what a RE-charge (after a
        # reversal) costs for a lesson that was already billed at the old price.
        if lesson.price is None:
            lesson.price = group.lesson_price
        return _apply_lesson_fee(
            db,
            student,
            lesson,
            teacher,
            teacher.id if teacher else group.teacher_id,
            teacher_percentage,
            lesson.price,
            created_by_id,
            comment_suffix,
        )

    return was_pending


LESSON_AUTO_CREATE_HORIZON = timedelta(days=30)
LESSON_AUTO_CREATE_STATE_KEY = "lesson_auto_create_last_run"


def _auto_create_scheduled_lessons(db: Session) -> None:
    today = date.today()

    state = db.get(AppState, LESSON_AUTO_CREATE_STATE_KEY)
    if state is not None and state.value == today.isoformat():
        return
    if state is None:
        state = AppState(key=LESSON_AUTO_CREATE_STATE_KEY)
        db.add(state)
    state.value = today.isoformat()
    db.commit()

    horizon = today + LESSON_AUTO_CREATE_HORIZON

    schedules = (
        db.query(GroupSchedule, Group)
        .join(Group, Group.id == GroupSchedule.group_id)
        .filter(Group.status == GroupStatus.active)
        .all()
    )
    if not schedules:
        return

    group_ids = {group.id for _, group in schedules}
    existing_dates = {
        (group_id, lesson_date)
        for group_id, lesson_date in db.query(Lesson.group_id, Lesson.lesson_date).filter(
            Lesson.group_id.in_(group_ids),
            Lesson.lesson_date >= today,
            Lesson.lesson_date <= horizon,
        )
    }

    created = False
    for offset in range((horizon - today).days + 1):
        day = today + timedelta(days=offset)
        weekday = day.weekday()
        for schedule, group in schedules:
            if schedule.weekday != weekday:
                continue
            key = (group.id, day)
            if key in existing_dates:
                continue
            db.add(
                Lesson(
                    group_id=group.id,
                    lesson_date=day,
                    start_time=schedule.start_time,
                    end_time=schedule.end_time,
                )
            )
            existing_dates.add(key)
            created = True

    if created:
        try:
            db.commit()
        except IntegrityError:
            # A manually-created lesson could have raced this batch for the same
            # (group_id, day). This runs as a side effect of the lessons list
            # endpoint for any user, so it must never 500 that unrelated request -
            # just drop today's auto-created batch and let the next trigger retry.
            db.rollback()


def _build_lessons_query(
    db: Session,
    current_user: User,
    group_id: Optional[int],
    teacher_id: Optional[int],
    date_from: Optional[date],
    date_to: Optional[date],
    lesson_status: Optional[LessonStatus],
):
    query = (
        db.query(Lesson, Group, Subject)
        .join(Group, Group.id == Lesson.group_id)
        .join(Subject, Subject.id == Group.subject_id)
    )
    if current_user.role == UserRole.teacher:
        query = query.filter(Group.teacher_id == current_user.id)
    elif current_user.role == UserRole.student:
        query = query.join(GroupStudent, GroupStudent.group_id == Lesson.group_id).filter(
            GroupStudent.student_id == current_user.id,
            GroupStudent.status != GroupStudentStatus.dropped,
        )
    elif teacher_id is not None:
        query = query.filter(Group.teacher_id == teacher_id)
    if group_id is not None:
        query = query.filter(Lesson.group_id == group_id)
    if date_from is not None:
        query = query.filter(Lesson.lesson_date >= date_from)
    if date_to is not None:
        query = query.filter(Lesson.lesson_date <= date_to)
    if lesson_status is not None:
        query = query.filter(Lesson.status == lesson_status)
    return query


def _build_lesson_items(db: Session, rows: list) -> list[LessonListItemOut]:
    lesson_ids = [lesson.id for lesson, _, _ in rows]

    counts: dict[int, dict[AttendanceStatus, int]] = {}
    if lesson_ids:
        count_rows = (
            db.query(Attendance.lesson_id, Attendance.status, func.count(Attendance.id))
            .filter(Attendance.lesson_id.in_(lesson_ids))
            .group_by(Attendance.lesson_id, Attendance.status)
            .all()
        )
        for lesson_id, att_status, count in count_rows:
            counts.setdefault(lesson_id, {})[att_status] = count

    teacher_ids = {group.teacher_id for _, group, _ in rows}
    teachers = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(teacher_ids))} if teacher_ids else {}

    return [
        LessonListItemOut(
            id=lesson.id,
            group_id=group.id,
            group_name=group.name,
            subject_name=subject.name,
            teacher_id=group.teacher_id,
            teacher_name=teachers.get(group.teacher_id, ""),
            lesson_date=lesson.lesson_date,
            start_time=lesson.start_time,
            end_time=lesson.end_time,
            status=lesson.status,
            present_count=counts.get(lesson.id, {}).get(AttendanceStatus.present, 0),
            excused_count=counts.get(lesson.id, {}).get(AttendanceStatus.excused, 0),
            unexcused_count=counts.get(lesson.id, {}).get(AttendanceStatus.unexcused, 0),
        )
        for lesson, group, subject in rows
    ]


def _lesson_order_expression():
    status_order = case(
        (Lesson.status == LessonStatus.planned, 0),
        (Lesson.status == LessonStatus.completed, 1),
        else_=2,
    )
    planned_date_order = case(
        (Lesson.status == LessonStatus.planned, Lesson.lesson_date),
    ).asc()
    completed_date_order = case(
        (Lesson.status == LessonStatus.completed, Lesson.lesson_date),
    ).desc()
    return (status_order, planned_date_order, completed_date_order)


@router.get("", response_model=LessonListOut)
def list_all_lessons(
    group_id: Optional[int] = Query(default=None),
    teacher_id: Optional[int] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    lesson_status: Optional[LessonStatus] = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_roles(UserRole.superadmin, UserRole.admin, UserRole.teacher, UserRole.student)
    ),
):
    _auto_create_scheduled_lessons(db)

    query = _build_lessons_query(
        db, current_user, group_id, teacher_id, date_from, date_to, lesson_status
    )

    total = query.count()
    completed_count = query.filter(Lesson.status == LessonStatus.completed).count()
    planned_count = query.filter(Lesson.status == LessonStatus.planned).count()

    rows = (
        query.order_by(*_lesson_order_expression())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    items = _build_lesson_items(db, rows)
    return LessonListOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        completed_count=completed_count,
        planned_count=planned_count,
    )


LESSON_STATUS_LABELS = {LessonStatus.planned: "Rejada", LessonStatus.completed: "O'tildi"}


@router.get("/export")
def export_lessons(
    group_id: Optional[int] = Query(default=None),
    teacher_id: Optional[int] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    lesson_status: Optional[LessonStatus] = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_roles(UserRole.superadmin, UserRole.admin, UserRole.teacher, UserRole.student)
    ),
):
    query = _build_lessons_query(
        db, current_user, group_id, teacher_id, date_from, date_to, lesson_status
    )
    rows = query.order_by(*_lesson_order_expression()).all()
    items = _build_lesson_items(db, rows)
    xlsx_rows = [
        [
            item.lesson_date,
            f"{item.start_time.strftime('%H:%M')}-{item.end_time.strftime('%H:%M')}"
            if item.start_time and item.end_time
            else "",
            item.group_name,
            item.subject_name,
            item.teacher_name,
            LESSON_STATUS_LABELS.get(item.status, item.status.value),
            item.present_count,
            item.excused_count,
            item.unexcused_count,
        ]
        for item in items
    ]
    return xlsx_response(
        "darslar.xlsx",
        [
            "Sana",
            "Vaqt",
            "Guruh",
            "Fan",
            "O'qituvchi",
            "Holat",
            "Keldi",
            "Sababli",
            "Sababsiz",
        ],
        xlsx_rows,
    )


@router.post("", response_model=LessonOut, status_code=status.HTTP_201_CREATED)
def create_lesson(
    payload: LessonCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    group = db.get(Group, payload.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Guruh topilmadi")
    if group.status != GroupStatus.active:
        raise HTTPException(
            status_code=400, detail="Faol bo'lmagan guruh uchun dars ochib bo'lmaydi"
        )

    existing = (
        db.query(Lesson)
        .filter(Lesson.group_id == payload.group_id, Lesson.lesson_date == payload.lesson_date)
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=400, detail="Bu guruh uchun shu sanada dars allaqachon mavjud"
        )

    lesson = Lesson(group_id=payload.group_id, lesson_date=payload.lesson_date)
    db.add(lesson)
    try:
        db.flush()
    except IntegrityError:
        # Closes the race a pre-check alone can't: two near-simultaneous requests
        # (double-click, slow-network retry) both passing the check above.
        db.rollback()
        raise HTTPException(
            status_code=400, detail="Bu guruh uchun shu sanada dars allaqachon mavjud"
        )
    log_action(
        db,
        current_user.id,
        "lesson.created",
        "lesson",
        lesson.id,
        {"group_id": lesson.group_id, "lesson_date": lesson.lesson_date},
    )
    db.commit()
    db.refresh(lesson)
    return lesson


@router.delete("/{lesson_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_lesson(
    lesson_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.superadmin, UserRole.admin)),
):
    lesson = db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Dars topilmadi")

    has_attendance = (
        db.query(Attendance).filter(Attendance.lesson_id == lesson_id).first() is not None
    )
    if lesson.status != LessonStatus.planned or has_attendance:
        raise HTTPException(
            status_code=400,
            detail="Davomat olingan darsni o'chirib bo'lmaydi",
        )

    log_action(
        db,
        current_user.id,
        "lesson.deleted",
        "lesson",
        lesson.id,
        {"group_id": lesson.group_id, "lesson_date": lesson.lesson_date},
    )
    db.delete(lesson)
    db.commit()


@router.get("/{lesson_id}/attendance", response_model=list[AttendanceDetailOut])
def get_lesson_attendance(
    lesson_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_roles(UserRole.superadmin, UserRole.admin, UserRole.teacher)
    ),
):
    lesson = db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Dars topilmadi")

    group = db.get(Group, lesson.group_id)
    if current_user.role == UserRole.teacher and group.teacher_id != current_user.id:
        raise HTTPException(status_code=403, detail="Bu guruh sizga biriktirilmagan")

    rows = (
        db.query(Attendance, User)
        .join(User, User.id == Attendance.student_id)
        .filter(Attendance.lesson_id == lesson.id)
        .all()
    )
    return [
        AttendanceDetailOut(
            id=att.id,
            lesson_id=att.lesson_id,
            student_id=att.student_id,
            student_name=student.full_name,
            status=att.status,
            correct_count=att.correct_count,
            total_count=att.total_count,
            is_trial=att.is_trial,
        )
        for att, student in rows
    ]


@router.post(
    "/{lesson_id}/attendance",
    response_model=list[AttendanceOut],
    status_code=status.HTTP_201_CREATED,
)
def mark_attendance(
    lesson_id: int,
    payload: AttendanceCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.teacher)),
):
    lesson = db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Dars topilmadi")

    group = db.get(Group, lesson.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Guruh topilmadi")
    if group.teacher_id != current_user.id:
        raise HTTPException(status_code=403, detail="Bu guruh sizga biriktirilmagan")
    if lesson.lesson_date > date.today():
        raise HTTPException(
            status_code=403, detail="Bu dars hali bo'lib o'tmagan, davomatni oldindan belgilab bo'lmaydi"
        )
    # A frozen/archived group silently drops any new charge (membership_active
    # requires group.status == active), so touching attendance here would look
    # like it saved while no money ever moved - block it outright instead.
    if group.status != GroupStatus.active:
        raise HTTPException(
            status_code=403, detail="Guruh faol emas, avval uni faollashtiring"
        )

    teacher_user = lock_user_for_update(db, group.teacher_id)
    teacher_percentage = (
        teacher_user.teacher_percentage if teacher_user else 0.0
    ) or 0.0

    created_records: list[Attendance] = []

    for item in payload.records:
        group_student = (
            db.query(GroupStudent)
            .filter(
                GroupStudent.group_id == group.id,
                GroupStudent.student_id == item.student_id,
            )
            .first()
        )
        if group_student is None:
            raise HTTPException(
                status_code=404,
                detail=f"O'quvchi {item.student_id} ushbu guruhda topilmadi",
            )
        # Same silent-no-charge trap as a frozen/archived group, scoped to one
        # student - block touching attendance until the freeze is lifted.
        if group_student.status == GroupStudentStatus.frozen:
            raise HTTPException(
                status_code=403,
                detail=f"O'quvchi {item.student_id} muzlatilgan, avval muzlatishni bekor qiling",
            )

        if item.status != AttendanceStatus.present and item.total_count is not None:
            raise HTTPException(
                status_code=400, detail="Test natijasi faqat kelgan o'quvchiga kiritiladi"
            )

        # status_implies_charge drives reversing an already-charged lesson -
        # membership_active (frozen (billing paused) / dropped (no longer
        # enrolled) group or membership) only gates a NEW charge, never an
        # already-collected one (see _sync_lesson_charge).
        status_implies_charge = (
            item.status in (AttendanceStatus.present, AttendanceStatus.unexcused)
            and not item.is_trial
        )
        membership_active = (
            group.status == GroupStatus.active and group_student.status == GroupStudentStatus.active
        )
        should_charge = status_implies_charge and membership_active

        # Lock the student row BEFORE reading/writing any ledger rows below, so a
        # concurrent resubmit for the same student+lesson serializes here instead of
        # both requests racing on the same "not charged yet" read.
        student = lock_user_for_update(db, item.student_id)

        existing_att = (
            db.query(Attendance)
            .filter(
                Attendance.lesson_id == lesson.id,
                Attendance.student_id == item.student_id,
            )
            .first()
        )

        if existing_att is not None:
            # Same 48-hour correction window as the single-student PUT endpoint -
            # otherwise it's trivially bypassed by resubmitting via this bulk
            # endpoint instead.
            _enforce_attendance_edit_window(existing_att.created_at)
            existing_att.status = item.status
            existing_att.correct_count = item.correct_count
            existing_att.total_count = item.total_count
            existing_att.is_trial = item.is_trial
            created_records.append(existing_att)
        else:
            attendance = Attendance(
                lesson_id=lesson.id,
                student_id=item.student_id,
                status=item.status,
                correct_count=item.correct_count,
                total_count=item.total_count,
                is_trial=item.is_trial,
            )
            db.add(attendance)
            created_records.append(attendance)

        # Reconciles Transaction/PendingCharge/TeacherTransaction with should_charge
        # via new offsetting entries - a no-op if the ledger already matches (e.g. a
        # same-status resubmit), a reversal if this used to be charged and no longer
        # should be, or a fresh charge if it's newly chargeable. Never edits an old
        # ledger row in place.
        is_pending = _sync_lesson_charge(
            db,
            lesson,
            group,
            item.student_id,
            student,
            teacher_user,
            teacher_percentage,
            status_implies_charge,
            membership_active,
            current_user.id,
            f"{group.name}, {lesson.lesson_date}",
        )

        if student is not None and student.telegram_chat_id:
            background_tasks.add_task(
                send_telegram_message,
                student.telegram_chat_id,
                _attendance_notification_text(
                    group.name,
                    lesson.lesson_date,
                    item.status,
                    item.correct_count,
                    item.total_count,
                    (lesson.price or group.lesson_price) if should_charge and not is_pending else None,
                    (lesson.price or group.lesson_price) if is_pending else None,
                    item.is_trial,
                ),
            )

    lesson.status = LessonStatus.completed
    db.commit()
    for record in created_records:
        db.refresh(record)
    return created_records


@router.put("/{lesson_id}/attendance/{student_id}", response_model=AttendanceOut)
def update_attendance(
    lesson_id: int,
    student_id: int,
    payload: AttendanceUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.teacher)),
):
    lesson = db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Dars topilmadi")

    group = db.get(Group, lesson.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Guruh topilmadi")
    if group.teacher_id != current_user.id:
        raise HTTPException(status_code=403, detail="Bu guruh sizga biriktirilmagan")
    if group.status != GroupStatus.active:
        raise HTTPException(
            status_code=403, detail="Guruh faol emas, avval uni faollashtiring"
        )

    attendance = (
        db.query(Attendance)
        .filter(Attendance.lesson_id == lesson_id, Attendance.student_id == student_id)
        .first()
    )
    if attendance is None:
        raise HTTPException(status_code=404, detail="Bu o'quvchi uchun davomat topilmadi")

    _enforce_attendance_edit_window(attendance.created_at)

    if payload.status != AttendanceStatus.present and payload.total_count is not None:
        raise HTTPException(
            status_code=400, detail="Test natijasi faqat kelgan o'quvchiga kiritiladi"
        )

    group_student = (
        db.query(GroupStudent)
        .filter(GroupStudent.group_id == group.id, GroupStudent.student_id == student_id)
        .first()
    )
    if group_student is not None and group_student.status == GroupStudentStatus.frozen:
        raise HTTPException(
            status_code=403, detail="O'quvchi muzlatilgan, avval muzlatishni bekor qiling"
        )

    # Lock the student/teacher rows BEFORE reading the current episode state below, so
    # a second concurrent correction request blocks here (on Postgres) until the first
    # one commits, instead of both requests reading the "not charged yet" state and
    # double-charging the student.
    student = lock_user_for_update(db, student_id)
    teacher = lock_user_for_update(db, group.teacher_id)

    # status_implies_charge drives reversing an already-charged lesson -
    # membership_active (frozen (billing paused) / dropped (no longer
    # enrolled) group or membership) only gates a NEW charge, never an
    # already-collected one (see _sync_lesson_charge).
    status_implies_charge = (
        payload.status in (AttendanceStatus.present, AttendanceStatus.unexcused)
        and not payload.is_trial
    )
    membership_active = (
        group.status == GroupStatus.active
        and group_student is not None
        and group_student.status == GroupStudentStatus.active
    )
    should_charge = status_implies_charge and membership_active
    teacher_percentage = (teacher.teacher_percentage or 0.0) if teacher else 0.0

    # Reconciles Transaction/PendingCharge/TeacherTransaction with should_charge via
    # new offsetting entries - never edits an old ledger row in place.
    _sync_lesson_charge(
        db,
        lesson,
        group,
        student_id,
        student,
        teacher,
        teacher_percentage,
        status_implies_charge,
        membership_active,
        current_user.id,
        f"davomat tuzatildi, {group.name}, {lesson.lesson_date}",
    )

    attendance.status = payload.status
    attendance.correct_count = payload.correct_count
    attendance.total_count = payload.total_count
    attendance.is_trial = payload.is_trial
    db.commit()
    db.refresh(attendance)

    if student is not None and student.telegram_chat_id:
        background_tasks.add_task(
            send_telegram_message,
            student.telegram_chat_id,
            "Davomat tuzatildi.\n"
            + _attendance_notification_text(
                group.name,
                lesson.lesson_date,
                payload.status,
                payload.correct_count,
                payload.total_count,
                (lesson.price or group.lesson_price) if should_charge else None,
                None,
                payload.is_trial,
            ),
        )

    return attendance
