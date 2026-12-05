"""资质库接口：增删改查、过期标记与租户隔离。"""

from __future__ import annotations

from fastapi.testclient import TestClient

PAYLOAD = {
    "category": "certificate",
    "name": "ISO 27001 信息安全管理体系认证证书",
    "cert_no": "IS-2025-0815",
    "level": "认证范围：软件开发与运维",
    "holder": "示例企业",
    "issuer": "中国质量认证中心",
    "valid_until": "2024-01-31",
    "notes": "旧证，用于验证过期标记",
}


def test_qualification_crud(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    created = client.post(f"{api_prefix}/qualifications", json=PAYLOAD, headers=owner_headers)
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["name"] == PAYLOAD["name"]
    assert row["category_label"] == "资质证书"
    assert row["valid_until"] == "2024-01-31"
    assert row["expired"] is True

    listing = client.get(f"{api_prefix}/qualifications", headers=owner_headers)
    assert listing.status_code == 200
    assert any(item["id"] == row["id"] for item in listing.json())

    patched = client.patch(
        f"{api_prefix}/qualifications/{row['id']}",
        json={"level": "认证范围：平台集成", "valid_until": "2027-12-31"},
        headers=owner_headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["level"] == "认证范围：平台集成"
    assert patched.json()["valid_until"] == "2027-12-31"
    assert patched.json()["expired"] is False

    deleted = client.delete(f"{api_prefix}/qualifications/{row['id']}", headers=owner_headers)
    assert deleted.status_code == 204
    assert (
        client.patch(f"{api_prefix}/qualifications/{row['id']}", json={"level": "x"}, headers=owner_headers).status_code
        == 404
    )


def test_qualification_validation(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    missing_name = client.post(f"{api_prefix}/qualifications", json={"category": "certificate"}, headers=owner_headers)
    assert missing_name.status_code == 422
    empty_name = client.post(
        f"{api_prefix}/qualifications", json={"category": "certificate", "name": "  "}, headers=owner_headers
    )
    assert empty_name.status_code == 422
    bad_category = client.post(
        f"{api_prefix}/qualifications", json={"category": "license", "name": "营业执照"}, headers=owner_headers
    )
    assert bad_category.status_code == 422


def test_qualifications_are_tenant_scoped(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    created = client.post(f"{api_prefix}/qualifications", json=PAYLOAD, headers=owner_headers)
    assert created.status_code == 201, created.text
    qualification_id = created.json()["id"]

    registered = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "qual-vendor@vendor-corp.com",
            "password": "Vendor@123456",
            "tenant_name": "资质隔离测试公司",
        },
    )
    assert registered.status_code == 201, registered.text
    other = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    assert client.get(f"{api_prefix}/qualifications", headers=other).json() == []
    assert (
        client.patch(f"{api_prefix}/qualifications/{qualification_id}", json={"level": "x"}, headers=other).status_code
        == 404
    )
    assert client.delete(f"{api_prefix}/qualifications/{qualification_id}", headers=other).status_code == 404

    assert client.delete(f"{api_prefix}/qualifications/{qualification_id}", headers=owner_headers).status_code == 204
