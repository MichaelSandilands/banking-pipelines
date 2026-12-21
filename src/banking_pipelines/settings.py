"""Settings: configuration read from a .env file, with defaults, and secrets kept secret."""

from datetime import date
from pathlib import Path

from pydantic import Field, SecretStr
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
    inbox_dir: Path = Path("data/inbox/statements")  # where statement files arrive
    outputs_dir: Path = Path("data/outputs")  # the day's Parquet files
    exports_dir: Path = Path("data/exports")  # the day's rates as CSV
    statements_xsd: Path = Path("schemas/iso20022/camt.053.001.08.xsd")
    gleif_base_url: str = "https://api.gleif.org/api/v1"
    api_token: SecretStr | None = None
    webhook_secret: SecretStr | None = None

    # HTTP
    max_retry_after: float = Field(default=300.0, gt=0)  # seconds; longer fails the run

    # ECB Data Portal: euro reference rates
    ecb_base_url: str = "https://data-api.ecb.europa.eu/service"
    ecb_series: str = (
        "D.USD+GBP+JPY+CHF.EUR.SP00.A"  # EXR series key; D..EUR.SP00.A is all
    )
    ecb_start_date: date = date(
        2026, 11, 2
    )  # the first extract asks for rates from here
    ecb_look_back_days: int = Field(default=3, ge=0)  # the ECB revises rarely, and late
    ecb_read_timeout: float = Field(default=300.0, gt=0)  # a week of changes took 127 s

    # GLEIF: LEI records of one country, by the day they were last updated
    gleif_country: str = Field(default="IE", pattern=r"^[A-Z]{2}$")
    gleif_start_date: date = date(2026, 12, 1)  # the first extract asks from here
    gleif_look_back_days: int = Field(default=1, ge=0)  # GLEIF filters by whole days
    gleif_page_size: int = Field(default=200, ge=1, le=200)  # GLEIF allows 1 to 200
