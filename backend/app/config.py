"""Application configuration via Pydantic BaseSettings."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment / .env file."""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    github_token: str = ""
    database_url: str = "sqlite:///./pr_reviewer.db"
    poll_interval_seconds: int = 300
    auto_review_initial_prs: int = 2
    min_finding_confidence: float = 0.75
    cors_origins: str = "http://localhost:3000"
    enable_scheduler: bool = True

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
