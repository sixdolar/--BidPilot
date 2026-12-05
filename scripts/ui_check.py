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

import httpx
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

QUALS = [
    {
        "category": "certificate",
        "name": "ISO 27001 信息安全管理体系认证证书",
        "cert_no": "IS-2025-0815",
        "level": "认证范围：软件开发与运维",
        "holder": "示例企业",
        "issuer": "中国质量认证中心",
        "valid_until": "2027-08-15",
    },
    {
        "category": "certificate",
        "name": "CMMI 三级认证",
        "cert_no": "CMMI-3-2024",
        "level": "成熟度三级",
        "holder": "示例企业",
        "issuer": "CMMI Institute",
        "valid_until": "2027-05-01",
    },
    {
        "category": "performance",
        "name": "某市政务云平台建设项目（合同额 486 万元）",
        "level": "2024 年",
        "holder": "示例企业",
        "valid_until": None,
    },
    {
        "category": "personnel",
        "name": "PMP 项目管理专业人士",
        "holder": "张伟",
        "issuer": "PMI",
        "valid_until": "2027-03-01",
    },
    {
        "category": "certificate",
        "name": "信息安全管理体系旧版认证",
        "cert_no": "IS-2021-0001",
        "holder": "示例企业",
        "valid_until": "2024-01-31",
    },
]


def seed_qualifications(base_url: str, email: str, password: str) -> None:
    """通过 API 补齐演示资质，保证截图里资质库为空也能一次跑通。"""
    with httpx.Client(base_url=base_url, timeout=30) as client:
        token = client.post("/api/v1/auth/login", json={"email": email, "password": password}).json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        existing = {row["name"] for row in client.get("/api/v1/qualifications").json()}
        for item in QUALS:
            if item["name"] not in existing:
                client.post("/api/v1/qualifications", json=item)
        total = len(client.get("/api/v1/qualifications").json())
        print(f"资质库：{total} 条")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8099")
    parser.add_argument("--email", default="admin@example.com")
    parser.add_argument("--password", default="Admin@123456")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    seed_qualifications(args.base_url, args.email, args.password)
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

        # 标书：优先复用已解析项目，没有就上传一份 → 等真实模型抽取 → 截图要求清单
        page.click(".tab[data-tab='bid']")
        page.wait_for_timeout(400)
        tender = DATA / "tender_sample.docx"
        if not tender.exists():
            subprocess.run([sys.executable, str(ROOT / "scripts" / "make_tender_sample.py")], check=True)
        existing = page.query_selector("#bid-list .doc-item[data-bid]")
        if existing:
            existing.click()
        else:
            page.set_input_files("#bid-file", str(tender))
            page.fill("#bid-name", "政务云数据中台（二期）")
            page.click("#bid-upload")
        page.wait_for_selector("#bid-reqs .req", timeout=180000)
        page.wait_for_timeout(3200)
        reqs = len(page.query_selector_all("#bid-reqs .req"))
        print(f"标书：抽取到 {reqs} 条要求")
        page.eval_on_selector("#bid-reqs", "el => (el.scrollTop = 0)")
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(600)
        page.screenshot(path=str(DATA / "ui-bid.png"), full_page=False)

        # 合规自检：填投标信息 → 规则引擎判定（规则由解析阶段后台抽取）
        page.wait_for_selector("#fact-price_wan", timeout=60000)
        page.wait_for_function("() => document.querySelectorAll('.compliance-item').length >= 1", timeout=90000)
        page.fill("#fact-price_wan", "500")
        page.fill("#fact-duration_days", "110")
        page.fill("#fact-validity_days", "120")
        page.fill("#fact-warranty_years", "3")
        page.fill("#fact-deposit_wan", "5")
        page.click("#fact-save")
        page.wait_for_function("() => document.querySelectorAll('.compliance-item').length >= 1", timeout=60000)
        page.wait_for_timeout(3200)
        counts_line = page.inner_text("#bid-compliance .card-body .row.wrap")
        print("合规自检：" + " ".join(counts_line.split()))
        page.screenshot(path=str(DATA / "ui-bid-compliance.png"), full_page=False)

        # 资质自查 + 应答草稿（真实模型，耗时取决于条目数）
        # 上一轮跑完的文案与这一轮完成时相同，用"是否见过运行中"来区分。
        page.evaluate("() => { window.__sawRunning = false; }")
        page.click("#bid-check")
        page.wait_for_function(
            "() => { const t = document.querySelector('#bid-task')?.textContent || '';"
            " if (t.includes('自查中')) window.__sawRunning = true;"
            " return window.__sawRunning && t.includes('自查完成')"
            " && document.querySelectorAll('#bid-summary .tag').length >= 4; }",
            timeout=180000,
        )
        page.wait_for_timeout(600)
        tags = [el.inner_text() for el in page.query_selector_all("#bid-summary .tag")]
        print("自查结果：" + " / ".join(tags))
        page.wait_for_timeout(3000)
        page.screenshot(path=str(DATA / "ui-bid-check.png"), full_page=False)

        page.evaluate("() => { window.__sawRunning = false; }")
        page.click("#bid-drafts")
        page.wait_for_function(
            "() => { const t = document.querySelector('#bid-task')?.textContent || '';"
            " if (t.includes('草稿生成中')) window.__sawRunning = true;"
            " return window.__sawRunning && t.includes('草稿完成'); }",
            timeout=420000,
        )
        print("草稿：" + page.inner_text("#bid-task"))
        first_draft = page.query_selector("#bid-reqs .draft")
        if first_draft:
            first_draft.scroll_into_view_if_needed()
            page.wait_for_timeout(500)
        page.wait_for_timeout(3000)
        page.screenshot(path=str(DATA / "ui-bid-draft.png"), full_page=False)

        # 草稿生成后再导出，下载到的底稿才包含逐条应答
        with page.expect_download(timeout=60000) as download_info:
            page.click("#bid-export")
        download = download_info.value
        export_path = DATA / "export_ui.docx"
        download.save_as(str(export_path))
        print(f"导出：{download.suggested_filename} {export_path.stat().st_size} 字节")

        page.click(".tab[data-tab='quals']")
        page.wait_for_timeout(3600)
        quals = len(page.query_selector_all("#qual-list .doc-item"))
        print(f"资质库：{quals} 条")
        page.screenshot(path=str(DATA / "ui-quals.png"), full_page=False)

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
