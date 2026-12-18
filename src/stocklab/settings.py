"""Load and validate the TOML settings."""

import tomllib
from datetime import date, time
from pathlib import Path
from typing import Literal, Optional

import tomli_w
from pydantic import AwareDatetime, ConfigDict, Field, HttpUrl, SecretStr, model_validator

from .models import CIK, Contract, NonEmpty, PositivePrice, Ticker


class Paths(Contract):
    prices: Path
    filings: Path
    prompt: Path
    event_schema: Path = Field(alias="schema")
    runs: Path


class Asset(Contract):
    ticker: Ticker
    cik: CIK
    calendar: Literal["NASDAQ"]
    currency: Literal["USD"]


class PriceSettings(Contract):
    source_url: HttpUrl
    retrieved_at: Optional[AwareDatetime] = None
    split_adjustments_verified: bool

    @model_validator(mode="after")
    def check_provenance(self):
        if self.split_adjustments_verified and self.retrieved_at is None:
            raise ValueError("Verified price inputs require their actual retrieval timestamp")
        return self


class ScheduleSettings(Contract):
    warmup_start: date
    development_start: date
    development_end: date
    test_start: date
    test_end: date
    cutoff_et: time

    @model_validator(mode="after")
    def check_chronology(self):
        if not (
            self.warmup_start < self.development_start <= self.development_end
            < self.test_start <= self.test_end
        ):
            raise ValueError("Warm-up, development, and test dates must be chronological")
        if self.cutoff_et.tzinfo is not None or self.cutoff_et < time(16):
            raise ValueError("cutoff_et must be a New York wall time at or after 16:00")
        return self


class StrategySettings(Contract):
    sma_window: int = Field(ge=2)
    rsi_period: int = Field(ge=2)
    entry_rsi_cap: float = Field(ge=0, le=100)
    max_filing_age_days: int = Field(ge=0)
    allow_mixed_earnings_entries: bool = False

    @property
    def minimum_closes(self) -> int:
        return max(self.sma_window, self.rsi_period + 1)


class SimulationSettings(Contract):
    initial_cash: PositivePrice
    fee_bps: float = Field(ge=0, lt=10000)


class ModelSettings(Contract):
    endpoint: HttpUrl
    revision: NonEmpty
    api_key: Optional[SecretStr] = Field(default=None, exclude=True, repr=False)
    api_key_env: Optional[str] = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    temperature: float = Field(ge=0, le=2)
    max_completion_tokens: int = Field(gt=0)
    timeout_seconds: PositivePrice
    prompt_version: NonEmpty

    @model_validator(mode="after")
    def check_endpoint(self):
        if (
            self.endpoint.scheme != "https"
            or self.endpoint.username
            or self.endpoint.password
            or self.endpoint.query
            or self.endpoint.fragment
        ):
            raise ValueError("Use an HTTPS model endpoint without embedded credentials or query parameters")
        return self


class Settings(Contract):
    model_config = ConfigDict(hide_input_in_errors=True)

    paths: Paths
    asset: Asset
    prices: PriceSettings
    schedule: ScheduleSettings
    strategy: StrategySettings
    simulation: SimulationSettings
    model: ModelSettings


def parse_config(content: bytes) -> dict:
    try:
        return tomllib.loads(content.decode("utf-8-sig"))
    except ValueError:
        raise ValueError("Invalid UTF-8 TOML configuration") from None


def config_for_archive(content: bytes) -> bytes:
    config = parse_config(content)
    config["model"].pop("api_key", None)
    return tomli_w.dumps(config).encode("utf-8")


def load_settings(path: Path, content: Optional[bytes] = None) -> Settings:
    if content is None:
        content = path.read_bytes()
    settings = Settings.model_validate(parse_config(content))
    paths = Paths(**{
        name: (path.resolve().parent / value).resolve()
        for name, value in settings.paths.model_dump(by_alias=True).items()
    })
    return settings.model_copy(update={"paths": paths})
