"""Settings read from environment variables (and a local .env file in development)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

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


class ProvisionerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETOPS_", env_file=".env", extra="ignore")

    # fake: in-memory network for demos and local development; terraform: the real cloud.
    provisioner: Literal["fake", "terraform"] = "fake"


class TerraformSettings(BaseSettings):
    """How the worker runs Terraform (ADR-0010). Cloud credentials are not settings: they come
    from the standard AWS_* environment variables, read by Terraform itself."""

    model_config = SettingsConfigDict(env_prefix="NETOPS_TF_", env_file=".env", extra="ignore")

    binary: str = "terraform"
    modules_dir: Path = Path("infra/terraform/modules")
    # Provider versions and checksums reviewed in the environment, reused by every change
    lock_file: Path = Path("infra/terraform/envs/sandbox/.terraform.lock.hcl")
    work_dir: Path | None = None  # temporary workspaces; None = the system temp directory
    plugin_cache_dir: Path = Path.home() / ".terraform.d" / "plugin-cache"
    timeout_seconds: int = 600

    aws_region: str = "us-east-1"
    # S3 state (created by scripts/bootstrap-backend.sh). Without a bucket, states are local
    # files: fine for development, never for a shared environment.
    state_bucket: str | None = None
    state_region: str | None = None  # defaults to aws_region
    state_dir: Path = Path(".terraform-states")
    foundation_state_key: str = "foundation/sandbox.tfstate"
    foundation_state_path: Path = Path("infra/terraform/envs/sandbox/terraform.tfstate")


class NetBoxSettings(BaseSettings):
    """The source of truth (ADR-0011). No URL: no inventory, nothing is checked or recorded."""

    model_config = SettingsConfigDict(env_prefix="NETOPS_NETBOX_", env_file=".env", extra="ignore")

    url: str | None = None
    # A dedicated, least-privilege token (read IPAM, write IP addresses and journal entries).
    token: SecretStr | None = None
    timeout_seconds: float = 10.0
    verify_tls: bool = True
