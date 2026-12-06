from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://sales_signal:sales_signal@localhost:55432/sales_signal"
    )
    database_url_test: SecretStr = SecretStr(
        "postgresql+psycopg://sales_signal:sales_signal@localhost:55432/sales_signal_test"
    )
    ingest_api_key: SecretStr = SecretStr("")
    hubspot_access_token: SecretStr = SecretStr("")
    hubspot_api_version: str = ""
    hubspot_portal_id: str = ""
    slack_bot_token: SecretStr = SecretStr("")
    slack_signing_secret: SecretStr = SecretStr("")
    slack_channel_id: str = ""
    slack_team_id: str = ""
    slack_reviewer_ids: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_provider: Literal["openai", "gemini"] = "openai"
    llm_model: str = ""
    llm_effort: str = "medium"
    worker_poll_seconds: int = Field(default=30, gt=0)
    demo_mode: bool = True
    limit_hit_collapse_minutes: int = Field(default=60, gt=0)

    @property
    def reviewer_ids(self) -> frozenset[str]:
        return frozenset(
            value.strip() for value in self.slack_reviewer_ids.split(",") if value.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
