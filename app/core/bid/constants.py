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

QUALIFICATION_LABELS: dict[str, str] = {
    "certificate": "资质证书",
    "performance": "业绩案例",
    "personnel": "人员证书",
    "financial": "财务与信用",
    "other": "其他",
}

# 自查状态：missing 表示资质库没有对应事实；manual 表示程序性条款需人工逐条核对
CHECK_STATUS_LABELS: dict[str, str] = {
    "pending": "待自查",
    "satisfied": "已满足",
    "missing": "缺失",
    "uncertain": "待确认",
    "manual": "人工核对",
}

# 自查时不需要/不适合用资质库比对的类别
MANUAL_CATEGORIES = {"disqualification", "format"}

# 单次送入模型的最大字符数：DeepSeek 上下文足够，但长文档响应会变慢、抽取精度下降
MAX_TEXT_CHARS = 24_000
MAX_REQUIREMENTS = 80
MIN_TEXT_CHARS = 30
MAX_CHECK_REQUIREMENTS = 40
MAX_DRAFT_ITEMS = 10
