"""标书模块的共享常量：要求分类与中文标签。

分类是数据模型、LLM 提示词、前端展示三方共用的枚举，放在这里避免各写一份。
"""

from __future__ import annotations

CATEGORY_LABELS: dict[str, str] = {
    "qualification": "资格条件",
    "scoring": "评分办法",
    "disqualification": "废标条款",
    "format": "格式与递交",
    "other": "其他要求",
}

CATEGORY_ORDER: list[str] = ["disqualification", "qualification", "scoring", "format", "other"]

# 单次送入模型的最大字符数：DeepSeek 上下文足够，但长文档响应会变慢、抽取精度下降
MAX_TEXT_CHARS = 24_000
MAX_REQUIREMENTS = 80
MIN_TEXT_CHARS = 30
