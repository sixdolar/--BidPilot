"""会话与流式对话测试（离线 Mock 模型，覆盖 SSE 与落库）。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from tests.conftest import parse_sse


def _wait_messages(
    client: TestClient, api_prefix: str, headers: dict[str, str], session_id: str, expected: int, timeout: float = 5.0
) -> list[dict]:
    deadline = time.time() + timeout
    messages: list[dict] = []
    while time.time() < deadline:
        response = client.get(f"{api_prefix}/sessions/{session_id}/messages", headers=headers)
        assert response.status_code == 200
        messages = response.json()
        if len(messages) >= expected:
            return messages
        time.sleep(0.05)
    return messages


def test_session_crud(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    created = client.post(f"{api_prefix}/sessions", json={"title": "季度复盘"}, headers=owner_headers)
    assert created.status_code == 201, created.text
    session = created.json()
    assert session["title"] == "季度复盘"
    assert session["message_count"] == 0

    listed = client.get(f"{api_prefix}/sessions", headers=owner_headers)
    assert listed.status_code == 200
    assert any(item["id"] == session["id"] for item in listed.json())

    renamed = client.patch(
        f"{api_prefix}/sessions/{session['id']}",
        json={"title": "季度复盘（归档）"},
        headers=owner_headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "季度复盘（归档）"

    deleted = client.delete(f"{api_prefix}/sessions/{session['id']}", headers=owner_headers)
    assert deleted.status_code == 204
    missing = client.get(f"{api_prefix}/sessions/{session['id']}/messages", headers=owner_headers)
    assert missing.status_code == 404


def test_chat_stream_and_persist(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    created = client.post(f"{api_prefix}/sessions", json={"title": "报销咨询"}, headers=owner_headers)
    session_id = created.json()["id"]

    response = client.post(
        f"{api_prefix}/chat",
        json={"message": "公司的报销流程是什么？", "session_id": session_id},
        headers=owner_headers,
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")

    events = parse_sse(response.text)
    names = [name for name, _ in events]
    assert "meta" in names
    assert "token" in names
    assert "done" in names
    assert "error" not in names

    meta = next(payload for name, payload in events if name == "meta")
    assert meta["session_id"] == session_id
    assert meta["created_session"] is False

    done = next(payload for name, payload in events if name == "done")
    assert "离线演示模式" in done["content"]
    assert done["message_id"] == meta["assistant_message_id"]

    messages = _wait_messages(client, api_prefix, owner_headers, session_id, expected=2)
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert "离线演示模式" in messages[1]["content"]
    assert messages[1]["meta"]["model"] == "deepseek-chat"


def test_chat_creates_session_when_missing(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    response = client.post(
        f"{api_prefix}/chat",
        json={"message": "创建一个新会话"},
        headers=owner_headers,
    )
    events = parse_sse(response.text)
    meta = next(payload for name, payload in events if name == "meta")
    assert meta["created_session"] is True
    assert meta["session_id"]

    listed = client.get(f"{api_prefix}/sessions", headers=owner_headers)
    assert any(item["id"] == meta["session_id"] for item in listed.json())


def test_chat_rejects_foreign_session(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    owner_session = client.post(f"{api_prefix}/sessions", json={"title": "机密会话"}, headers=owner_headers).json()

    registered = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "intruder@other-corp.com",
            "password": "Intruder@123456",
            "tenant_name": "别家公司",
        },
    )
    assert registered.status_code == 201
    attacker = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    response = client.post(
        f"{api_prefix}/chat",
        json={"message": "偷看别人的会话", "session_id": owner_session["id"]},
        headers=attacker,
    )
    assert response.status_code == 404

    messages = client.get(f"{api_prefix}/sessions/{owner_session['id']}/messages", headers=attacker)
    assert messages.status_code == 404
