"""管理后台：成员管理、权限边界、审计与统计。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import login


def test_member_management_and_permissions(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    created = client.post(
        f"{api_prefix}/admin/users",
        json={
            "email": "member@acme-corp.com",
            "password": "Member@123456",
            "display_name": "普通成员",
            "role": "member",
        },
        headers=owner_headers,
    )
    assert created.status_code == 201, created.text
    member = created.json()
    assert member["role"] == "member"

    member_headers = login(client, api_prefix, "member@acme-corp.com", "Member@123456")
    forbidden = client.get(f"{api_prefix}/admin/users", headers=member_headers)
    assert forbidden.status_code == 403

    promoted = client.patch(
        f"{api_prefix}/admin/users/{member['id']}",
        json={"role": "admin"},
        headers=owner_headers,
    )
    assert promoted.status_code == 200
    assert promoted.json()["role"] == "admin"

    disabled = client.patch(
        f"{api_prefix}/admin/users/{member['id']}",
        json={"is_active": False},
        headers=owner_headers,
    )
    assert disabled.status_code == 200
    assert disabled.json()["is_active"] is False

    blocked = client.post(
        f"{api_prefix}/auth/login",
        json={"email": "member@acme-corp.com", "password": "Member@123456"},
    )
    assert blocked.status_code == 403


def test_admin_cannot_create_admin(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    client.post(
        f"{api_prefix}/admin/users",
        json={"email": "manager@acme-corp.com", "password": "Manager@123456", "role": "admin"},
        headers=owner_headers,
    )
    manager_headers = login(client, api_prefix, "manager@acme-corp.com", "Manager@123456")

    response = client.post(
        f"{api_prefix}/admin/users",
        json={"email": "another-admin@acme-corp.com", "password": "Another@123456", "role": "admin"},
        headers=manager_headers,
    )
    assert response.status_code == 403


def test_cannot_modify_owner(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    me = client.get(f"{api_prefix}/auth/me", headers=owner_headers).json()
    response = client.patch(
        f"{api_prefix}/admin/users/{me['id']}",
        json={"is_active": False},
        headers=owner_headers,
    )
    assert response.status_code == 403


def test_audit_and_stats(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    audit = client.get(f"{api_prefix}/admin/audit?limit=20", headers=owner_headers)
    assert audit.status_code == 200
    entries = audit.json()
    assert entries
    assert {"action", "status", "ip", "created_at"} <= set(entries[0])

    stats = client.get(f"{api_prefix}/admin/stats", headers=owner_headers)
    assert stats.status_code == 200
    body = stats.json()
    assert body["users"] >= 1
    assert body["sessions"] >= 0
    assert set(body) == {"users", "sessions", "messages", "documents"}


def test_metrics_endpoint(client: TestClient) -> None:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "agent_requests_total" in response.text
    assert "agent_chat_requests_total" in response.text
