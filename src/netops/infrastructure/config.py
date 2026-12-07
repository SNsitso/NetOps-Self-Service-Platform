"""Settings read from environment variables (and a local .env file in development)."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETOPS_DB_", env_file=".env", extra="ignore")

    host: str = "localhost"
    port: int = 5432
    name: str = "netops"
    user: str = "netops"
    password: SecretStr

    @property
    def url(self) -> URL:
        # URL.create escapes special characters and hides the password in repr().
        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.name,
        )


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETOPS_API_", env_file=".env", extra="ignore")

    # Swagger UI, ReDoc and openapi.json. Handy in development; production can turn them off.
    docs: bool = True


class TemporalSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NETOPS_TEMPORAL_", env_file=".env", extra="ignore"
    )

    address: str = "localhost:7233"
    namespace: str = "default"
    task_queue: str = "network-changes"
    activity_threads: int = 10
    approval_timeout_hours: int = 72
