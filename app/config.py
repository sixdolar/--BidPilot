"""集中式配置：全部来自环境变量 / .env 文件，启动时一次性校验。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent

# 品牌改名前的默认名；老 .env 里若写着它，启动时自动迁移到新名字。
LEGACY_APP_NAMES = {"企业级 Agent 平台": "标航 BidPilot"}

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """应用配置。字段名大写即环境变量名（大小写不敏感）。"""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- 应用 ----------
    app_name: str = "标航 BidPilot"
    environment: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    api_prefix: str = "/api/v1"
    secret_key: str = "dev-only-change-me-please-0123456789abcdef"
    access_token_minutes: int = 720
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])

    # ---------- 数据库 ----------
    database_url: str = "sqlite+aiosqlite:///./data/agent.db"

    # ---------- 大模型（OpenAI 兼容）----------
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.2
    llm_timeout_seconds: int = 120
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"

    # ---------- 注册与初始管理员 ----------
    allow_registration: bool = True
    bootstrap_tenant_name: str = "示例企业"
    bootstrap_admin_email: str = "admin@example.com"
    bootstrap_admin_password: str = "Admin@123456"

    # ---------- 会话与 Agent ----------
    max_history_messages: int = 30
    agent_max_steps: int = 8
    http_tool_allowed_hosts: list[str] = Field(default_factory=list)

    # ---------- 知识库 ----------
    rag_chunk_size: int = 800
    rag_chunk_overlap: int = 120
    rag_top_k: int = 4
    rag_max_upload_mb: int = 5

    # ---------- 标书助手 ----------
    bid_max_upload_mb: int = 20

    # ---------- 限流 ----------
    rate_limit_per_minute: int = 60

    # ---------- 派生属性 ----------
    @property
    def is_prod(self) -> bool:
        return self.environment == "prod"

    @property
    def llm_configured(self) -> bool:
        """显式配置了 API Key 才走真实模型；否则使用内置离线 Mock，便于本地联调。"""
        return bool(self.llm_api_key.strip())

    @property
    def data_dir(self) -> Path:
        return BASE_DIR / "data"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def bid_dir(self) -> Path:
        """招标文件原件与解析结果存放目录。"""
        return self.data_dir / "bids"

    @property
    def sqlite_path(self) -> Path | None:
        """若使用 SQLite，返回数据库文件绝对路径（用于建目录）。"""
        prefix = "sqlite+aiosqlite:///"
        if not self.database_url.startswith(prefix):
            return None
        raw = self.database_url[len(prefix) :]
        if raw in {":memory:", ""}:
            return None
        path = Path(raw)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @property
    def embedding_url(self) -> str:
        """向量服务地址。未显式配置时使用本地词法向量（开发/测试可用）。"""
        return self.embedding_base_url.strip()

    @property
    def embedding_key(self) -> str:
        return self.embedding_api_key or self.llm_api_key

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_url)

    def normalize(self) -> None:
        prefix = self.api_prefix.rstrip("/")
        self.api_prefix = prefix if prefix.startswith("/") else f"/{prefix}"

    @field_validator("app_name")
    @classmethod
    def _migrate_legacy_app_name(cls, value: str) -> str:
        """旧版本的默认名做一次迁移，避免升级后 .env 里还留着上一个品牌。"""
        return LEGACY_APP_NAMES.get(value.strip(), value.strip())

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.bid_dir.mkdir(parents=True, exist_ok=True)
        db_path = self.sqlite_path
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)

    @model_validator(mode="after")
    def _check_production(self) -> Settings:
        if self.environment == "prod":
            if self.secret_key.startswith("dev-only"):
                raise ValueError("生产环境必须设置 SECRET_KEY（不可使用默认值）")
            if "*" in self.cors_origins:
                raise ValueError("生产环境必须显式配置 CORS_ORIGINS，不能使用 *")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.normalize()
    return settings
