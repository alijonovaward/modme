from tests.conftest import auth_headers, login, make_staff, make_student


def test_student_can_change_own_password_and_login_with_new_one(client, admin_headers):
    student = make_student(client, admin_headers, phone="+998901000001")
    student_headers = auth_headers(login(client, student["phone"], "pass123"))

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=student_headers,
        json={"current_password": "pass123", "new_password": "newpass1"},
    )
    assert resp.status_code == 200, resp.text

    login(client, student["phone"], "newpass1")


def test_teacher_admin_and_superadmin_can_change_own_password(client, superadmin_headers, admin_headers):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998901000002")
    teacher_headers = auth_headers(login(client, teacher["phone"], "pass123"))

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=teacher_headers,
        json={"current_password": "pass123", "new_password": "newpass2"},
    )
    assert resp.status_code == 200, resp.text
    login(client, teacher["phone"], "newpass2")

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=admin_headers,
        json={"current_password": "pass123", "new_password": "newpass3"},
    )
    assert resp.status_code == 200, resp.text

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=superadmin_headers,
        json={"current_password": "admin123", "new_password": "newpass4"},
    )
    assert resp.status_code == 200, resp.text


def test_wrong_current_password_is_rejected(client, admin_headers):
    student = make_student(client, admin_headers, phone="+998901000003")
    student_headers = auth_headers(login(client, student["phone"], "pass123"))

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=student_headers,
        json={"current_password": "wrongpass", "new_password": "newpass5"},
    )
    assert resp.status_code == 400, resp.text


def test_too_short_new_password_is_rejected(client, admin_headers):
    student = make_student(client, admin_headers, phone="+998901000004")
    student_headers = auth_headers(login(client, student["phone"], "pass123"))

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=student_headers,
        json={"current_password": "pass123", "new_password": "abc"},
    )
    assert resp.status_code == 422, resp.text


def test_changing_own_password_writes_an_audit_log_entry(client, superadmin_headers, admin_headers):
    student = make_student(client, admin_headers, phone="+998901000005")
    student_headers = auth_headers(login(client, student["phone"], "pass123"))

    resp = client.put(
        "/api/v1/auth/change-password",
        headers=student_headers,
        json={"current_password": "pass123", "new_password": "newpass6"},
    )
    assert resp.status_code == 200, resp.text

    logs = client.get("/api/v1/admin/audit-logs", headers=superadmin_headers).json()["items"]
    entry = next(
        l for l in logs if l["action"] == "user.password_changed" and l["target_id"] == student["id"]
    )
    assert entry["target_type"] == "student"
    assert entry["actor_id"] == student["id"]
