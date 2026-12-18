"""Settings: configuration read from a .env file, with defaults, and secrets kept secret."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for banking-pipelines.

    Each field can be set in .env as BANKING_ plus its name in capitals, such as
    BANKING_LANDING_DIR=data/landing. An environment variable of the same name wins.
    """

    model_config = SettingsConfigDict(
        env_prefix="BANKING_", env_file=".env", env_file_encoding="utf-8"
    )

    landing_dir: Path = Path("data/landing")
    quarantine_dir: Path = Path("data/quarantine")
    database: Path = Path("data/warehouse.duckdb")
    gleif_base_url: str = "https://api.gleif.org/api/v1"
    api_token: SecretStr | None = None
    webhook_secret: SecretStr | None = None
