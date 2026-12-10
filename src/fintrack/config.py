"""Settings (from environment / .env) and account configuration (from accounts.toml)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATEMENT_FORMATS = {"icici", "revolut", "societe_generale", "none"}  # none = bank sync only, no file import


def _path(value: str | None, default: Path | None = None) -> Path | None:
    if not value:
        return default
    p = Path(value).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    enable_banking_app_id: str | None
    enable_banking_key_path: Path | None
    enable_banking_redirect_url: str
    sync_backfill_days: int
    llm_fallback_enabled: bool
    reporting_currency: str
    llm_model: str = "claude-opus-5-5"
    fx_api_url: str = "https://api.frankfurter.dev/v1"
    splitwise_api_key: str | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "finance.db"

    @property
    def accounts_path(self) -> Path:
        return self.data_dir / "accounts.toml"

    @property
    def inbox_dir(self) -> Path:
        return self.data_dir / "inbox"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"


def load_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    env = os.environ.get
    data_dir = _path(env("FINTRACK_DATA_DIR"), PROJECT_ROOT / "data")
    return Settings(
        data_dir=data_dir,
        enable_banking_app_id=env("ENABLE_BANKING_APP_ID") or None,
        enable_banking_key_path=_path(env("ENABLE_BANKING_KEY_PATH")),
        enable_banking_redirect_url=env("ENABLE_BANKING_REDIRECT_URL") or "https://localhost/callback",
        sync_backfill_days=int(env("SYNC_BACKFILL_DAYS") or 90),
        llm_fallback_enabled=(env("LLM_FALLBACK_ENABLED") or "false").strip().lower() in {"1", "true", "yes"},
        reporting_currency=(env("REPORTING_CURRENCY") or "EUR").upper(),
        llm_model=env("LLM_MODEL") or "claude-opus-5-5",
        fx_api_url=env("FX_API_URL") or "https://api.frankfurter.dev/v1",
        splitwise_api_key=env("SPLITWISE_API_KEY") or None,
    )


@dataclass(frozen=True)
class AccountConfig:
    key: str
    name: str
    institution: str
    country: str
    currency: str
    statement_format: str
    alert_account_suffix: str | None = None
    enable_banking_aspsp: str | None = None
    enable_banking_country: str | None = None
    transfer_keywords: tuple[str, ...] = ()
    opening_balance: str = "0"


def load_accounts(path: Path) -> list[AccountConfig]:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    accounts: list[AccountConfig] = []
    seen: set[str] = set()
    for entry in raw.get("account", []):
        key = entry["key"]
        if key in seen:
            raise ValueError(f"Duplicate account key in {path}: {key}")
        seen.add(key)
        fmt = entry["statement_format"]
        if fmt not in STATEMENT_FORMATS:
            raise ValueError(f"Account {key}: statement_format must be one of {sorted(STATEMENT_FORMATS)}")
        accounts.append(
            AccountConfig(
                key=key,
                name=entry["name"],
                institution=entry["institution"],
                country=entry["country"].upper(),
                currency=entry["currency"].upper(),
                statement_format=fmt,
                alert_account_suffix=(entry.get("alert_account_suffix") or None),
                enable_banking_aspsp=entry.get("enable_banking_aspsp") or None,
                enable_banking_country=entry.get("enable_banking_country") or None,
                transfer_keywords=tuple(k.upper() for k in entry.get("transfer_keywords", []) if k),
                opening_balance=str(entry.get("opening_balance", "0")),
            )
        )
    if not accounts:
        raise ValueError(f"No [[account]] entries in {path}")
    return accounts
