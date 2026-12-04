"""认证与基础路由测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD


def test_health_and_root(client: TestClient) -> None:
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"

    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["service"]


def test_login_and_me(client: TestClient, api_prefix: str) -> None:
    response = client.post(
        f"{api_prefix}/auth/login",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["token_type"] == "bearer"
    assert payload["user"]["role"] == "owner"
    assert payload["user"]["tenant_name"] == "测试企业"

    me = client.get(
        f"{api_prefix}/auth/me",
        headers={"Authorization": f"Bearer {payload['access_token']}"},
    )
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == OWNER_EMAIL
    assert body["tenant_name"] == "测试企业"
    assert body["created_at"]


def test_login_failure_uses_error_envelope(client: TestClient, api_prefix: str) -> None:
    response = client.post(
        f"{api_prefix}/auth/login",
        json={"email": OWNER_EMAIL, "password": "wrong-password"},
    )
    assert response.status_code == 401
    error = response.json()["error"]
    assert error["code"] == "HTTP_401"
    assert error["request_id"]


def test_register_creates_tenant_and_owner(client: TestClient, api_prefix: str) -> None:
    response = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "founder@acme-corp.com",
            "password": "Founder@123456",
            "tenant_name": "Acme 科技",
            "display_name": "创始人",
        },
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["user"]["role"] == "owner"
    assert payload["user"]["tenant_name"] == "Acme 科技"
    assert payload["user"]["tenant_id"]

    duplicate = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "founder@acme-corp.com",
            "password": "Founder@123456",
            "tenant_name": "Acme 科技二部",
        },
    )
    assert duplicate.status_code == 409


def test_validation_error_envelope(client: TestClient, api_prefix: str) -> None:
    response = client.post(
        f"{api_prefix}/auth/register",
        json={"email": "not-an-email", "password": "123", "tenant_name": "x"},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"


def test_protected_route_requires_token(client: TestClient, api_prefix: str) -> None:
    response = client.get(f"{api_prefix}/sessions")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
