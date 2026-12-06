"""Configuration and safety guards for the admin web app."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass

from polyweather.storage import default_dsn


class AdminConfigError(ValueError):
    """Raised when the admin server would start in an unsafe state."""


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class AdminConfig:
    dsn: str
    password: str | None
    secret: str
    host: str
    port: int
    cookie_secure: bool
    session_hours: int
    allow_anonymous: bool
    api_token: str | None

    @classmethod
    def from_env(cls) -> AdminConfig:
        password = os.getenv("ADMIN_PASSWORD") or None
        secret = os.getenv("ADMIN_SECRET") or ""
        if password and len(secret) < 32:
            # A secret derived from the password would let anyone who learns the
            # password forge sessions forever, and rotating it would not help.
            raise AdminConfigError(
                "ADMIN_SECRET (32+ characters) is required with ADMIN_PASSWORD; "
                "generate one with: openssl rand -hex 32",
            )
        if not secret:
            # Anonymous loopback mode issues no login sessions.
            secret = secrets.token_hex(32)
        allow_anonymous = _env_bool("ADMIN_ALLOW_ANONYMOUS")
        if not password and not allow_anonymous:
            raise AdminConfigError(
                "ADMIN_PASSWORD is required. Set it in .env, or set "
                "ADMIN_ALLOW_ANONYMOUS=1 only for a local read-only instance.",
            )
        session_hours = int(os.getenv("ADMIN_SESSION_HOURS", "12"))
        if session_hours < 1 or session_hours > 168:
            raise AdminConfigError("ADMIN_SESSION_HOURS must be between 1 and 168")
        port = int(os.getenv("ADMIN_PORT", "8080"))
        if port < 1 or port > 65535:
            raise AdminConfigError("ADMIN_PORT must be between 1 and 65535")
        return cls(
            dsn=os.getenv("ADMIN_DATABASE_URL") or default_dsn(),
            password=password,
            secret=secret,
            host=os.getenv("ADMIN_HOST", "127.0.0.1"),
            port=port,
            cookie_secure=_env_bool("ADMIN_COOKIE_SECURE"),
            session_hours=session_hours,
            allow_anonymous=allow_anonymous,
            api_token=os.getenv("ADMIN_API_TOKEN") or None,
        )

    @property
    def auth_required(self) -> bool:
        return self.password is not None

    @property
    def mode_label(self) -> str:
        if self.password:
            return "password protected"
        return "anonymous local mode"

    def validate(self) -> None:
        if not self.host:
            raise AdminConfigError("ADMIN_HOST cannot be empty")
        if self.allow_anonymous and self.password is not None:
            raise AdminConfigError(
                "ADMIN_ALLOW_ANONYMOUS cannot be combined with ADMIN_PASSWORD; "
                "choose one authentication mode",
            )
        if (
            self.allow_anonymous
            and not self.password
            and self.host
            not in {
                "127.0.0.1",
                "::1",
                "localhost",
            }
        ):
            raise AdminConfigError(
                "anonymous admin mode is only allowed on a loopback bind; "
                "set ADMIN_PASSWORD or bind ADMIN_HOST=127.0.0.1",
            )
        if self.api_token is not None and len(self.api_token) < 24:
            raise AdminConfigError("ADMIN_API_TOKEN must contain at least 24 characters")
