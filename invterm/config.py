"""Runtime configuration from environment variables / .env.

Secrets are only ever read from the environment. `Settings.redacted()` is what
logs and reports may show.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INVTERM_", env_file=".env", extra="ignore")

    data_dir: Path = Field(default=Path("var"))
    base_currency: str = "GBP"
    offline: bool = False
    sec_user_agent: str = "invterm personal research (contact not set)"
    finnhub_api_key: SecretStr | None = None
    tiingo_api_key: SecretStr | None = None
    fmp_api_key: SecretStr | None = None
    marketaux_api_key: SecretStr | None = None
    companies_house_api_key: SecretStr | None = None
    eodhd_api_key: SecretStr | None = None
    # world map <BMAP>: an optional free OpenSky Network account (ten times more whole-world aircraft refreshes)
    # and the contact address the free ship feed asks every app for. Both are set by `invterm map-setup`.
    opensky_client_id: str | None = None
    opensky_client_secret: SecretStr | None = None
    map_contact: str | None = None
    # in-terminal AI advisor <ASK>: your own Anthropic key; without it the advisor stays off
    anthropic_api_key: SecretStr | None = None
    http_timeout: float = 15.0
    http_retries: int = 2          # extra attempts for failures that can clear (timeouts, HTTP 429/5xx)
    http_backoff: float = 0.6      # seconds before the first retry; doubles each time
    backup_keep: int = 14
    # statement inbox: drop Revolut statements / holdings exports here for a preview
    inbox_dir: Path | None = None
    # notifications (all optional; secrets only from the environment / .env)
    notify_macos: bool = True
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    notify_email_to: str | None = None
    notify_email_from: str | None = None
    ntfy_topic: SecretStr | None = None
    ntfy_server: str = "https://ntfy.sh"
    # Telegram bot (free, reliable iPhone push): token from @BotFather; chat id filled in by `invterm telegram-setup`
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    @field_validator("data_dir")
    @classmethod
    def _anchor_data_dir(cls, v: Path) -> Path:
        """A relative data folder is anchored to the project folder, not to wherever a command is run from,
        so the app, the CLI and scheduled jobs always share one database."""
        v = Path(v).expanduser()
        if v.is_absolute():
            return v
        root = Path(__file__).resolve().parents[1]
        return (root / v) if (root / "pyproject.toml").exists() else v.resolve()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "invterm.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def statement_inbox(self) -> Path:
        return Path(self.inbox_dir).expanduser() if self.inbox_dir else self.data_dir / "inbox"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.backup_dir, self.reports_dir, self.uploads_dir, self.statement_inbox):
            d.mkdir(parents=True, exist_ok=True)
        try:  # holdings, statements and backups: for this user account only
            if self.data_dir.stat().st_mode & 0o077:
                self.data_dir.chmod(0o700)
        except OSError:
            pass

    @classmethod
    def secret_env_names(cls) -> set[str]:
        """The INVTERM_ variables that hold a key, token or password. They belong in .env and nowhere else."""
        return {f"INVTERM_{k.upper()}" for k, f in cls.model_fields.items() if "SecretStr" in str(f.annotation)}

    def redacted(self) -> dict:
        out = {}
        for k, v in self.model_dump().items():
            if isinstance(v, SecretStr) or k.endswith("_api_key") or k in ("smtp_password", "ntfy_topic", "telegram_bot_token"):
                out[k] = "set" if v else "not set"
            else:
                out[k] = str(v)
        return out


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()


def service_env() -> dict[str, str]:
    """What a launchd job may carry in its file on disk: INVTERM_ settings without any secret, and PATH."""
    secret = Settings.secret_env_names()
    keep = {k: v for k, v in os.environ.items()
            if k.startswith("INVTERM_") and k.upper() not in secret and "KEY" not in k.upper()}
    keep["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    return keep


def env_file() -> Path:
    """The .env the app reads: beside the code when run from a checkout, else in the working folder."""
    root = Path(__file__).resolve().parents[1]
    return (root / ".env") if (root / "pyproject.toml").exists() else Path(".env")


def save_env(values: dict[str, str]) -> Path:
    """Write these INVTERM_ settings into .env (readable only by you), replacing earlier lines for the same
    names, and make the running program read them. Values must be single lines."""
    for k, v in values.items():
        if not k.startswith("INVTERM_") or any(ch in str(v) for ch in "\r\n"):
            raise ValueError("settings are single lines named INVTERM_...")
    env = env_file()
    names = tuple(f"{k}=" for k in values)
    lines = [ln for ln in (env.read_text().splitlines() if env.exists() else []) if not ln.startswith(names)]
    env.touch(mode=0o600)
    try:
        env.chmod(0o600)  # before the keys go in, not after
    except OSError:
        pass
    env.write_text("\n".join(lines + [f"{k}={v}" for k, v in values.items()]) + "\n")
    reset_settings_cache()
    return env
