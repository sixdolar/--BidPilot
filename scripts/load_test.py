"""简单的并发压测脚本：登录后对「检索 + 会话列表」混合打流量，输出分位延迟。

用法（服务需已启动）：
    .venv\\Scripts\\python.exe scripts\\load_test.py --total 200 --concurrency 20

说明：
- 只压非流式接口，SSE 对话的指标要单独看首 token 延迟与总时长；
- 结果用于找瓶颈（数据库、向量计算、锁竞争），不是基准测试工具；
- 默认读环境变量 AGENT_BASE_URL / AGENT_EMAIL / AGENT_PASSWORD。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_URL = os.getenv("AGENT_BASE_URL", "http://127.0.0.1:8099")
EMAIL = os.getenv("AGENT_EMAIL", "admin@example.com")
PASSWORD = os.getenv("AGENT_PASSWORD", "Admin@123456")


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


async def one_request(client: httpx.AsyncClient, token: str, counter: list[int]) -> tuple[float, bool]:
    started = time.perf_counter()
    counter[0] += 1
    headers = {"Authorization": f"Bearer {token}"}
    try:
        if counter[0] % 2 == 0:
            response = await client.post(
                "/api/v1/documents/search",
                json={"query": "住宿标准是多少", "top_k": 4},
                headers=headers,
            )
        else:
            response = await client.get("/api/v1/sessions", headers=headers)
        ok = response.status_code == 200
    except httpx.HTTPError:
        ok = False
    return (time.perf_counter() - started) * 1000, ok


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--total", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    args = parser.parse_args()

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30.0) as client:
        login = await client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
        if login.status_code != 200:
            print(f"登录失败：{login.status_code} {login.text[:200]}")
            return 1
        token = login.json()["access_token"]

    latencies: list[float] = []
    ok_count = 0
    counter = [0]
    semaphore = asyncio.Semaphore(args.concurrency)

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30.0) as client:

        async def worker() -> None:
            nonlocal ok_count
            async with semaphore:
                cost, ok = await one_request(client, token, counter)
                latencies.append(cost)
                ok_count += int(ok)

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(args.total)))
        elapsed = time.perf_counter() - started

    failed = args.total - ok_count
    print(
        f"请求数 {args.total}，并发 {args.concurrency}，失败 {failed}，耗时 {elapsed:.2f}s，"
        f"吞吐 {args.total / elapsed:.1f} req/s"
    )
    print(
        "延迟(ms)："
        f"avg={statistics.fmean(latencies):.1f} "
        f"p50={percentile(latencies, 0.50):.1f} "
        f"p95={percentile(latencies, 0.95):.1f} "
        f"p99={percentile(latencies, 0.99):.1f} "
        f"max={max(latencies):.1f}"
    )
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
