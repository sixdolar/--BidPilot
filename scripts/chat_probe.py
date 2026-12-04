"""对话探针：向运行中的服务发一条消息，打印 SSE 事件时间线与用量。

用途：
- 接入真实模型后验证流式输出、工具调用、token 统计是否正常；
- 排查"首 token 很慢/没有工具调用/回答为空"时，先跑它看事件序列。

用法：
    .venv\\Scripts\\python.exe scripts\\chat_probe.py --prompt "知识库里差旅住宿标准是多少？"
    .venv\\Scripts\\python.exe scripts\\chat_probe.py --prompt "你好" --no-tools
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_URL = os.getenv("AGENT_BASE_URL", "http://127.0.0.1:8099")
EMAIL = os.getenv("AGENT_EMAIL", "admin@example.com")
PASSWORD = os.getenv("AGENT_PASSWORD", "Admin@123456")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--session-id", default="")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    with httpx.Client(base_url=BASE_URL, timeout=30.0) as client:
        login = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
        if login.status_code != 200:
            print(f"登录失败：{login.status_code} {login.text[:200]}")
            return 1
        token = login.json()["access_token"]

        payload = {"message": args.prompt}
        if args.session_id:
            payload["session_id"] = args.session_id

        started = time.perf_counter()
        first_token_at: float | None = None
        events: list[str] = []
        answer: list[str] = []
        tool_calls: list[str] = []
        usage: dict[str, int] = {}

        with client.stream(
            "POST",
            "/api/v1/chat",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=args.timeout,
        ) as response:
            if response.status_code != 200:
                print(f"HTTP {response.status_code}: {response.read().decode('utf-8', 'replace')[:400]}")
                return 2
            session_id = ""
            current_event = ""
            for line in response.iter_lines():
                if not line:
                    continue
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                    events.append(current_event)
                elif line.startswith("data:"):
                    raw = line.split(":", 1)[1].strip()
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if current_event == "meta":
                        session_id = data.get("session_id", "")
                        print(
                            f"[meta] session={session_id} model={data.get('model')} "
                            f"created={data.get('created_session')}"
                        )
                    elif current_event == "token":
                        if first_token_at is None:
                            first_token_at = time.perf_counter()
                            print(f"[首 token] {round((first_token_at - started) * 1000)} ms")
                        answer.append(data.get("text", ""))
                    elif current_event == "tool_start":
                        tool_calls.append(data.get("name", ""))
                        print(f"[tool_start] {data.get('name')} input={data.get('input')}")
                    elif current_event == "tool_end":
                        print(f"[tool_end] {data.get('name')} preview={str(data.get('preview'))[:120]}")
                    elif current_event == "done":
                        usage = data.get("usage", {})
                        print(f"[done] tools={data.get('tools')} usage={usage}")
                    elif current_event == "error":
                        print(f"[error] {data.get('message')}")

        elapsed = (time.perf_counter() - started) * 1000
        text = "".join(answer)
        print("\n--- 回答 ---")
        print(text[:800])
        print("\n--- 统计 ---")
        print(f"事件序列 {events}")
        print(f"工具调用 {tool_calls or '无'}")
        first = round(first_token_at - started, 2) if first_token_at else "无"
        print(f"首 token {first} s，总耗时 {round(elapsed / 1000, 2)} s")
        print(f"usage {usage}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
