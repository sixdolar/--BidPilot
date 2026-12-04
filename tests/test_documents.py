"""知识库上传、检索与删除测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

POLICY_TEXT = """# 差旅报销制度

第一条 员工出差前需在系统中提交出差申请，经直属主管审批后方可出行。

第二条 交通费按实际发生额报销，高铁二等座、经济舱为默认标准。

第三条 住宿费按城市等级限额：一线城市每晚不超过 600 元，其他城市不超过 400 元。

第四条 报销流程：整理发票 → 填写报销单 → 主管审批 → 财务复核 → 打款，通常在 5 个工作日内完成。
"""


def test_upload_search_delete(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    uploaded = client.post(
        f"{api_prefix}/documents",
        headers=owner_headers,
        files={"file": ("travel-policy.md", POLICY_TEXT.encode("utf-8"), "text/markdown")},
        data={"title": "差旅报销制度"},
    )
    assert uploaded.status_code == 201, uploaded.text
    document = uploaded.json()
    assert document["title"] == "差旅报销制度"
    assert document["status"] == "ready"
    assert document["chunk_count"] >= 1

    listed = client.get(f"{api_prefix}/documents", headers=owner_headers)
    assert listed.status_code == 200
    assert any(item["id"] == document["id"] for item in listed.json())

    searched = client.post(
        f"{api_prefix}/documents/search",
        json={"query": "报销流程是什么", "top_k": 3},
        headers=owner_headers,
    )
    assert searched.status_code == 200
    hits = searched.json()["hits"]
    assert hits, "本地哈希向量应能召回同措辞片段"
    assert hits[0]["document_id"] == document["id"]
    assert 0.0 <= hits[0]["score"] <= 1.0

    deleted = client.delete(f"{api_prefix}/documents/{document['id']}", headers=owner_headers)
    assert deleted.status_code == 204
    remaining = client.get(f"{api_prefix}/documents", headers=owner_headers).json()
    assert all(item["id"] != document["id"] for item in remaining)


def test_upload_rejects_unsupported_type(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    response = client.post(
        f"{api_prefix}/documents",
        headers=owner_headers,
        files={"file": ("virus.exe", b"MZ\x90\x00binary", "application/octet-stream")},
        data={"title": "可执行文件"},
    )
    assert response.status_code == 400
    assert "txt" in response.json()["error"]["message"]


def test_documents_are_tenant_isolated(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    client.post(
        f"{api_prefix}/documents",
        headers=owner_headers,
        files={"file": ("secret.txt", "内部机密：季度营收目标".encode(), "text/plain")},
        data={"title": "内部机密"},
    )
    registered = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "outsider@vendor-corp.com",
            "password": "Outsider@123456",
            "tenant_name": "供应商",
        },
    )
    outsider = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    listed = client.get(f"{api_prefix}/documents", headers=outsider)
    assert listed.status_code == 200
    assert listed.json() == []

    searched = client.post(
        f"{api_prefix}/documents/search",
        json={"query": "季度营收目标"},
        headers=outsider,
    )
    assert searched.status_code == 200
    assert searched.json()["hits"] == []
