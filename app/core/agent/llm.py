"""模型工厂：OpenAI 兼容协议；未配置 Key 时返回可用的离线 Mock，方便本地联调。"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from app.config import Settings

logger = logging.getLogger(__name__)


class MockChatModel(BaseChatModel):
    """离线占位模型：不联网、不调用工具，仅回显，用于未配置 Key 时跑通全链路。"""

    model_name: str = "mock"

    @property
    def _llm_type(self) -> str:
        return "mock-chat"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        question = ""
        for message in reversed(messages):
            if message.type == "human":
                question = str(message.content)
                break
        answer = (
            f"（离线演示模式）已收到你的问题：{question}\n\n"
            "当前服务未配置 LLM_API_KEY，因此由内置 Mock 模型应答。"
            "在 Agent/.env 中填入 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 后重启，即可接入真实大模型。"
        )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

    def bind_tools(self, tools: Any, *, tool_choice: str | None = None, **kwargs: Any) -> MockChatModel:
        """Mock 模型不会真的调用工具：接受绑定但原样返回自己，保证图构建不报错。"""
        return self


def build_chat_model(settings: Settings, *, streaming: bool = True, temperature: float | None = None) -> BaseChatModel:
    if not settings.llm_configured:
        logger.warning("未配置 LLM_API_KEY，使用离线 Mock 模型")
        return MockChatModel()
    return ChatOpenAI(
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        temperature=settings.llm_temperature if temperature is None else temperature,
        timeout=settings.llm_timeout_seconds,
        max_tokens=settings.llm_max_tokens,
        max_retries=2,
        streaming=streaming,
    )
