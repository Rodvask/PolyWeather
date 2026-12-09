"""Storage helpers for the PolyWeather database."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from typing import Any

# Local development database; credentials come from DATABASE_URL or PGPASSWORD.
LOCAL_DSN = "postgresql://polyweather@127.0.0.1:5433/polyweather"


def default_dsn() -> str:
    """Return ``DATABASE_URL`` or the password-less local DSN."""
    return os.getenv("DATABASE_URL", LOCAL_DSN)


def payload_hash(payload: Any) -> str:
    """Return a SHA-256 of the deterministic JSON form of ``payload``."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()
