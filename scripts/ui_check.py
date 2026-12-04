"""控制台 UI 冒烟（开发期验证用，依赖 playwright + 本机 Edge）。

    python scripts/ui_check.py --base-url http://127.0.0.1:8099

会依次：登录 → 新建会话 → 发送消息并等待流式回答 → 截图对话页 → 切到知识库、管理台截图。
截图保存在 data/ui-*.png。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8099")
    parser.add_argument("--email", default="admin@example.com")
    parser.add_argument("--password", default="Admin@123456")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    DATA.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=not args.headed)
        page = browser.new_page(viewport={"width": 1360, "height": 900})
        page.goto(f"{args.base_url}/console/", wait_until="networkidle")
        page.wait_for_timeout(300)
        page.screenshot(path=str(DATA / "ui-login.png"), full_page=False)
        page.fill("#email", args.email)
        page.fill("#password", args.password)
        page.click("#login-btn")
        page.wait_for_selector("#app:not(.hidden)", timeout=15000)
        tenant = page.inner_text("#tenant-pill")
        who = page.inner_text("#who")
        print(f"登录成功：tenant={tenant} who={who}")

        page.click("#new-session")
        page.fill("#message", "请用一句话介绍你能做什么？")
        page.press("#message", "Enter")
        page.wait_for_function(
            "() => Array.from(document.querySelectorAll('.msg.assistant .bubble'))"
            ".some(el => el.textContent.length > 20)",
            timeout=30000,
        )
        page.wait_for_timeout(600)
        bubble = page.inner_text(".msg.assistant .bubble")
        print(f"回答：{bubble[:50]}…")
        assert "离线演示模式" in bubble or len(bubble) > 10, bubble
        page.screenshot(path=str(DATA / "ui-chat.png"), full_page=False)

        page.click(".tab[data-tab='docs']")
        page.wait_for_timeout(500)
        if not page.query_selector("#doc-list .doc-item"):
            sample = DATA / "smoke_doc.txt"
            sample.write_text(
                "差旅报销制度\n\n1. 员工出差需提前在 OA 提交申请，经直属主管与财务审批。\n"
                "2. 市内交通凭发票报销，单次不超过 200 元。\n"
                "3. 住宿标准：一线城市每晚 600 元，其他城市 400 元。\n"
                "4. 报销在出差结束后 15 个工作日内提交。\n",
                encoding="utf-8",
            )
            page.set_input_files("#doc-file", str(sample))
            page.click("#upload-btn")
            page.wait_for_selector("#doc-list .doc-item", timeout=20000)
            print("知识库：已通过界面完成一次文档上传")
        page.click("#search-input")
        page.fill("#search-input", "住宿标准是多少")
        page.click("#search-btn")
        page.wait_for_timeout(3000)
        hits = page.query_selector_all(".hit")
        print(f"知识库检索命中：{len(hits)} 条")
        page.screenshot(path=str(DATA / "ui-docs.png"), full_page=False)

        # 标书：上传招标文件 → 等真实模型抽取 → 截图要求清单
        page.click(".tab[data-tab='bid']")
        page.wait_for_timeout(400)
        tender = DATA / "tender_sample.docx"
        if not tender.exists():
            subprocess.run([sys.executable, str(ROOT / "scripts" / "make_tender_sample.py")], check=True)
        page.set_input_files("#bid-file", str(tender))
        page.fill("#bid-name", "政务云数据中台（二期）")
        page.click("#bid-upload")
        page.wait_for_selector("#bid-reqs .req", timeout=180000)
        page.wait_for_timeout(3200)
        reqs = len(page.query_selector_all("#bid-reqs .req"))
        print(f"标书：抽取到 {reqs} 条要求")
        page.screenshot(path=str(DATA / "ui-bid.png"), full_page=False)

        page.click(".tab[data-tab='admin']")
        page.wait_for_timeout(1300)
        stats = page.inner_text("#stat-grid").replace("\n", " ")
        users = len(page.query_selector_all("#user-rows tr"))
        print(f"管理台：{stats} / 成员行={users}")
        page.screenshot(path=str(DATA / "ui-admin.png"), full_page=False)

        page.click(".tab[data-tab='chat']")
        page.wait_for_timeout(300)
        browser.close()
    print("UI 冒烟通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
