"""下载公开招标文件 PDF 并抽取文本，供评测集取材。

用法：python scripts/fetch_tenders.py
输出：data/real_tenders/<name>.pdf 与 .txt（已加入 .gitignore）
"""

import io
import urllib.request
from pathlib import Path

from pypdf import PdfReader

OUT = Path(__file__).resolve().parent.parent / "data" / "real_tenders"
OUT.mkdir(parents=True, exist_ok=True)

CANDIDATES = {
    "henan-songxian": "https://zfcg.henan.gov.cn/cmsweb35rc67w/lyssx/rootfiles/2026/12/03/f141d9a5d2f74ef19ac0a60526fa905c.pdf",
    "hangzhou-health": "http://download.ccgp.gov.cn/oss/download?uuid=1B63F38640FA5F99982A975407D608",
    "hefei-goods": (
        "https://ggzy.hefei.gov.cn/EpointWebBuilder/WebbuilderMIS/attach/downloadZtbAttach.jspx"
        "?attachGuid=06086f5e-11c6-425b-8925-301d58cede4f&appUrlFlag=ztbAttach"
        "&siteGuid=7eb5f7f1-9041-43ad-8e13-8fcb82ea831a"
    ),
    "hetian-travel": (
        "https://zcy-gov-open-doc.oss-cn-north-2-gov-1.aliyuncs.com/1023FP/650106/10013385845"
        "/202611/b01cf965-0a6e-41ba-bc36-72dede23b56a.pdf"
    ),
    "zjnu-equipment": (
        "https://zcy-gov-open-doc.oss-cn-north-2-gov-1.aliyuncs.com/1024FPA/339900/10013929317"
        "/20269/e4f0478d-b48a-4827-90bd-09a8a4f6f326.pdf"
    ),
    "ningbo-consulting": (
        "https://zcy-gov-open-doc.oss-cn-north-2-gov-1.aliyuncs.com/1023FP/330205/10013387118"
        "/20262/d8b8175a-810f-422a-bb3c-bd6cc01771bf.pdf"
    ),
    "zhengzhou-service": (
        "https://yichuan.zfcg.henan.gov.cn/cmsweb35rc67w/zhengzhou/rootfiles/2026/11/24"
        "/54e052c46a464b318d5cf4d008f80244.pdf"
    ),
    "bengbu-special-edu": (
        "https://ggzy.bengbu.gov.cn/EpointWebBuilder5_1/pages/webbuildermis/attach/downloadztbattach"
        "?attachGuid=2a4a6f31-57cb-4c4d-82f3-ae0dd288a603&appUrlFlag=ztb001"
        "&siteGuid=7eb5f7f1-9041-43ad-8e13-8fcb82ea831a"
    ),
}


def main() -> None:
    for name, url in CANDIDATES.items():
        target = OUT / f"{name}.pdf"
        if not target.exists():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = resp.read()
                target.write_bytes(data)
            except Exception as exc:  # noqa: BLE001
                print(f"{name}: download failed {exc}")
                continue
        try:
            reader = PdfReader(io.BytesIO(target.read_bytes()))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as exc:  # noqa: BLE001
            print(f"{name}: parse failed {exc}")
            continue
        chinese = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        print(f"{name}: pages={len(reader.pages)} bytes={target.stat().st_size} chars={len(text)} chinese={chinese}")
        print("  head:", text[:120].replace("\n", " "))
        (OUT / f"{name}.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
