"""端到端冒烟脚本：对已启动的服务跑一遍关键链路。

覆盖：健康检查 → 登录 → 建会话 → SSE 流式对话 → 文档上传 → 知识库检索 →
管理台统计 → Prometheus 指标。用法：

    python scripts/smoke_test.py --base-url http://127.0.0.1:8099

退出码 0 表示全部通过；任一步失败会打印原因并返回 1。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DOC = """差旅报销制度

1. 员工出差需提前在 OA 提交申请，经直属主管与财务审批。
2. 市内交通凭发票报销，单次不超过 200 元。
3. 住宿标准：一线城市每晚 600 元，其他城市 400 元。
4. 报销在出差结束后 15 个工作日内提交。
"""


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        name = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if name and data:
            try:
                events.append((name, json.loads(data)))
            except json.JSONDecodeError:
                events.append((name, {"raw": data}))
    return events


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8099")
    parser.add_argument("--email", default="admin@example.com")
    parser.add_argument("--password", default="Admin@123456")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    api = f"{base}/api/v1"
    sample_path = ROOT / "data" / "smoke_doc.txt"
    sample_path.write_text(SAMPLE_DOC, encoding="utf-8")

    with httpx.Client(timeout=60.0) as client:
        health = client.get(f"{base}/healthz")
        assert health.status_code == 200, health.text
        print(f"[1/7] healthz ok: {health.json()}")

        ready = client.get(f"{base}/readyz")
        assert ready.status_code == 200, ready.text
        print(f"[2/7] readyz ok: {ready.json()}")

        login = client.post(f"{api}/auth/login", json={"email": args.email, "password": args.password})
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        user = login.json()["user"]
        print(f"[3/7] login ok: {user['email']} role={user['role']} tenant={user['tenant_name']}")
        headers = {"Authorization": f"Bearer {token}"}

        session = client.post(f"{api}/sessions", headers=headers, json={"title": "冒烟测试"})
        assert session.status_code == 201, session.text
        session_id = session.json()["id"]
        print(f"[4/7] session ok: {session_id}")

        events: list[tuple[str, dict]] = []
        with client.stream(
            "POST",
            f"{api}/chat",
            headers=headers,
            json={"session_id": session_id, "message": "你好，请用一句话说明你能做什么？"},
        ) as response:
            assert response.status_code == 200, response.read().decode("utf-8", "replace")
            buffer = response.read().decode("utf-8")
            events = parse_sse(buffer)
        names = [name for name, _ in events]
        assert "meta" in names, names
        assert "done" in names, names
        done = next(payload for name, payload in events if name == "done")
        assert done["content"], "回答为空"
        print(f"[5/7] chat ok: events={names} chars={len(done['content'])}")
        print(f"      回答：{done['content'][:60]}")

        sample_path.write_text(SAMPLE_DOC, encoding="utf-8")
        with sample_path.open("rb") as handle:
            uploaded = client.post(
                f"{api}/documents",
                headers=headers,
                files={"file": (sample_path.name, handle, "text/plain")},
            )
        assert uploaded.status_code == 201, uploaded.text
        document = uploaded.json()
        print(f"[6/7] upload ok: {document['title']} chunks={document.get('chunk_count')}")

        hits = client.post(
            f"{api}/documents/search",
            headers=headers,
            json={"query": "住宿标准是多少", "top_k": 3},
        )
        assert hits.status_code == 200, hits.text
        rows = hits.json()["hits"]
        assert rows, "检索没有命中"
        print(f"[7/7] search ok: {len(rows)} hits, top score={rows[0]['score']:.3f}")

        stats = client.get(f"{api}/admin/stats", headers=headers)
        assert stats.status_code == 200, stats.text
        print(f"      统计：{json.dumps(stats.json(), ensure_ascii=False)}")

        metrics = client.get(f"{base}/metrics")
        assert metrics.status_code == 200, metrics.text
        lines = [line for line in metrics.text.splitlines() if line.startswith("agent_")]
        print("      指标：" + "；".join(lines[:5]))

        sessions = client.get(f"{api}/sessions", headers=headers)
        assert sessions.status_code == 200, sessions.text
        print(f"      会话列表：{len(sessions.json())} 条")

    print("\n冒烟测试全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
