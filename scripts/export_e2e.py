"""导出 Word 底稿的真实模型 E2E：登录 → 取已有项目 → 下载 docx → 打印结构。"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import httpx
from docx import Document

BASE = os.environ.get("BASE", "http://127.0.0.1:8099")
EMAIL = os.environ.get("EMAIL", "admin@example.com")
PASSWORD = os.environ.get("PASSWORD", "Admin@123456")
OUT = Path(__file__).resolve().parent.parent / "data" / "export_e2e.docx"


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=120) as client:
        login = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        projects = client.get("/api/v1/bid/projects", headers=headers).json()
        ready = [item for item in projects if item["status"] == "ready"]
        if not ready:
            print("没有 ready 项目，请先上传并解析")
            return 1
        project = ready[0]
        print(f"项目：{project['name']} status={project['status']}")

        detail = client.get(f"/api/v1/bid/projects/{project['id']}", headers=headers).json()
        state = f"check={detail['check'].get('state')}，draft={detail['draft'].get('state')}"
        print(f"要求 {len(detail['requirements'])} 条，{state}")

        response = client.get(f"/api/v1/bid/projects/{project['id']}/export", headers=headers)
        response.raise_for_status()
        OUT.write_bytes(response.content)
        print(f"下载 {len(response.content)} 字节，content-type={response.headers['content-type']}")

    document = Document(io.BytesIO(OUT.read_bytes()))
    headings = [paragraph.text for paragraph in document.paragraphs if paragraph.style.name.startswith("Heading")]
    tables = len(document.tables)
    print(
        f"章节 {len(headings)} 个：{[h for h in headings if h.startswith(('一', '二', '三', '四', '五', '六', '七'))]}"
    )
    print(f"表格 {tables} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
