from pydantic import BaseModel


class StatsOverviewOut(BaseModel):
    # Activity within the selected period (date_from/date_to apply) - each one
    # counts only its own genuine, deliberate events, never an automatic
    # correction (a reversal refund, a lesson charge/clawback, a cash
    # withdrawal given back to a student).
    total_deposits: float
    total_deductions: float
    total_teacher_earnings: float
    total_teacher_payouts: float

    # Real-time snapshot - a current state, not a dated event, so date filters
    # never apply to these (only the group/teacher/student scope does).
    total_student_balance: float
    total_student_pending: float
    total_teacher_balance: float
    total_teacher_pending: float
    total_center_revenue: float
    total_center_pending: float


class TeacherStatsOut(BaseModel):
    active_student_count: int
    completed_lesson_count: int
    attendance_rate: float


class TeacherPendingCommissionOut(BaseModel):
    total_amount: float
    charge_count: int


class ReconciliationMismatchOut(BaseModel):
    user_id: int
    user_name: str
    role: str
    stored_balance: float
    computed_balance: float
    difference: float


class ReconciliationReportOut(BaseModel):
    checked_students: int
    checked_teachers: int
    mismatches: list[ReconciliationMismatchOut]
