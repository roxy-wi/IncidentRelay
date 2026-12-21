from app.login import create_access_token
from app.modules.db.models import User


def test_profile_stores_all_shift_messengers_together(client, auth_headers, admin_user):
    def update(data):
        response = client.put("/api/profile", json=data, headers=auth_headers)
        assert response.status_code == 200
        return response.get_json()

    initial = client.get("/api/profile", headers=auth_headers).get_json()
    assert initial["shift_messengers"] == []
    assert "notify_oncall_shift_start_mattermost" not in initial
    assert update({"shift_messengers": ["slack", "mattermost", "mattermost"]})["shift_messengers"] == [
        "mattermost", "slack",
    ]
    assert User.get_by_id(admin_user.id).shift_messengers == ["mattermost", "slack"]
    assert update({"shift_reminder_minutes": 30})["shift_messengers"] == ["mattermost", "slack"]
    assert update({"shift_messengers": ["slack"]})["shift_messengers"] == ["slack"]
    assert update({"shift_messengers": []})["shift_messengers"] == []
    assert client.get("/api/profile", headers=auth_headers).get_json()["shift_messengers"] == []
    rejected = client.put("/api/profile", headers=auth_headers, json={"notify_oncall_shift_start_mattermost": True})
    assert rejected.status_code == 400


def test_update_profile_can_disable_oncall_shift_email_notifications(client, auth_headers):
    response = client.put(
        "/api/profile",
        json={
            "notify_oncall_shift_start_email": False,
            "notify_oncall_shift_end_email": False,
        },
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["notify_oncall_shift_start_email"] is False
    assert data["notify_oncall_shift_end_email"] is False


def test_admin_and_profile_share_max_contact(client, admin_headers):
    contact = "9007199254740993"
    payload = {"username": "max-contact", "max_user_id": contact}
    created = client.post("/api/admin/users", headers=admin_headers, json=payload)
    assert created.status_code == 201
    assert created.json["max_user_id"] == contact
    user = User.get_by_id(created.json["id"])
    headers = {"Authorization": f"Bearer {create_access_token(user)[0]}"}
    url = f"/api/admin/users/{user.id}"
    assert client.get("/api/profile", headers=headers).json["max_user_id"] == contact

    # Older admin clients omit the new contact when editing the account.
    edited = client.put(url, headers=admin_headers, json={"username": user.username, "display_name": "Duty"})
    assert edited.status_code == 200
    assert edited.json["max_user_id"] == contact
    assert client.put(url, headers=admin_headers, json={**payload, "max_user_id": "-123"}).status_code == 400
    changed = client.put("/api/profile", headers=headers, json={"max_user_id": "42"})
    assert changed.status_code == 400
    assert client.get(url, headers=admin_headers).json["max_user_id"] == contact
    cleared = client.put(url, headers=admin_headers, json={**payload, "max_user_id": None})
    assert cleared.status_code == 200
    assert client.get("/api/profile", headers=headers).json["max_user_id"] is None
