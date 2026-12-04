"""文本切分：按段落聚合并对超长段落做带重叠的窗口切分。"""

from __future__ import annotations

import re


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_text(text: str, chunk_size: int = 800, overlap: int = 120) -> list[str]:
    """把长文本切成 <= chunk_size 字符的片段，片段间保留上下文重叠。"""
    if chunk_size < 50:
        raise ValueError("chunk_size 太小")
    overlap = max(0, min(overlap, chunk_size // 2))
    text = normalize_text(text)
    if not text:
        return []

    units: list[str] = []
    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= chunk_size:
            units.append(paragraph)
            continue
        start = 0
        while start < len(paragraph):
            end = min(start + chunk_size, len(paragraph))
            units.append(paragraph[start:end])
            if end >= len(paragraph):
                break
            start = max(end - overlap, start + 1)

    chunks: list[str] = []
    buffer = ""
    for unit in units:
        if not buffer:
            buffer = unit
        elif len(buffer) + 2 + len(unit) <= chunk_size:
            buffer = f"{buffer}\n\n{unit}"
        else:
            chunks.append(buffer)
            buffer = unit
    if buffer:
        chunks.append(buffer)
    return chunks
