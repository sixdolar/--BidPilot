"""pytest 公共夹具：默认临时 SQLite；设 TEST_DATABASE_URL 时跑真实 PostgreSQL。"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.session import Database
from app.main import create_app

OWNER_EMAIL = "owner@acme-corp.com"
OWNER_PASSWORD = "Owner@123456"


def _database_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """CI 的 postgres job 通过 TEST_DATABASE_URL 注入；本地保持零依赖 SQLite。"""
    external = os.environ.get("TEST_DATABASE_URL", "").strip()
    if external:
        return external
    db_path = tmp_path_factory.mktemp("agent-db") / "test.db"
    return f"sqlite+aiosqlite:///{db_path.as_posix()}"


@pytest.fixture(scope="session", autouse=True)
def _ignore_dotenv() -> Iterator[None]:
    """测试不读仓库根的 .env，也不继承 CI/本机导出的应用环境变量。

    否则"本机连了 PG/Redis"会悄悄改变单元测试的默认配置（例如
    `Settings(redis_url="")` 被 .env 或 `REDIS_URL` 覆盖），出现"CI 红、本机绿"。
    `TEST_DATABASE_URL` 是显式开关，保留它。
    """
    original_config = dict(Settings.model_config)
    Settings.model_config["env_file"] = None
    leaked = ("DATABASE_URL", "REDIS_URL", "RATE_LIMIT_BACKEND", "AUTO_CREATE_TABLES", "ENVIRONMENT")
    saved = {key: os.environ.pop(key) for key in leaked if key in os.environ}
    try:
        yield
    finally:
        Settings.model_config.clear()
        Settings.model_config.update(original_config)
        os.environ.update(saved)


@pytest.fixture(scope="session")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    database_url = _database_url(tmp_path_factory)
    external = bool(os.environ.get("TEST_DATABASE_URL", "").strip())
    if external:
        # 外部库可能是上一次跑剩的：先清空，保证 session 级测试从零开始
        asyncio.run(_drop_all(database_url))
    settings = Settings(
        environment="test",
        secret_key="test-secret-key-0123456789abcdef",
        database_url=database_url,
        auto_create_tables=True,
        allow_registration=True,
        bootstrap_tenant_name="测试企业",
        bootstrap_admin_email=OWNER_EMAIL,
        bootstrap_admin_password=OWNER_PASSWORD,
        llm_api_key="",
        rate_limit_per_minute=10_000,
        rate_limit_backend="memory",
        cors_origins=["*"],
    )
    application = create_app(settings)
    with TestClient(application) as test_client:
        yield test_client


async def _drop_all(url: str) -> None:
    db = Database(url)
    try:
        await db.drop_all()
    finally:
        await db.dispose()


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
