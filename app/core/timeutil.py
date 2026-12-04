"""时区解析：优先解析 IANA 时区（Windows 需安装 tzdata），缺失时回退到固定 UTC+8。

Windows 上的 CPython 不自带 IANA 时区库，`zoneinfo.ZoneInfo("Asia/Shanghai")` 只有在
安装了 `tzdata` 发行包之后才可用。生产依赖已声明 tzdata；这里再做一层兜底，避免
因为运行环境缺包导致整条对话链路 500。
"""

from __future__ import annotations

from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Shanghai"
FALLBACK_OFFSET = timezone(timedelta(hours=8), "UTC+08:00")


def zoneinfo_available() -> bool:
    """判断当前运行环境是否真的加载到了 IANA 时区数据。"""
    try:
        ZoneInfo(DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def resolve_timezone(name: str | None = None) -> tzinfo:
    """解析时区名；无效名称或缺少 tzdata 时抛原始异常，由调用方决定降级策略。"""
    key = (name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    return ZoneInfo(key)


def resolve_timezone_or_fallback(name: str | None = None) -> tuple[tzinfo, str]:
    """返回 (时区, 展示标签)；无法解析时退化为固定 UTC+8，并在标签里说明原因。"""
    key = (name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(key), key
    except (ZoneInfoNotFoundError, ValueError):
        return FALLBACK_OFFSET, f"UTC+08:00（{key} 不可用，已按东八区估算）"
