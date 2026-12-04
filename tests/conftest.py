"""pytest 公共夹具：临时 SQLite + 完整应用生命周期。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

OWNER_EMAIL = "owner@acme-corp.com"
OWNER_PASSWORD = "Owner@123456"


@pytest.fixture(scope="session")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    db_path = tmp_path_factory.mktemp("agent-db") / "test.db"
    settings = Settings(
        environment="test",
        secret_key="test-secret-key-0123456789abcdef",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        allow_registration=True,
        bootstrap_tenant_name="测试企业",
        bootstrap_admin_email=OWNER_EMAIL,
        bootstrap_admin_password=OWNER_PASSWORD,
        llm_api_key="",
        rate_limit_per_minute=10_000,
        cors_origins=["*"],
    )
    application = create_app(settings)
    with TestClient(application) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def api_prefix(client: TestClient) -> str:
    return client.app.state.settings.api_prefix


@pytest.fixture(scope="session")
def owner_headers(client: TestClient, api_prefix: str) -> dict[str, str]:
    response = client.post(
        f"{api_prefix}/auth/login",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def login(client: TestClient, api_prefix: str, email: str, password: str) -> dict[str, str]:
    response = client.post(f"{api_prefix}/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    """把 SSE 响应体解析成 (event, data) 列表。"""
    events: list[tuple[str, dict[str, Any]]] = []
    normalized = text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if not name:
            continue
        payload = json.loads("\n".join(data_lines)) if data_lines else {}
        events.append((name, payload))
    return events
