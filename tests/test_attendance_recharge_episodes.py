from app.models.lesson_collection_event import LessonCollectionEvent
from app.models.pending_charge import PendingCharge
from app.models.teacher_transaction import TeacherTransaction
from app.models.user import User
from tests.conftest import add_student_to_group, auth_headers, login, make_group, make_lesson, make_staff, make_student, make_subject


def _balance(db_session, user_id: int) -> float:
    db_session.expire_all()
    return db_session.get(User, user_id).balance


def _setup(client, superadmin_headers, admin_headers, *, deposit=0):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900900001", teacher_percentage=40)
    subject = make_subject(client, admin_headers, "Recharge-Subject")
    group = make_group(client, admin_headers, subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000)
    student = make_student(client, admin_headers, phone="+998900900002")
    if deposit:
        client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": deposit})
    add_student_to_group(client, admin_headers, group_id=group["id"], student_id=student["id"])
    lesson = make_lesson(client, admin_headers, group_id=group["id"])
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))
    return teacher, group, student, lesson, teacher_headers


def test_recharge_after_reversal_opens_a_new_episode(client, superadmin_headers, admin_headers, db_session):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=500000
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present", "correct_count": 5, "total_count": 5}]},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )
    # Charged again - a fresh episode, not a silent no-op.
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0


def test_repeated_reversal_does_not_double_refund_or_double_clawback(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=500000
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    # Re-submitting the same (already-reversed) status a second time must be a
    # no-op, not a second refund/clawback - this is the exact bug the user hit
    # (teacher money withdrawn twice for the same correction).
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0


def test_recharge_after_reversal_with_insufficient_balance_creates_a_fresh_pending_charge(
    client, superadmin_headers, admin_headers, db_session
):
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=0
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 1
    first_pending_id = resp.json()[0]["id"]

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []

    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body) == 1
    assert body[0]["amount"] == 50000.0
    # A genuinely new PendingCharge row (new episode), not the old (now
    # permanently-zeroed) one resurfacing.
    assert body[0]["id"] != first_pending_id

    charges = db_session.query(PendingCharge).filter(PendingCharge.student_id == student["id"]).all()
    assert len(charges) == 2
    assert charges[0].episode_id != charges[1].episode_id


def test_legacy_pending_charge_with_no_ledger_rows_is_still_reversible(
    client, superadmin_headers, admin_headers, db_session
):
    """Reproduces a real production bug: every PendingCharge/Transaction that
    existed before the lesson_collection_events ledger shipped has no
    charge_time event at all (the table didn't exist yet when they were
    charged) - current_episode() must still recognize them as charged via the
    pre-ledger signal (a deduction Transaction), or correcting their
    attendance away from a charged status silently does nothing."""
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=0
    )

    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 1
    assert _balance(db_session, student["id"]) == -50000.0

    # Simulate pre-ledger legacy data: a real legacy row never had a
    # charge_time event, and its PendingCharge.episode_id column is NULL
    # (added by a migration against already-existing rows, never populated).
    db_session.query(PendingCharge).filter(PendingCharge.student_id == student["id"]).update(
        {"episode_id": None}
    )
    db_session.query(LessonCollectionEvent).filter(
        LessonCollectionEvent.lesson_id == lesson["id"], LessonCollectionEvent.student_id == student["id"]
    ).delete()
    db_session.commit()

    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 0.0

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []


def test_reversing_a_new_episode_does_not_re_claw_back_an_already_reversed_legacy_one(
    client, superadmin_headers, admin_headers, db_session
):
    """A pair that had a pre-ledger legacy charge (episode_id NULL), already
    reversed once, and was later recharged into a brand new tracked episode,
    must have a reversal of that NEW episode claw back only ITS earnings -
    not the legacy episode's too. Once a pair has a newer episode, its
    legacy one was necessarily reversed already (recharging only happens
    after a reversal closes the previous charge), so re-matching it is
    always wrong, never a legitimate second claim on the same money."""
    teacher, group, student, lesson, teacher_headers = _setup(
        client, superadmin_headers, admin_headers, deposit=500000
    )

    # Charge + instant full collection (balance covers it) - this student
    # has enough balance, so no PendingCharge is involved at all.
    client.post(
        f"/api/v1/lessons/{lesson['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    # Simulate pre-ledger legacy data: no charge_time event, and the earning
    # it produced has no episode_id either (both added by a migration that
    # never had a chance to populate them for rows this old).
    db_session.query(TeacherTransaction).filter(
        TeacherTransaction.lesson_id == lesson["id"], TeacherTransaction.student_id == student["id"]
    ).update({"episode_id": None})
    db_session.query(LessonCollectionEvent).filter(
        LessonCollectionEvent.lesson_id == lesson["id"], LessonCollectionEvent.student_id == student["id"]
    ).delete()
    db_session.commit()

    # Reversing this legacy charge claws it back correctly (episode_id=None
    # on both sides).
    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0

    # Recharge - a brand new, tracked episode (balance still covers it in
    # full).
    client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "unexcused"},
    )
    assert _balance(db_session, student["id"]) == 450000.0
    assert _balance(db_session, teacher["id"]) == 20000.0

    # Reversing THIS new episode must claw back only its own 20000 - not the
    # legacy episode's 20000 a second time.
    resp = client.put(
        f"/api/v1/lessons/{lesson['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 500000.0
    assert _balance(db_session, teacher["id"]) == 0.0


def test_reversing_a_charge_sweeps_its_own_refund_into_its_own_still_open_remainder(
    client, superadmin_headers, admin_headers, db_session
):
    """A charge that was only ever PARTIALLY settled (remainder still open)
    and then reversed must have its refund settle that same remainder too -
    not just other charges. If `_settle_pending_charges`'s writes aren't
    flushed before `_reverse_lesson_fee` goes on to query this episode's
    total earnings (to claw them back) and total collected (to log the
    reversal), it undercounts both by the self-settled amount, leaving the
    teacher with a stray leftover balance and overstating real collected."""
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900900103", teacher_percentage=50)
    subject = make_subject(client, admin_headers, "Self-Settle-Subject")
    group_x = make_group(
        client, admin_headers, name="Self-X", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=40000
    )
    group_y = make_group(
        client, admin_headers, name="Self-Y", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=30000
    )
    student = make_student(client, admin_headers, phone="+998900900104")
    add_student_to_group(client, admin_headers, group_id=group_x["id"], student_id=student["id"])
    add_student_to_group(client, admin_headers, group_id=group_y["id"], student_id=student["id"])
    lesson_x = make_lesson(client, admin_headers, group_id=group_x["id"], lesson_date="2026-10-09")
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    # Lesson X goes fully to pending (no balance yet).
    client.post(
        f"/api/v1/lessons/{lesson_x['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == -40000.0

    # A deposit only PARTIALLY settles lesson X (20000 of its 40000) -
    # 20000 stays open.
    client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 20000})
    assert _balance(db_session, student["id"]) == -20000.0
    assert _balance(db_session, teacher["id"]) == 10000.0

    # Lesson Y is charged after X's PendingCharge already existed, so it
    # sorts after X in the settlement FIFO order used below.
    lesson_y = make_lesson(client, admin_headers, group_id=group_y["id"], lesson_date="2026-10-10")
    client.post(
        f"/api/v1/lessons/{lesson_y['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == -50000.0

    # Lesson X's attendance was a mistake - correcting it to "excused"
    # refunds its full original 40000. X's own PendingCharge is still open
    # (20000 remaining) at this instant, and sorts first in FIFO order, so
    # the refund's sweep settles X's own remainder (20000, +10000 to the
    # teacher) before reaching Y's (20000 of Y's 30000, +10000 more).
    # X must then be clawed back for its FULL 20000 (the original partial
    # settlement plus this same-request self-settle), not just the former.
    resp = client.put(
        f"/api/v1/lessons/{lesson_x['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == -10000.0
    # X fully reversed (teacher holds nothing for it) + Y's 20000 collected
    # so far at 50% = 10000. A stray +10000 here would mean X's clawback
    # missed the self-settled half of what it owed back.
    assert _balance(db_session, teacher["id"]) == 10000.0

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    pending = resp.json()
    assert [c["lesson_id"] for c in pending] == [lesson_y["id"]]
    assert pending[0]["amount"] == 10000.0


def test_reversing_a_settled_charge_sweeps_the_refund_into_other_pending_charges(
    client, superadmin_headers, admin_headers, db_session
):
    """A reversal's refund frees up balance exactly like a fresh deposit does,
    so it must settle this student's OTHER still-open pending charges too -
    not just sit in balance as an unexplained surplus while unrelated debt
    stays reported as unpaid."""
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900900101", teacher_percentage=40)
    subject = make_subject(client, admin_headers, "Sweep-Subject")
    group_a = make_group(
        client, admin_headers, name="Sweep-A", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=50000
    )
    group_b = make_group(
        client, admin_headers, name="Sweep-B", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=30000
    )
    student = make_student(client, admin_headers, phone="+998900900102")
    add_student_to_group(client, admin_headers, group_id=group_a["id"], student_id=student["id"])
    add_student_to_group(client, admin_headers, group_id=group_b["id"], student_id=student["id"])
    lesson_a = make_lesson(client, admin_headers, group_id=group_a["id"], lesson_date="2026-10-09")
    lesson_b = make_lesson(client, admin_headers, group_id=group_b["id"], lesson_date="2026-10-10")
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    # Both charges go fully to pending - the student has no balance yet.
    client.post(
        f"/api/v1/lessons/{lesson_a['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    client.post(
        f"/api/v1/lessons/{lesson_b['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == -80000.0

    # A deposit settles the oldest pending charge (lesson A, 50000) in full;
    # lesson B's 30000 stays pending.
    client.post(f"/api/v1/students/{student['id']}/deposit", headers=admin_headers, json={"amount": 50000})
    assert _balance(db_session, student["id"]) == -30000.0
    assert _balance(db_session, teacher["id"]) == 20000.0
    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert [c["lesson_id"] for c in resp.json()] == [lesson_b["id"]]

    # Lesson A's attendance was a mistake - correcting it to "excused"
    # reverses an already-settled episode: refunds 50000 and claws back the
    # teacher's 20000. That refund must then sweep lesson B's still-open
    # 30000 pending charge, crediting the teacher 40% of it (12000), leaving
    # only the genuine 20000 surplus in the student's balance.
    resp = client.put(
        f"/api/v1/lessons/{lesson_a['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == 20000.0
    assert _balance(db_session, teacher["id"]) == 12000.0

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []


def test_reversing_a_never_collected_charge_does_not_sweep_fake_money_into_other_pending_charges(
    client, superadmin_headers, admin_headers, db_session
):
    """A charge that went straight to pending (the student had zero balance,
    so NOTHING was ever actually collected for it) still refunds its full fee
    on reversal - balance always carries the full fee as debt regardless of
    what was ever really collected. But that refund is pure debt
    cancellation, not real money: it must NOT sweep into this student's
    OTHER, completely unrelated pending charges, or the system manufactures
    real-looking teacher earnings out of a debt write-off that never
    involved any actual cash."""
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998900900105", teacher_percentage=50)
    subject = make_subject(client, admin_headers, "No-Fake-Money-Subject")
    group_a = make_group(
        client, admin_headers, name="NoFake-A", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=33000
    )
    group_b = make_group(
        client, admin_headers, name="NoFake-B", subject_id=subject["id"], teacher_id=teacher["id"], lesson_price=35500
    )
    student = make_student(client, admin_headers, phone="+998900900106")
    add_student_to_group(client, admin_headers, group_id=group_a["id"], student_id=student["id"])
    add_student_to_group(client, admin_headers, group_id=group_b["id"], student_id=student["id"])
    lesson_a = make_lesson(client, admin_headers, group_id=group_a["id"], lesson_date="2026-10-09")
    lesson_b = make_lesson(client, admin_headers, group_id=group_b["id"], lesson_date="2026-10-10")
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    # Neither charge ever collects anything - the student has zero balance
    # throughout. Lesson B is charged FIRST, so its PendingCharge is OLDER
    # than lesson A's - a FIFO sweep started by reversing lesson A would
    # reach B's before even reaching A's own (still-open) remainder,
    # exactly the shape that let a never-collected refund leak into an
    # older, unrelated charge.
    client.post(
        f"/api/v1/lessons/{lesson_b['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    client.post(
        f"/api/v1/lessons/{lesson_a['id']}/attendance",
        headers=teacher_headers,
        json={"records": [{"student_id": student["id"], "status": "present"}]},
    )
    assert _balance(db_session, student["id"]) == -68500.0
    assert _balance(db_session, teacher["id"]) == 0.0

    # Lesson A's attendance was a mistake - correcting it to "excused"
    # refunds its full 33000 (cancelling that debt), but since none of it
    # was ever real money, lesson B's pending charge (35500) must stay
    # completely untouched and the teacher must still hold nothing.
    resp = client.put(
        f"/api/v1/lessons/{lesson_a['id']}/attendance/{student['id']}",
        headers=teacher_headers,
        json={"status": "excused"},
    )
    assert resp.status_code == 200, resp.text
    assert _balance(db_session, student["id"]) == -35500.0
    assert _balance(db_session, teacher["id"]) == 0.0

    resp = client.get(f"/api/v1/students/{student['id']}/pending-charges", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    pending = resp.json()
    assert [c["lesson_id"] for c in pending] == [lesson_b["id"]]
    assert pending[0]["amount"] == 35500.0
