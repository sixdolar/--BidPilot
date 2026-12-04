"""内置工具集。

每个请求按「租户 + 数据库会话」构造一次工具闭包，保证数据隔离；
工具名、入参 schema、描述都会交给模型用于 function calling。
"""

from __future__ import annotations

import ast
import ipaddress
import logging
import math
import operator
import socket
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfoNotFoundError

import httpx
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.rag.embeddings import Embedder
from app.core.rag.store import format_hits, search_chunks
from app.core.timeutil import DEFAULT_TIMEZONE, FALLBACK_OFFSET, resolve_timezone, zoneinfo_available

logger = logging.getLogger(__name__)

_MAX_EXPRESSION = 200
_MAX_HTTP_BYTES = 200_000
_HTTP_TIMEOUT = 15.0


class CalculatorInput(BaseModel):
    expression: str = Field(description="四则运算表达式，支持 + - * / // % ** 与 sqrt/sin/cos/log 等函数")


class CurrentTimeInput(BaseModel):
    timezone: str = Field(default="Asia/Shanghai", description="IANA 时区名，例如 Asia/Shanghai")


class SearchKnowledgeInput(BaseModel):
    query: str = Field(description="检索关键词或自然语言问题")
    top_k: int = Field(default=4, ge=1, le=10, description="返回片段数")


class HttpGetInput(BaseModel):
    url: str = Field(description="要抓取的 https 地址（必须在管理员配置的白名单域名内）")


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("仅支持数字")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("指数过大")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id not in _FUNCTIONS or node.keywords:
            raise ValueError("不支持的函数")
        return _FUNCTIONS[node.func.id](*[_eval_node(arg) for arg in node.args])
    raise ValueError("表达式包含不支持的语法")


def calculate(expression: str) -> str:
    expression = expression.strip()
    if not expression or len(expression) > _MAX_EXPRESSION:
        return "计算失败：表达式为空或过长"
    try:
        result = _eval_node(ast.parse(expression, mode="eval"))
    except (ValueError, SyntaxError, TypeError, ZeroDivisionError, OverflowError) as exc:
        return f"计算失败：{exc}"
    return f"{expression} = {result:g}" if isinstance(result, float) else f"{expression} = {result}"


def current_time(timezone: str = DEFAULT_TIMEZONE) -> str:
    try:
        zone = resolve_timezone(timezone)
        label = timezone
    except (ZoneInfoNotFoundError, ValueError):
        if zoneinfo_available():
            return f"未知时区：{timezone}，请使用 IANA 名称，例如 Asia/Shanghai"
        zone, label = FALLBACK_OFFSET, f"{timezone}（缺少 tzdata，按 UTC+8 估算）"
    now = datetime.now(zone)
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    return f"{now.strftime('%Y-%m-%d %H:%M:%S')} {weekdays[now.weekday()]}（{label}）"


def _check_host_allowed(url: str, allowed_hosts: list[str]) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return "仅允许 https 地址"
    host = (parsed.hostname or "").lower()
    if not host:
        return "URL 缺少主机名"
    allowed = [item.lower().strip() for item in allowed_hosts if item.strip()]
    if not any(host == item or host.endswith(f".{item}") for item in allowed):
        return f"域名 {host} 不在白名单内"
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return f"无法解析域名 {host}"
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
            return "目标地址指向内网，已拒绝"
    return None


async def http_get(url: str, allowed_hosts: list[str]) -> str:
    problem = _check_host_allowed(url, allowed_hosts)
    if problem:
        return f"抓取失败：{problem}"
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, follow_redirects=False) as client:
            response = await client.get(url, headers={"User-Agent": "enterprise-agent/0.1"})
    except httpx.HTTPError as exc:
        return f"抓取失败：{exc}"
    text = response.text[:_MAX_HTTP_BYTES]
    text = " ".join(text.split())
    return f"HTTP {response.status_code}\n{text[:4000]}"


def build_tools(
    *,
    db: AsyncSession,
    settings: Settings,
    tenant_id: str,
    embedder: Embedder,
) -> list[StructuredTool]:
    async def _search_knowledge(query: str, top_k: int = 4) -> str:
        hits = await search_chunks(
            db, embedder, tenant_id=tenant_id, query=query, top_k=min(top_k, settings.rag_top_k * 2)
        )
        return format_hits(hits)

    tools: list[StructuredTool] = [
        StructuredTool.from_function(
            coroutine=_search_knowledge,
            name="search_knowledge",
            description="检索企业知识库，返回与问题最相关的文档片段。回答内部资料类问题前必须先调用。",
            args_schema=SearchKnowledgeInput,
        ),
        StructuredTool.from_function(
            func=calculate,
            name="calculator",
            description="计算数学表达式，支持四则运算、幂运算与常见数学函数。",
            args_schema=CalculatorInput,
        ),
        StructuredTool.from_function(
            func=current_time,
            name="current_time",
            description="获取指定时区的当前日期、时间与星期。",
            args_schema=CurrentTimeInput,
        ),
    ]

    if settings.http_tool_allowed_hosts:

        async def _http_get(url: str) -> str:
            return await http_get(url, settings.http_tool_allowed_hosts)

        tools.append(
            StructuredTool.from_function(
                coroutine=_http_get,
                name="http_get",
                description="抓取白名单域名内的 https 网页正文（纯文本）。",
                args_schema=HttpGetInput,
            )
        )
    return tools
