"""NWS Daily Climate Report (CLI) client and parser.

The CLI product is the official settlement source for Polymarket's US
temperature contracts. It reports the previous local day's observed high and
low in whole degrees Fahrenheit. Only final products (``YESTERDAY`` section)
are accepted; evening preliminary products (``TODAY``) are skipped. Global
Polymarket markets use METAR and must not be relabeled from this source.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx


class NwsCliError(RuntimeError):
    """Raised when a CLI product cannot be fetched or parsed."""


NWS_CLI_LOCATIONS: dict[str, str] = {
    "KNYC": "NYC",
    "KMDW": "MDW",
    "KSFO": "SFO",
    "KMIA": "MIA",
    "KLAX": "LAX",
}

_MONTHS = {
    "JANUARY": 1,
    "FEBRUARY": 2,
    "MARCH": 3,
    "APRIL": 4,
    "MAY": 5,
    "JUNE": 6,
    "JULY": 7,
    "AUGUST": 8,
    "SEPTEMBER": 9,
    "OCTOBER": 10,
    "NOVEMBER": 11,
    "DECEMBER": 12,
}
_DATE_RE = re.compile(
    r"CLIMATE\s+SUMMARY\s+FOR\s+([A-Z]+)\s+(\d{1,2}),?\s+(\d{4})",
    re.IGNORECASE,
)
_TEMPERATURE_SECTION_RE = re.compile(
    r"TEMPERATURE\s*\(F\)(.*?)(?=\n\s*PRECIPITATION|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_TEMPERATURE_PERIOD_RE = re.compile(
    r"TEMPERATURE\s*\(F\)\s*(YESTERDAY|TODAY)\b",
    re.IGNORECASE,
)
_MAXIMUM_RE = re.compile(r"^\s*MAXIMUM\s+(-?\d+|M{1,2})\b", re.IGNORECASE | re.MULTILINE)
_MINIMUM_RE = re.compile(r"^\s*MINIMUM\s+(-?\d+|M{1,2})\b", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True, slots=True)
class CliProduct:
    product_id: str
    location: str
    issuing_office: str
    issuance_time: datetime
    date_local: date
    high_f: Decimal | None
    low_f: Decimal | None
    raw: str


def parse_cli_date(text: str) -> date:
    match = _DATE_RE.search(text)
    if match is None:
        raise NwsCliError("CLI text has no climate-summary date")
    month_name, day, year = match.groups()
    month = _MONTHS.get(month_name.upper())
    if month is None:
        raise NwsCliError(f"unknown CLI month: {month_name}")
    try:
        return date(int(year), month, int(day))
    except ValueError as exc:
        raise NwsCliError(f"invalid CLI date: {match.group(0)}") from exc


def _temperature_value(section: str, pattern: re.Pattern[str]) -> Decimal | None:
    match = pattern.search(section)
    if match is None:
        return None
    raw = match.group(1).upper()
    if raw.startswith("M"):
        return None
    return Decimal(raw)


def parse_cli_period(text: str) -> str:
    """Return ``YESTERDAY`` for a final report or ``TODAY`` for a preliminary."""
    match = _TEMPERATURE_PERIOD_RE.search(text)
    if match is None:
        raise NwsCliError("CLI text has no temperature period marker")
    return match.group(1).upper()


def parse_cli_temperatures(text: str) -> tuple[Decimal | None, Decimal | None]:
    """Return ``(high_f, low_f)`` from the CLI temperature section."""
    section = _TEMPERATURE_SECTION_RE.search(text)
    if section is None:
        raise NwsCliError("CLI text has no TEMPERATURE (F) section")
    body = section.group(1)
    return _temperature_value(body, _MAXIMUM_RE), _temperature_value(body, _MINIMUM_RE)


def parse_cli_product(payload: dict[str, Any], *, location: str) -> CliProduct:
    product_code = str(payload.get("productCode") or "").upper()
    if product_code != "CLI":
        raise NwsCliError(f"unexpected product code: {product_code or 'missing'}")
    raw = payload.get("productText")
    if not isinstance(raw, str) or not raw.strip():
        raise NwsCliError("CLI product has no productText")
    period = parse_cli_period(raw)
    if period != "YESTERDAY":
        raise NwsCliError(f"CLI product is not final (period={period})")
    issued = payload.get("issuanceTime")
    if not isinstance(issued, str):
        raise NwsCliError("CLI product has no issuanceTime")
    try:
        issuance_time = datetime.fromisoformat(issued.replace("Z", "+00:00"))
    except ValueError as exc:
        raise NwsCliError(f"invalid CLI issuanceTime: {issued}") from exc
    high, low = parse_cli_temperatures(raw)
    return CliProduct(
        product_id=str(payload.get("id") or ""),
        location=location.upper(),
        issuing_office=str(payload.get("issuingOffice") or ""),
        issuance_time=issuance_time.astimezone(UTC),
        date_local=parse_cli_date(raw),
        high_f=high,
        low_f=low,
        raw=raw,
    )


class NwsCliClient:
    def __init__(
        self,
        base_url: str = "https://api.weather.gov",
        *,
        timeout: float = 20.0,
        http: httpx.AsyncClient | None = None,
        request_delay: float = 0.2,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None
        self._request_delay = request_delay

    async def __aenter__(self) -> NwsCliClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers={"User-Agent": "PolyWeather/0.1 research"},
            )
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("NwsCliClient must be used as an async context manager")
        return self._http

    async def _recent_products(self, location: str) -> list[dict[str, Any]]:
        response = await self._client().get(f"/products/types/CLI/locations/{location.upper()}")
        if response.status_code != 200:
            raise NwsCliError(
                f"NWS CLI list for {location} returned HTTP {response.status_code}"
            )
        payload = response.json()
        graph = payload.get("@graph") if isinstance(payload, dict) else None
        if not isinstance(graph, list):
            raise NwsCliError(f"unexpected NWS CLI list payload for {location}")
        products = [item for item in graph if isinstance(item, dict)]
        products.sort(key=lambda item: str(item.get("issuanceTime") or ""), reverse=True)
        return products

    async def fetch_latest(
        self,
        location: str,
        *,
        target_date: date | None = None,
        max_candidates: int = 12,
    ) -> CliProduct:
        products = await self._recent_products(location)
        last_error: Exception | None = None
        for index, metadata in enumerate(products[:max_candidates]):
            product_id = metadata.get("id")
            if not isinstance(product_id, str) or not product_id:
                continue
            if index > 0 and self._request_delay > 0:
                await asyncio.sleep(self._request_delay)
            try:
                response = await self._client().get(f"/products/{product_id}")
                if response.status_code != 200:
                    raise NwsCliError(
                        f"NWS CLI product {product_id} returned HTTP {response.status_code}"
                    )
                product = parse_cli_product(response.json(), location=location)
            except (NwsCliError, ValueError, KeyError) as exc:
                last_error = exc
                continue
            if target_date is not None and product.date_local != target_date:
                continue
            return product
        suffix = f" for {target_date}" if target_date is not None else ""
        raise NwsCliError(
            f"no parseable CLI product{suffix} at {location}"
            + (f": {last_error}" if last_error is not None else "")
        )
