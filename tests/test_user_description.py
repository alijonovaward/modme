from tests.conftest import make_staff, make_student


def test_updating_a_students_description(client, admin_headers):
    student = make_student(client, admin_headers, phone="+998901300001")
    assert student["description"] is None

    resp = client.put(
        f"/api/v1/students/{student['id']}",
        headers=admin_headers,
        json={
            "full_name": student["full_name"],
            "phone": student["phone"],
            "description": "Palonchi maktabidan kelgan",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["description"] == "Palonchi maktabidan kelgan"

    # Clearing it (omitting/None) must clear the stored note too.
    resp = client.put(
        f"/api/v1/students/{student['id']}",
        headers=admin_headers,
        json={"full_name": student["full_name"], "phone": student["phone"]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["description"] is None


def test_updating_a_staff_members_description(client, superadmin_headers):
    teacher = make_staff(client, superadmin_headers, role="teacher", phone="+998901300002")
    assert teacher["description"] is None

    resp = client.put(
        f"/api/v1/admin/users/{teacher['id']}",
        headers=superadmin_headers,
        json={
            "full_name": teacher["full_name"],
            "phone": teacher["phone"],
            "teacher_percentage": teacher["teacher_percentage"],
            "description": "Falonchi universitetidan",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["description"] == "Falonchi universitetidan"
