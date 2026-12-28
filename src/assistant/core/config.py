from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = Field(default="always-on-agent")
    app_env: Literal["development", "testing", "production"] = Field(default="development")
    debug: bool = Field(default=False)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    timezone: str = Field(default="Asia/Kolkata")
    postgres_host: str = Field(default="localhost")
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = Field(default="always_on_agent")
    postgres_user: str = Field(default="agent_user")
    postgres_password: SecretStr = Field(..., min_length=1)
    worker_poll_interval: float = Field(default=1.0, gt=0)
    worker_lease_seconds: int = Field(default=60, gt=0)
    worker_max_retries: int = Field(default=3, ge=0)
    worker_concurrency: int = Field(default=3, ge=1, le=10)
    chat_mode: Literal["echo", "mock", "live"] = "mock"
    openai_api_key: SecretStr | None = None
    openai_model: str = Field(default="gpt-5.4-mini", min_length=1)
    openai_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)

    telegram_token: SecretStr | None = None
    telegram_owner_id: int | None = None
    site_token: SecretStr | None = None
    workspace_root: str = "workspace"
    runner_enabled: bool = False
    mcp_url: str = ""
    mcp_read_tools: str = ""
    backup_key: SecretStr | None = None
    github_app_id: str = ""
    github_installation: str = ""
    github_key_path: str = ""
    workspace_repo: str = ""
    history_repo: str = ""
    update_repo: str = ""
    backup_enabled: bool = False
    monthly_stop: float = Field(default=19, ge=0, le=19)

    model_config = SettingsConfigDict(
        env_file=(".env", "secrets/local.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
